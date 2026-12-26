"""按本机开发片段的轮次编排合成群聊。题面与评分标准不进入聊天请求。"""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from .field import body, profile


INTERVALS = (5, 15, 30, 60, 90, 120)


def cases():
    with Path(__file__).with_suffix(".jsonl").open(encoding="utf8") as stream:
        for row in map(json.loads, stream):
            speakers, turns = zip(*row["chat"])
            row.setdefault("gaps", [])
            row.setdefault("between", [])
            if (len(row["gaps"]) != len(turns) - 1 or any(g not in INTERVALS for g in row["gaps"])
                    or any(not 1 < turn <= len(turns) for turn, _, _ in row["between"])):
                raise ValueError(f'{row["id"]} 插话或轮次时间不符')
            names = set(speakers) | {a for _, a, _ in row["between"]}
            if not names <= {"甲", "乙", "丙"} or not 0 <= row["quote"] <= len(row["prelude"]):
                raise ValueError(f'{row["id"]} 角色或引用缺失')
            row.update(split="development", kind="positive" if row["issue"] == "KEEP" else "dialogue",
                       context="甲乙丙表示不同群友，空白消息是单独艾特。", turns=list(turns))
            yield row


def requests():
    start = datetime(2026, 1, 6, 15, tzinfo=timezone(timedelta(hours=8)))
    for n, case in enumerate(cases(), 1):
        at = start + timedelta(minutes=10 * n)
        base = 910000 + n * 100
        role = {"甲": "a", "乙": "b", "丙": "c", "姐": "bot"}
        actors = {name: f"wxid_test_{key}{n}" for name, key in role.items()}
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
            if turn == 1 and case["quote"]:
                message["reply_to"] = history[case["quote"] - 1]["source_id"]
            yield message


def review_context(case):
    lines = [case["context"]]
    for n, (speaker, line) in enumerate(case["prelude"], 1):
        lines.append(("首轮引用 " if n == case["quote"] else "") +
                     ("A 姐" if speaker == "姐" else speaker) + "：" + line)
    turns = []
    for turn, (speaker, text) in enumerate(case["chat"], 1):
        extra = [f"{who}（插话）：{line}" for i, who, line in case["between"] if i == turn]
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


def check_sources(directory):
    with (directory / "development.jsonl").open(encoding="utf8") as stream:
        reference = {r["source_id"]: r for line in stream for r in json.loads(line)}
    with (directory / "adaptation.json").open(encoding="utf8") as stream:
        links = {r["id"]: r["sources"] for r in json.load(stream)}
    originals, variants, used = [], [], set()
    for case in cases():
        rows = [reference[i] for i in links.pop(case["id"])]
        gaps, order = sequence(rows)
        expected = roles((a for a, _ in case["chat"]), ((i, a) for i, a, _ in case["between"]))
        if (gaps != case["gaps"] or order != expected
                or [bool(r["reply_to"]) for r in rows] != [bool(case["quote"]), *([False] * (len(rows) - 1))]):
            raise ValueError(f'{case["id"]} 发言人、节奏、插话或引用与本机片段不符')
        for row, rewrite in zip(rows, case["turns"], strict=True):
            if row["source_id"] in used or (rewrite and body(row["body"]) == rewrite):
                raise ValueError(f'{case["id"]} 来源复用或未经改写')
            used.add(row["source_id"])
        episodes = {c["case_id"].rsplit("-", 1)[0] for c in rows}
        if len(episodes) != 1 or any(a["source_id"] >= b["source_id"] for a, b in zip(rows, rows[1:])):
            raise ValueError(f'{case["id"]} 轮次或来源不符')
        originals.extend(body(c["body"]) for c in rows)
        variants.extend(case["turns"])
    if links:
        raise ValueError("本机还有未对应的来源")
    return profile(originals), profile(variants)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--local", type=Path, help="可选，仅在本机核对取材，不写出原话或标识符")
    args = parser.parse_args()
    if args.local:
        before, after = check_sources(args.local)
        print("本机选段", before, "改写题", after)
    with args.out.open("x", encoding="utf8") as file:
        json.dump(dict(schema=1, cases=list(requests())), file, ensure_ascii=False)
