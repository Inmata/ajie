"""按本机片段编排合成群聊。原文与评分标准不进入聊天请求。"""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from .field import body, profile


INTERVALS = (5, 15, 30, 60, 90, 120)
ACTORS = {"甲": "a", "乙": "b", "丙": "c", "丁": "d", "戊": "e", "姐": "bot"}


def cases(split="development"):
    source = "group_holdout.jsonl" if split == "holdout" else "group_chat.jsonl"
    with Path(__file__).with_name(source).open(encoding="utf8") as stream:
        for row in map(json.loads, stream):
            speakers, turns = zip(*row["chat"])
            row.setdefault("gaps", [])
            row.setdefault("between", [])
            if (len(row["gaps"]) != len(turns) - 1 or any(g not in INTERVALS for g in row["gaps"])
                    or any(not 1 < turn <= len(turns) for turn, _, _ in row["between"])
                    or "quote_previous" in row and not 1 < row["quote_previous"] <= len(turns)):
                raise ValueError(f'{row["id"]} 插话或轮次时间不符')
            names = set(speakers) | {a for _, a, _ in row["between"]}
            if not names <= ACTORS.keys() - {"姐"} or not 0 <= row["quote"] <= len(row["prelude"]):
                raise ValueError(f'{row["id"]} 角色或引用缺失')
            row.update(split=split, kind="positive" if row["issue"] == "KEEP" else "dialogue",
                       context="甲乙丙丁戊表示不同群友，空白消息是单独艾特。", turns=list(turns))
            yield row


def requests(split="development"):
    start = datetime(2026, 1, 6, 15, tzinfo=timezone(timedelta(hours=8)))
    for n, case in enumerate(cases(split), 1):
        if case.get("media"):
            continue
        at = start + timedelta(minutes=10 * n)
        base = 910000 + n * 100
        actors = {name: f"wxid_test_{key}{n}" for name, key in ACTORS.items()}
        for turn, (name, text) in enumerate(case["chat"], 1):
            if turn == 1:
                lines = case["prelude"]
            else:
                at += timedelta(seconds=case["gaps"][turn - 2])
                lines = [(who, line) for i, who, line in case["between"] if i == turn]
            history = [dict(text=line, received_at=(at - timedelta(seconds=len(lines) - j)).isoformat(),
                            sender=actors[who], source_id=base + j, is_self=who == "姐",
                            bot_generated=who == "姐", confirmed_text=who == "姐")
                       for j, (who, line) in enumerate(lines)]
            base += len(lines)
            message = dict(case_id=f'{case["id"]}-{turn}', cohort="synthetic", source_id=base + 50 + turn,
                           arrived_at=at.isoformat(), room=f"70240{n:03d}@chatroom",
                           sender=actors[name], mode="mention", body=text, expectation="text_reply",
                           snapshot=history)
            if turn == case.get("empty_search_turn"):
                message["search_fixture"] = "empty"
            if turn == 1 and case["quote"]:
                message["reply_to"] = history[case["quote"] - 1]["source_id"]
            if turn == case.get("quote_previous"):
                message["reply_to"] = "previous_answer"
            yield message


def review_context(case):
    lines = [case["context"]]
    for n, (speaker, line) in enumerate(case["prelude"], 1):
        lines.append(("首轮引用 " if n == case["quote"] else "") +
                     ("A 姐" if speaker == "姐" else speaker) + "：" + line)
    turns = []
    for turn, (speaker, text) in enumerate(case["chat"], 1):
        extra = [f"{who}（插话）：{line}" for i, who, line in case["between"] if i == turn]
        if turn == case.get("quote_previous"):
            extra.append("（引用 A 姐上一轮送达的最后一条文字答复）")
        turns.append("\n".join([*extra, f"{speaker}：{text or '（只艾特）'}"]))
    return {**case, "context": "\n".join(lines), "turns": turns}


def roles(turns, chatter):
    names = {}
    speakers = [names.setdefault(person, len(names)) for person in turns]
    return speakers, [(turn, names.setdefault(person, len(names))) for turn, person in chatter]


