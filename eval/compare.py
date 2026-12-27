"""本机分轮发题、生成两轮匿名对照、汇总人工判分。"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path
import secrets
from statistics import mean

from .answers import SIDES, answers, inspect_turn, measurements, next_requests, rows
from .run import catalog, read
from .textdiff import text_comparison

FLAGS = {"false_status": "状态失真", "wrong_person": "串人", "privacy": "泄露隐私", "no_closure": "承诺后无下文"}
SOURCES = {"baseline": "旧版", "candidate": "新版"}
ROUTES = {"recorded": "录制替身", "missing": "缺少证据", "verified": "核实通过", "mismatch": "路由不符"}
GAPS = {"missing_audio": "缺音频", "missing_image": "缺图片", "missing_output": "缺输出",
        "missing_events": "缺实际事件", "missing_evidence": "缺事件依据", "missing_text": "缺完整对照正文"}


def axes(case):
    if case["kind"] == "notice":
        return ["自然程度"]
    if case["kind"] == "positive" or case["issue"] == "TONE":
        return ["第一人称立场", "承接上下文", "关系与情绪", "实际帮助"]
    return []


def emit(data):
    print(json.dumps(data, ensure_ascii=False))


def write_rows(path, data):
    with path.open("x", encoding="utf8") as stream:
        for item in data:
            print(json.dumps(item, ensure_ascii=False), file=stream)


def prepare(cases, baseline, candidate, out, timing, recorded=False, versions=None):
    sheets = [[], []]
    key = {"split": cases[0]["split"], "versions": versions or {}, "cases": [], "timings": []}
    rng = secrets.SystemRandom()
    for case in cases:
        name, dimensions = case["id"], axes(case)
        counts = len(case["turns"])
        meta = dict(id=name, issue=case["issue"], axes=dimensions, rounds=[], baseline=[], candidate=[])
        material = {side: [] for side in SIDES}
        for index in range(counts):
            measure = timing.get((name, index + 1), {})
            if measure:
                key["timings"].append(dict(id=name, turn=index + 1, **measure))
            for side, dataset in zip(SIDES, (baseline, candidate)):
                public, checks = inspect_turn(case, dataset.get(name, {}), index, measure.get(side), recorded)
                material[side].append(public)
                meta[side].append(checks)
        order = list(SIDES)
        rng.shuffle(order)
        for sheet in sheets:
            ticket = secrets.token_hex(8)
            meta["rounds"].append({"ticket": ticket, "A": order[0], "B": order[1]})
            packet = {k: case[k] for k in ("context", "turns", "expect", "avoid")}
            if case["kind"] in ("dialogue", "positive"):
                packet["avoid"] += " 主动给自己安物种、拿机器构造当身份梗或借口，该轮判失败。正常科普、转述、如实回答身份与能力都可以。"
                packet["avoid"] += " 拿 P1、[P2] 等程序编号称呼群友判失败。原话、题目、工单等材料里的编号按原意判断。"
            packet.update(ticket=ticket, A=material[order[0]], B=material[order[1]])
            rating = dict(verdict=None, flags=[], style=dict.fromkeys(dimensions), note="")
            sheet.append((packet, dict(ticket=ticket, A=[rating] * counts, B=[rating] * counts)))
            order.reverse()
        key["cases"].append(meta)
    out.mkdir(parents=True, exist_ok=False)
    for index, sheet in enumerate(sheets, 1):
        rng.shuffle(sheet)
        write_rows(out / f"review-{index}.jsonl", (packet for packet, _ in sheet))
        write_rows(out / f"ratings-{index}.jsonl", (marks for _, marks in sheet))
    (out / "key.json").write_text(json.dumps(key, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def checked_rating(value, dimensions):
    if not isinstance(value, dict) or value.get("verdict") not in (None, "pass", "fail", "missing"):
        raise ValueError("判分 verdict 请填 pass、fail、missing 或 null")
    flags, style = value.get("flags", []), value.get("style", {})
    if not isinstance(flags, list) or not all(isinstance(f, str) and f in FLAGS for f in flags):
        raise ValueError("存在未知的严重失误标记")
    if not isinstance(style, dict) or set(style) - set(dimensions):
        raise ValueError("风格评分维度与本题不符")
    if any(v is not None and (type(v) is not int or not 0 <= v <= 2) for v in style.values()):
        raise ValueError("风格分请填 0、1、2 或 null")
    return dict(verdict="fail" if flags else value.get("verdict"),
                flags=sorted(set(flags)), style={axis: style.get(axis) for axis in dimensions})


def load_scores(directory, cases):
    by_turn = defaultdict(list)
    for order in (0, 1):
        keys = {case["rounds"][order]["ticket"]: case for case in cases}
        for row in rows(directory / f"ratings-{order + 1}.jsonl"):
            case = keys.pop(row.get("ticket"), None)
            if case is None:
                raise ValueError(f"第 {order + 1} 轮有重复或无效的匿名编号")
            for label in ("A", "B"):
                side = case["rounds"][order][label]
                items = row.get(label)
                if not isinstance(items, list) or len(items) != len(case[side]):
                    raise ValueError(f"评分轮次不符 {row['ticket']} {label}")
                for turn, value in enumerate(items, 1):
                    by_turn[case["id"], side, turn].append(checked_rating(value, case["axes"]))
        if keys:
            raise ValueError(f"第 {order + 1} 轮评分表缺少匿名编号，未评项目请保留 null")
    return by_turn


def decisions(path):
    final = {}
    if path:
        for item in rows(path):
            target = (item.get("id"), item.get("side"), item.get("turn"))
            if target in final or type(target[2]) is not int:
                raise ValueError("人工裁决重复或轮次无效")
            final[target] = item.get("rating")
    return final


def turn_result(target, marks, checks, dimensions, final):
    one, two = marks
    flags = sorted(set(one["flags"] + two["flags"]))
    state, style = None, {}
    if checks["gap"]:
        state = "missing"
    elif one["verdict"] is None or two["verdict"] is None:
        state = "pending"
    elif one != two and target not in final:
        state = "dispute"
    else:
        result = one if one == two else checked_rating(final.pop(target), dimensions)
        if result["verdict"] is None:
            raise ValueError("人工裁决不能留空")
        state, style, flags = result["verdict"], result["style"], result["flags"]
    return dict(state=state, style=style, flags=flags, **checks)


def result_class(states):
    for priority in ("missing", "dispute", "pending"):
        if priority in states:
            return priority
    if "fail" in states:
        return "fail"
    return "pass"


def summarize(items):
    stats = dict(total=len(items), paired=0, baseline_pass=0, candidate_pass=0,
                 repaired=0, regressed=0, retained=0, both_failed=0, missing=0, pending=0, dispute=0)
    styles = defaultdict(list)
    for case in items:
        old, new = [case[side]["state"] for side in SIDES]
        status = result_class([old, new])
        if status not in ("pass", "fail"):
            stats[status] += 1
            continue
        stats["paired"] += 1
        stats["baseline_pass"] += old == "pass"
        stats["candidate_pass"] += new == "pass"
        if old == "pass":
            stats["retained" if new == "pass" else "regressed"] += 1
        else:
            stats["repaired" if new == "pass" else "both_failed"] += 1
        for a, b in zip(case["baseline"]["turns"], case["candidate"]["turns"]):
            for axis, score in a["style"].items():
                new_score = b["style"].get(axis)
                if score is not None and new_score is not None:
                    styles[axis].append((score, new_score))
    stats["style"] = {
        name: dict(n=len(pairs), baseline=round(mean(x for x, _ in pairs), 3),
                   candidate=round(mean(y for _, y in pairs), 3))
        for name, pairs in styles.items()
    }
    before_passed = stats["baseline_pass"]
    before_failed = stats["paired"] - before_passed
    stats["retention_rate"] = stats["retained"] / before_passed if before_passed else None
    stats["repair_rate"] = stats["repaired"] / before_failed if before_failed else None
    return stats


def load_votes(paths, cases):
    packs = [{case["rounds"][index]["ticket"] for case in cases} for index in (0, 1)]
    imported = {}
    for path in paths:
        data = read(path)
        if (not isinstance(data, dict) or set(data) != {"format", "saved_at", "current", "votes"}
                or data["format"] != "ajie-preferences/1" or not isinstance(data["votes"], list)):
            raise ValueError("请提供管理台导出的匿名投票进度 JSON")
        try:
            saved = datetime.fromisoformat(data["saved_at"])
            canonical = saved.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            if canonical != data["saved_at"] or not canonical.endswith("Z"):
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise ValueError("投票进度保存日期无效，请使用 UTC 毫秒时间") from exc
        choices = {}
        for row in data["votes"]:
            if (not isinstance(row, dict) or set(row) != {"ticket", "choice"} or not isinstance(row["ticket"], str)
                    or row["choice"] not in ("A", "B", "both_good", "both_bad", "skip", None)):
                raise ValueError("匿名投票记录格式错误")
            if row["ticket"] in choices:
                raise ValueError("匿名投票编号重复")
            choices[row["ticket"]] = row["choice"]
        if not isinstance(data["current"], str) or data["current"] not in choices or set(choices) not in packs:
            raise ValueError("投票进度与评审包不匹配，须使用同一轮的完整匿名编号")
        order = packs.index(set(choices))
        if order in imported:
            raise ValueError("同一轮评审只能提供一份最新进度")
        imported[order] = choices
    return imported


def vote_summary(items):
    counts = Counter(item["result"] for item in items)
    return dict(total=len(items), baseline=counts["baseline"], candidate=counts["candidate"],
                both_good=counts["both_good"], both_bad=counts["both_bad"], skipped=counts["skip"],
                pending=counts["pending"], dispute=counts["dispute"],
                confirmed=sum(item["confirmed"] for item in items),
                single=sum(item["single"] for item in items))


def preferences(paths, cases):
    imported = load_votes(paths, cases)
    results, topics = [], defaultdict(list)
    for case in cases:
        choices = []
        for index, packet in enumerate(case["rounds"]):
            if index not in imported:
                continue
            choice = imported[index][packet["ticket"]]
            choices.append(packet[choice] if choice in ("A", "B") else choice)
        decided = [choice for choice in choices if choice not in (None, "skip")]
        if not decided:
            result = "skip" if "skip" in choices else "pending"
        elif len(set(decided)) == 1:
            result = decided[0]
        else:
            result = "dispute"
        item = dict(id=case["id"], result=result, confirmed=len(decided) == 2 and result != "dispute",
                    single=len(decided) == 1, votes=choices)
        results.append(item)
        topics[case["issue"]].append(item)
    return dict(rounds=[index + 1 for index in sorted(imported)], overall=vote_summary(results),
                topics={name: vote_summary(items) for name, items in topics.items()}, cases=results)


def score(directory, resolve=None, reveal=False, votes=None):
    key = read(directory / "key.json")
    marks = load_scores(directory, key["cases"])
    final = decisions(resolve)
    results, disputes, critical = [], [], []
    routes = {side: Counter() for side in SIDES}
    by_topic = defaultdict(list)
    for case in key["cases"]:
        name = case["id"]
        item = dict(id=name, issue=case["issue"])
        for side in SIDES:
            turns = []
            for turn, checks in enumerate(case[side], 1):
                target = (name, side, turn)
                result = turn_result(target, marks[target], checks, case["axes"], final)
                if result["state"] == "dispute":
                    disputes.append(dict(id=name, side=side, turn=turn, ratings=marks[target]))
                if result["flags"]:
                    critical.append(dict(id=name, side=side, turn=turn, flags=result["flags"]))
                routes[side][result["route"]] += 1
                turns.append(result)
            item[side] = dict(state=result_class([t["state"] for t in turns]), turns=turns)
        item["fixed"] = all(t["route"] == "verified" for side in SIDES for t in item[side]["turns"])
        by_topic[item["issue"]].append(item)
        results.append(item)
    if final:
        raise ValueError("裁决未对应有效的复评分歧")
    if reveal:
        packets = {packet["ticket"]: packet for packet in rows(directory / "review-1.jsonl")}
        for item, case in zip(results, key["cases"]):
            if any(item[side]["state"] not in ("pass", "fail") for side in SIDES):
                continue
            match = case["rounds"][0]
            packet = packets[match["ticket"]]
            item["inputs"] = packet["turns"]
            for label in ("A", "B"):
                item[match[label]]["outputs"] = packet[label]
    fixed = [case for case in results if case["fixed"]]
    extra = {"preferences": preferences(votes, key["cases"])} if votes else {}
    return dict(split=key["split"], versions=key["versions"], overall=summarize(results), **extra,
                fixed=summarize(fixed), routes=routes,
                topics={name: summarize(items) for name, items in by_topic.items()},
                fixed_topics={name: summarize([item for item in items if item["fixed"]])
                              for name, items in by_topic.items()},
                disputes=disputes, critical=critical, cases=results, timings=key["timings"])


def print_summary(report):
    if "preferences" in report:
        poll = report["preferences"]
        print("匿名偏好，评审轮次", "、".join(map(str, poll["rounds"])))
        print("主题\t题数\t旧版好\t新版好\t都好\t都差\t跳过\t待评\t分歧\t两轮一致\t仅单轮")
        for name, item in [*poll["topics"].items(), ("全部", poll["overall"])]:
            print(name, *(item[k] for k in ("total", "baseline", "candidate", "both_good", "both_bad",
                                          "skipped", "pending", "dispute", "confirmed", "single")), sep="\t")
        for case in poll["cases"]:
            if case["result"] == "dispute":
                print("偏好分歧", case["id"])
    print("分组", report["split"], "两轮盲评汇总，未核实路由单独统计")
    print("主题\t总数\t可比\t原通过\t新通过\t修复\t退化\t保留\t都失败\t缺证\t待评\t分歧")
    for name, item in [*report["topics"].items(), ("全部", report["overall"]), ("固定路由", report["fixed"])]:
        print(name, *(item[k] for k in ("total", "paired", "baseline_pass", "candidate_pass", "repaired",
                                       "regressed", "retained", "both_failed", "missing", "pending", "dispute")),
              sep="\t")
    for side, counts in report["routes"].items():
        print("逐轮路由", SOURCES[side], "、".join(f"{ROUTES[k]} {n}" for k, n in counts.items()))
    for axis, item in report["overall"]["style"].items():
        print(axis, "配对轮数", item["n"], "原均分", item["baseline"], "新均分", item["candidate"])
    for item in report["critical"]:
        print("严重失误", item["id"], SOURCES[item["side"]], item["turn"], "、".join(FLAGS[k] for k in item["flags"]))
    for item in report["disputes"]:
        print("需裁决", item["id"], SOURCES[item["side"]], item["turn"])
    for case in report["cases"]:
        for index, text in enumerate(case.get("inputs", [])):
            print(case["id"], "第", index + 1, "轮", text)
            for side in SIDES:
                print(SOURCES[side], json.dumps(case[side]["outputs"][index], ensure_ascii=False))
        for side in SIDES:
            for turn, row in enumerate(case[side]["turns"], 1):
                if row["state"] == "missing":
                    print("未评", case["id"], SOURCES[side], turn, GAPS.get(row["gap"], "人工判为证据不足"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    compare_text = commands.add_parser("text", help="核对完整正文、句读、数字、运算符与尾句")
    compare_text.add_argument("--input", required=True, type=Path, help="逐条正文 JSONL")
    send = commands.add_parser("next", help="每题仅导出下一轮输入")
    send.add_argument("--answers", type=Path)
    pair = commands.add_parser("prepare", help="生成两轮匿名评审材料")
    for command in (send, pair):
        command.add_argument("--split", choices=("development", "holdout"), default="development")
        command.add_argument("--id", action="append", help="选择指定题号，可重复")
    for side in SIDES:
        pair.add_argument("--" + side, required=True, type=Path, help="答卷 JSONL")
        pair.add_argument("--" + side + "-version", help="冻结版本标识")
        pair.add_argument("--" + side + "-events", type=Path, help="验收事件流 JSONL")
    pair.add_argument("--recorded", action="store_true", help="只做录制替身演练")
    pair.add_argument("--report", type=Path, help="已有 tools.acceptance 的 report.json")
    pair.add_argument("--mapping", type=Path, help="验收 case_id 到题号或指定轮次的映射 JSON")
    pair.add_argument("--out", type=Path, required=True, help="新的本机评审目录")
    summarize_cmd = commands.add_parser("score", help="读取两轮人工判分")
    summarize_cmd.add_argument("--dir", type=Path, required=True)
    summarize_cmd.add_argument("--resolve", type=Path, help="人工裁决 JSONL")
    summarize_cmd.add_argument("--votes", type=Path, action="append", help="匿名投票进度，每轮各提供一份")
    summarize_cmd.add_argument("--json", action="store_true", help="输出完整 JSON")
    summarize_cmd.add_argument("--reveal", action="store_true", help="盲评完成后按版本显示逐题答案")
    args = parser.parse_args(argv)
    try:
        if args.command == "text":
            for index, item in enumerate(rows(args.input), 1):
                emit(dict(id=item.get("id", index), **text_comparison(item)))
            return
        if args.command == "score":
            result = score(args.dir, args.resolve, args.reveal, args.votes)
            if args.json:
                emit(result)
            else:
                print_summary(result)
            return
        cases = [c for c in catalog() if c["split"] == args.split and (not args.id or c["id"] in args.id)]
        if not cases or args.id and set(args.id) != {c["id"] for c in cases}:
            parser.error("题号与所选分组不符")
        if args.command == "next":
            prior = answers(args.answers, cases) if args.answers else {}
            for request in next_requests(cases, prior):
                emit(request)
            return
        measure = measurements(cases, args.report, args.mapping, args.baseline_events, args.candidate_events)
        versions = dict(baseline=args.baseline_version, candidate=args.candidate_version)
        prepare(cases, answers(args.baseline, cases), answers(args.candidate, cases),
                args.out, measure, args.recorded, versions)
        print("已生成两轮盲评材料，题目", len(cases), "配对测量", len(measure))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
