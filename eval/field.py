"""从本机已核对的收件索引冻结群聊。原文及身份只进本机历史集。"""
from __future__ import annotations

import argparse
from collections import defaultdict, deque
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import sqlite3

from tools.acceptance.corpus import recent_snapshot
from wxbot_framework.storage.diagnostic_sqlite import diagnostic_reader

from .run import HERE, read, submitted

# 用来切分评测段落，不改变机器人的接话窗口。
GAP = timedelta(minutes=2)
PUNCTUATION = re.compile(r"[，。？！；、,.!?]")
FACE = re.compile(r"\[[a-zA-Z!\u3400-\u9fff]+\]")


def body(text):
    if not text.startswith("@"):
        return text
    return text.partition("\u2005" if "\u2005" in text else " ")[2].strip()


def profile(lines):
    n = len(lines)
    return {"条数": n, "空艾特": lines.count(""), "不超过八字": sum(len(s) <= 8 for s in lines),
            "无常用标点": sum(not PUNCTUATION.search(s) for s in lines),
            "含英文字母": sum(bool(re.search("[a-zA-Z]", s)) for s in lines),
            "换行": sum(s.count("\n") for s in lines),
            "方括号表情": sum(len(FACE.findall(s)) for s in lines),
            "项目符号": sum(s.count("•") for s in lines),
            "加号": sum(s.count("+") for s in lines),
            "重复原句": n - len(set(lines))}


def earlier_sources(index, scenes):
    seen = set()
    for scene in scenes:
        seen.update((scene["source_id"], scene.get("reply_to")))
        for m in scene["snapshot"]:
            seen.update((m["source_id"], m.get("reply_to")))
        seen.update(m["id"] for m in scene.get("observed", ()))
    for replies in index.get("praise", {}).values():
        for m in replies:
            seen.update((m["id"], m.get("reply_to")))
    return seen - {0, None}


def episodes(cases, seen):
    groups = []
    for case in sorted(cases, key=lambda c: (c["account"], c["room"], c["arrived_at"], c["source_id"])):
        when = datetime.fromisoformat(case["arrived_at"])
        room = case["account"], case["room"]
        if not groups or room != previous or when - last > GAP:
            groups.append([])
        groups[-1].append(case)
        previous, last = room, when

    # 旧版本引用过的原话、同一组的追问、跨组引用和重复问题，始终归同一侧。
    linked = defaultdict(set)
    development = set()
    for i, group in enumerate(groups):
        for source in group:
            for number in (source["source_id"], source["reply_to"]):
                if number:
                    linked[number].add(i)
                    if number in seen:
                        development.add(i)
            normal = "".join(re.findall(r"\w+", body(source["body"]).casefold()))
            if normal:
                linked[normal].add(i)
    neighbours = defaultdict(set)
    for occurrences in linked.values():
        if len(occurrences) > 1:
            for i in occurrences:
                neighbours[i].update(occurrences)
    pending = list(development)
    while pending:
        for j in neighbours[pending.pop()] - development:
            development.add(j)
            pending.append(j)
    return [("development" if i in development else "holdout", group) for i, group in enumerate(groups)]


def load(db, index):
    db.row_factory = sqlite3.Row
    db.execute("BEGIN")
    cases = []
    windows = {}
    for item in sorted(index["history"], key=lambda row: row["id"]):
        if not item["direct"]:
            continue
        source = db.execute("SELECT * FROM messages WHERE id=?", (item["id"],)).fetchone()
        if not source or datetime.fromisoformat(source["received_at"]) != datetime.fromisoformat(item["at"]) or source["is_self"] or source["bot_generated"]:
            raise ValueError("消息与冻结索引不一致，请使用同一份历史库")
        key = source["account"], source["room"]
        if key not in windows:
            windows[key] = (source["id"], deque(recent_snapshot(db, source), maxlen=40))
        after, window = windows[key]
        window.extend(dict(row) for row in db.execute(
            """SELECT id AS source_id,sender_id AS sender,text,received_at,is_self,bot_generated,
                      context_message_id,context_kind,reply_to FROM messages
               WHERE account=? AND room=? AND id>=? AND id<? ORDER BY id""", (*key, after, source["id"])))
        if any(datetime.fromisoformat(m["received_at"]) > datetime.fromisoformat(source["received_at"]) for m in window):
            window = deque(recent_snapshot(db, source), maxlen=40)
        windows[key] = source["id"], window
        receipts = []
        for event in item["events"]:
            record = db.execute("""SELECT output,kind,status,created_at FROM reply_receipts
                                   WHERE id=? AND source_id=? AND account=? AND room=?""",
                                (event["id"], source["id"], source["account"], source["room"])).fetchone()
            if not record or any(record[k] != event[k] for k in ("kind", "status", "created_at")):
                raise ValueError("回执与来源不一致，不能把其他轮次的答复拼进来")
            receipts.append({**event, "output": record["output"]})
        cases.append(dict(cohort="history", source_id=source["id"], account=source["account"], room=source["room"],
                          sender=source["sender_id"], arrived_at=source["received_at"], body=source["text"],
                          reply_to=source["reply_to"], context_message_id=source["context_message_id"],
                          context_kind=source["context_kind"], mode="mention", receipts=receipts,
                          snapshot=list(window)))
    if len(cases) != len({c["source_id"] for c in cases}):
        raise ValueError("收件索引包含重复消息")
    return cases


