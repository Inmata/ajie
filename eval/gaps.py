"""用冻结索引和场景快照离线核对缺少首答提交的轮次。输出仅含序号和固定标签。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from tools.acceptance.report import WRITE_PURPOSES


SHOWS = {(): "均无", ("progress",): "仅进度", ("status",): "仅状态",
         ("progress", "status"): "进度和状态"}


def submitted(row):
    return {event["purpose"] for event in row["events"] if event["status"] == "submitted"}


def reasks(cases, positions, answers, missing):
    links = {}
    for case in cases:
        later = positions.get(case["source_id"])
        if later not in answers or not case["body"].strip():
            continue
        for message in case["snapshot"]:
            original = positions.get(message["source_id"])
            if (original in missing and original < later and message["sender"] == case["sender"]
                    and not message["is_self"] and not message["bot_generated"]
                    and message["text"].strip() == case["body"].strip()):
                links[original] = min(later, links.get(original, later))
    return links


def describe(row, later):
    closed = row["closed"] or {}
    if closed.get("submitted") is True:
        return "关闭标记与提交记录不一致"
    if closed.get("reason") == "superseded" and closed.get("successor"):
        return "有后续轮次替换记录"
    if closed.get("reason") == "not_submitted" and closed.get("attempted") is True:
        return "有发送入口拒收记录"
    if closed.get("attempted") is True:
        return "有发送尝试，结果未确认"
    if closed.get("interrupted") is True:
        writes = sorted((call for call in row["models"] if call["purpose"] in WRITE_PURPOSES),
                        key=lambda call: call["start_ns"])
        if writes and writes[-1]["error"] == "LLMTimeoutError":
            return "最后一次写回复超时后中断"
        if writes and writes[-1]["error"] is None:
            if any(call["error"] == "LLMTimeoutError" for call in writes[:-1]):
                return "写回复曾超时，后续写回复成功后仍中断"
            if closed.get("stage") == "准备发送文字":
                return "写回复完成，准备发送文字时中断"
        return "有中断记录，原因待核实"
    if closed.get("submitted") is False:
        return "关闭时未提交，原因待核实"
    if later is not None:
        return "同一发言人原文重问，后续轮次有答复提交"
    return "缺少可归因记录"


def review(index, cases):
    history = index["history"]
    positions = {row["id"]: number for number, row in enumerate(history, 1)}
    if len(positions) != len(history):
        raise ValueError("冻结历史包含重复轮次")
    direct = {n: row for n, row in enumerate(history, 1) if row["direct"]}
    purposes = {n: submitted(row) for n, row in direct.items()}
    answered = {n for n, labels in purposes.items() if "answer" in labels}
    missing = direct.keys() - answered
    links = reasks(cases, positions, answered, missing)
    rows = []
    for n in sorted(missing):
        later = links.get(n)
        item = {"序号": n, "反馈": SHOWS[tuple(sorted(purposes[n] & {"progress", "status"}))],
                "归因": describe(direct[n], later)}
        if later is not None:
            item["重问序号"] = later
        rows.append(item)
    return {"计量边界": "后台已有提交记录", "直接艾特": len(direct), "有首答提交": len(answered),
            "缺少首答提交": len(rows), "反馈分布": dict(Counter(row["反馈"] for row in rows)),
            "归因分布": dict(Counter(row["归因"] for row in rows)), "逐条": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="冻结资料目录")
    args = parser.parse_args(argv)
    try:
        index = json.loads((args.folder / "index.json").read_text(encoding="utf-8-sig"))
        scenes = json.loads((args.folder / "scenes.json").read_text(encoding="utf-8-sig"))
        result = review(index, scenes["cases"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        parser.exit(2, "无法读取冻结索引和场景，或资料结构无效。\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
