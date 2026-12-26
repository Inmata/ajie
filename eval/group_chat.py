"""按本机开发片段的轮次编排合成群聊。题面与评分标准不进入聊天请求。"""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from .field import body, profile


def cases():
    with Path(__file__).with_suffix(".jsonl").open(encoding="utf8") as stream:
        for row in map(json.loads, stream):
            speakers, turns = zip(*row["chat"])
            names = set(speakers)
            if not names <= {"甲", "乙", "丙"} or not 0 <= row["quote"] <= len(row["prelude"]):
                raise ValueError(f'{row["id"]} 角色或引用缺失')
            row.update(split="development", kind="positive" if row["issue"] == "KEEP" else "dialogue",
                       context="甲乙丙表示不同群友，空白消息是单独艾特。", turns=list(turns))
            yield row


def requests():
    start = datetime(2026, 1, 6, 15, tzinfo=timezone(timedelta(hours=8)))
    for n, case in enumerate(cases(), 1):
        at = start + timedelta(minutes=n)
        base = 910000 + n * 100
        role = {"甲": "a", "乙": "b", "丙": "c", "姐": "bot"}
        actors = {name: f"wxid_test_{key}{n}" for name, key in role.items()}
        history = [dict(text=text, received_at=(at - timedelta(seconds=len(case["prelude"]) - j)).isoformat(),
                        sender=actors[name], source_id=base + j, is_self=name == "姐",
                        bot_generated=name == "姐", confirmed_text=name == "姐")
                   for j, (name, text) in enumerate(case["prelude"])]
        for turn, (name, text) in enumerate(case["chat"], 1):
            message = dict(case_id=f'{case["id"]}-{turn}', cohort="synthetic", source_id=base + 50 + turn,
                           arrived_at=(at + timedelta(seconds=turn)).isoformat(), room=f"70240{n:03d}@chatroom",
                           sender=actors[name], mode="mention", body=text, expectation="text_reply",
                           snapshot=history if turn == 1 else [])
            if turn == 1 and case["quote"]:
                message["reply_to"] = history[case["quote"] - 1]["source_id"]
            yield message


def review_context(case):
    lines = [case["context"]]
    for n, (speaker, line) in enumerate(case["prelude"], 1):
        lines.append(("首轮引用 " if n == case["quote"] else "") +
                     ("A 姐" if speaker == "姐" else speaker) + "：" + line)
    return {**case, "context": "\n".join(lines), "turns": [
        f"{speaker}：{text or '（只艾特）'}" for speaker, text in case["chat"]]}


def check_sources(directory):
    with (directory / "development.jsonl").open(encoding="utf8") as stream:
        reference = {r["source_id"]: r for line in stream for r in json.loads(line)}
    with (directory / "adaptation.json").open(encoding="utf8") as stream:
        links = {r["id"]: r["sources"] for r in json.load(stream)}
    originals, variants = [], []
    for case in cases():
        rows = [reference[i] for i in links.pop(case["id"])]
        observed = {}
        expected = {}
        before = [observed.setdefault(c["sender"], len(observed)) for c in rows]
        after = [expected.setdefault(actor, len(expected)) for actor, _ in case["chat"]]
        episodes = {c["case_id"].rsplit("-", 1)[0] for c in rows}
        if (before != after or len(episodes) != 1 or any(a["source_id"] >= b["source_id"]
                                                         for a, b in zip(rows, rows[1:]))):
            raise ValueError(f'{case["id"]} 轮次、来源或发言人顺序不符')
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