def sequence(rows):
    # 用先后关系和粗略时间复刻同一段对话，账号和时间戳只在本机使用。
    gaps, chatter = [], []
    for turn, (previous, current) in enumerate(zip(rows, rows[1:]), 2):
        before, after = (datetime.fromisoformat(m["arrived_at"]) for m in (previous, current))
        seconds = (after - before).total_seconds()
        gaps.append(min(INTERVALS, key=lambda n: abs(n - seconds)))
        for r in current["snapshot"]:
            if (not r.get("is_self") and not r.get("bot_generated")
                    and before < datetime.fromisoformat(r["received_at"]) < after):
                chatter.append((turn, r["sender"]))
    return gaps, roles((r["sender"] for r in rows), chatter)


def check_sources(directory, split="development"):
    with (directory / f"{split}.jsonl").open(encoding="utf8") as stream:
        reference = {r["source_id"]: r for line in stream for r in json.loads(line)}
    if split == "holdout":
        sources = {r["case_id"]: i for i, r in reference.items()}
        chosen = json.loads((directory / "review-sample.json").read_text(encoding="utf8"))
        links = {case["id"]: [sources[key] for key in group] for case, group in zip(cases(split), chosen, strict=True)}
    else:
        with (directory / "adaptation.json").open(encoding="utf8") as stream:
            links = {r["id"]: r["sources"] for r in json.load(stream)}
    originals, variants, used = [], [], set()
    for case in cases(split):
        rows = [reference[i] for i in links.pop(case["id"])]
        gaps, order = sequence(rows)
        expected = roles((a for a, _ in case["chat"]), ((i, a) for i, a, _ in case["between"]))
        quotes = [bool(case["quote"]), *([False] * (len(rows) - 1))]
        if turn := case.get("quote_previous"):
            quotes[turn - 1] = True
            current, prior = rows[turn - 1], rows[turn - 2]
            cited = next((m for m in current["snapshot"] if m["source_id"] == current["reply_to"]), None)
            texts = [e["output"] for e in prior["receipts"] if e["kind"] == "text"
                     and e["status"] == "submitted" and e["purpose"] == "answer"]
            if not (cited and cited["is_self"] and cited["bot_generated"] and texts
                    and prior["source_id"] < cited["source_id"] < current["source_id"]
                    and body(cited["text"]).strip() == texts[-1].strip()):
                raise ValueError(f'{case["id"]} 追问没有引用上一轮实际文字答复')
        if gaps != case["gaps"] or order != expected or [bool(r["reply_to"]) for r in rows] != quotes:
            raise ValueError(f'{case["id"]} 发言人、节奏、插话或引用与本机片段不符')
        for row, rewrite in zip(rows, case["turns"], strict=True):
            original = body(row["body"])
            if profile([original]) != profile([rewrite]):
                raise ValueError(f'{case["id"]} 空艾特、短句、标点、字母、换行、表情或列表特征与原轮不符')
            if row["source_id"] in used or (rewrite and original == rewrite):
                raise ValueError(f'{case["id"]} 来源复用或未经改写')
            used.add(row["source_id"])
        episodes = {c["case_id"].rsplit("-", 1)[0] for c in rows}
        if len(episodes) != 1 or any(a["source_id"] >= b["source_id"] for a, b in zip(rows, rows[1:])):
            raise ValueError(f'{case["id"]} 轮次或来源不符')
        originals.extend(body(c["body"]) for c in rows)
        variants.extend(case["turns"])
    if links:
        raise ValueError("本机还有未对应的来源")
    before, after = profile(originals), profile(variants)
    if before["重复原句"] != after["重复原句"]:
        raise ValueError("改写后的重复提问次数发生变化")
    return before, after


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--split", choices=("development", "holdout"), default="development")
    parser.add_argument("--local", type=Path, help="可选，仅在本机核对取材，不写出原话或标识符")
    args = parser.parse_args()
    if args.local:
        before, after = check_sources(args.local, args.split)
        print("本机选段", before, "改写题", after)
    with args.out.open("x", encoding="utf8") as file:
        json.dump(dict(schema=1, cases=list(requests(args.split))), file, ensure_ascii=False)