def freeze(index, scenes, cases, reviewed=()):
    split = episodes(cases, earlier_sources(index, scenes).union(reviewed))
    protected = {c["source_id"] for side, group in split if side == "holdout" for c in group}
    result = {"development": [], "holdout": []}
    floors = {}
    for n, (side, group) in enumerate(split, 1):
        people = {}
        room = group[0]["account"], group[0]["room"]
        if side == "holdout":
            # 略去上一段未见题的发言和回执，允许保留下一轮用户现场贴出的引用素材。
            floor = max(datetime.fromisoformat(t) for c in group
                        for t in (c["arrived_at"], *(r["created_at"] for r in c["receipts"])))
            floors[room] = floor
        for turn, c in enumerate(group, 1):
            c["case_id"] = f"CHAT{n:03}-{turn}"
            c["speaker"] = people.setdefault(c["sender"], len(people) + 1)
            if side == "development":
                c["snapshot"] = [r for r in c["snapshot"]
                                 if (room not in floors or datetime.fromisoformat(r["received_at"]) > floors[room])
                                 and r["source_id"] not in protected and r.get("reply_to") not in protected]
        result[side].append(group)
    return result


def summarize(groups):
    cases = [c for group in groups for c in group]
    return {**profile([body(c["body"]) for c in cases]), "片段": len(groups),
            "多人交错": sum(any(c["speaker"] > 1 for c in g) for g in groups),
            "有后续": sum(len(g) > 1 for g in groups), "有提示": sum(bool(submitted(c, "progress")) for c in cases),
            "未见正文": sum(not submitted(c, "answer") for c in cases)}


def review_sample(groups, size=32):
    """先确定题号，再查看内容。按现场比例选单问、同人追问、多人交错。"""
    if len(groups) <= size:
        return list(groups)
    strata = defaultdict(list)
    for index, group in enumerate(groups):
        kind = "single" if len(group) == 1 else "multi" if any(r["speaker"] > 1 for r in group) else "same"
        strata[kind].append(index)
    counts = {}
    remainders = {}
    for kind, indexes in strata.items():
        counts[kind], remainders[kind] = divmod(len(indexes) * size, len(groups))
    for kind in sorted(strata, key=remainders.get, reverse=True)[:size - sum(counts.values())]:
        counts[kind] += 1
    chosen = []
    for kind, indexes in strata.items():
        n = counts[kind]
        chosen.extend(indexes[(2 * i + 1) * len(indexes) // (2 * n)] for i in range(n))
    return [groups[i] for i in sorted(chosen)]


def replay_groups(groups):
    """整段都具备已提交的直接文字答复才走历史回放，其他片段仍进现场评审。"""
    selected = []
    for i, group in enumerate(groups, 1):
        if not all(c["receipts"] and not body(c["body"]).startswith(("/", "／")) and
                   all(r["kind"] == "text" and r["purpose"] == "answer" and r["status"] == "submitted"
                       for r in c["receipts"]) and
                   (not c["reply_to"] or any(m["source_id"] == c["reply_to"] for m in c["snapshot"]))
                   for c in group):
            continue
        for c in group:
            selected.append({**c, "room": f"906{i:06}@chatroom"})
    return selected


def reviewed_sources(directory):
    chosen = {key for group in read(directory / "review-sample.json") for key in group}
    with (directory / "holdout.jsonl").open(encoding="utf8") as stream:
        sources = {q["case_id"]: q["source_id"] for line in stream for q in json.loads(line)}
    return {sources[key] for key in chosen}


def run(source, database, out, reviewed=()):
    index = read(source / "index.json")
    with diagnostic_reader(database.resolve()) as db:
        cases = load(db, index)
    result = freeze(index, read(source / "scenes.json")["cases"], cases, reviewed)
    out.mkdir(parents=True, exist_ok=False)
    for side, groups in result.items():
        print(side, summarize(groups))
        with (out / f"{side}.jsonl").open("x", encoding="utf8") as stream:
            for group in groups:
                print(json.dumps(group), file=stream)
        with (out / f"{side}-text.json").open("x", encoding="utf8") as stream:
            json.dump({"schema": 1, "cases": replay_groups(groups)}, stream, ensure_ascii=False)
    selection = [[c["case_id"] for c in g] for g in review_sample(result["holdout"])]
    with (out / "review-sample.json").open("x", encoding="utf8") as stream:
        json.dump(selection, stream)
    print("全部直接艾特", summarize(result["development"] + result["holdout"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="已核验的本机收件索引目录")
    parser.add_argument("--database", type=Path, required=True, help="对应的未裁剪历史库，只读打开")
    parser.add_argument("--reviewed", type=Path, action="append", default=[], help="同一份记录中已盲评的冻结目录，可多次传入")
    parser.add_argument("--name", required=True, help="在本仓库 .runtime 下新建一个本机目录")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", args.name):
        parser.error("目录名只使用字母、数字、下划线或连字符")
    used = {source for directory in args.reviewed for source in reviewed_sources(directory)}
    run(args.source, args.database, HERE.parent / ".runtime" / args.name, used)
