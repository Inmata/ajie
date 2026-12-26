"""直接从合成回放的原始收件事件和已核对的网关账单生成匿名评审包。"""
from __future__ import annotations

import argparse
from pathlib import Path
import re

from tools.acceptance.gateway import HELIUM_LOW
from tools.acceptance.report import delivery_evidence, read_events
from . import group_chat
from .answers import SIDES, measure_side
from .compare import prepare
from .run import catalog, read


def with_context(case, snapshot):
    if "chat" in case:
        return group_chat.review_context(case)
    if not snapshot:
        return case
    lines = [case["context"], "模型实际收到的合成前情"]
    for speaker, text in snapshot:
        lines.append(f"{speaker}：{text}")
    return {**case, "context": "\n".join(lines)}


def prelude(request):
    return [("A 姐" if m["is_self"] else "提问者" if m["sender"] == request["sender"] else "另一位群友",
             m["text"]) for m in request.get("snapshot", ())]


def response(observation, stream):
    if observation["cohort"] != "synthetic" or any(e["cohort"] != "synthetic" for e in stream):
        raise ValueError("只可导入改写的合成题")
    calls = observation["calls"]
    writes = [e for e in stream if e["kind"] == "model" and e.get("pinned_route")]
    if not writes or len(writes) != len(calls):
        raise ValueError("写回复请求和回执数量不一致")
    # 应用可以要求重写。每次写作的网关路由均需独立核实，时间与用量保留所有调用。
    seen = set()
    for source, call in zip(writes, calls):
        key = call.get("response_id")
        if not (key and key == source.get("response_id") and key not in seen
                and source["status"] == call["status"] == "ok" and call["purpose"] == "写回复"
                and call.get("evidence") == "live" and HELIUM_LOW.verified({**source, **call})):
            raise ValueError("请求和已核实的 Helium low 回执不匹配")
        seen.add(key)
    attempt = {k: call[k] for k in ("provider", "model", "served_model", "reasoning_effort", "status")}
    start = observation["ingress_ns"]
    records = []
    deliveries = []
    for event in stream:
        if event["kind"] == "received" and event.get("verified"):
            if event["medium"] != "text" or not event.get("body"):
                raise ValueError("本组仅支持有收件正文的文字题")
        elif event["kind"] != "submitted":
            continue
        if not start <= event["at_ns"] <= observation["end_ns"]:
            raise ValueError("收件回执超出当前请求的记录范围")
        deliveries.append(event)
    _, received, _, gaps = delivery_evidence(sorted(deliveries, key=lambda event: event["at_ns"]))
    if gaps:
        raise ValueError("收件分段缺失或与提交记录不符")
    for event in received:
        records.append(dict(kind=event["purpose"], text=event["body"], medium="text", verified=True,
                            at_ms=round((event["at_ns"] - start) / 1e6, 3)))
    if sum(event["kind"] == "answer" for event in records) != observation["confirmed_answers"]:
        raise ValueError("收件记录和统计的段数不匹配")
    return dict(events=records, evidence=["receipt"] if records else [],
                route=dict(**attempt, verified=True, attempts=[attempt], writing_calls=len(writes)))


def convert(folder, out):
    report = read(folder / "report/report.json")
    if not (report.get("route_audit") or {}).get("valid"):
        raise ValueError("请先核实两侧实际网关路由")
    streams = {side: {} for side in SIDES}
    versions = {}
    group = any(p["case_id"].startswith("GRP") for p in report["pairs"])
    split = "holdout" if any(p["case_id"].startswith("GRPH") for p in report["pairs"]) else "development"
    library = {case["id"]: case for case in (group_chat.cases(split) if group else catalog())}
    expected = {r["case_id"]: r for r in group_chat.requests(split)} if group else {}
    turns, history = {}, {}
    for run in report["runs"]:
        match = re.fullmatch(r"(synthetic-\d+)-(baseline|candidate)", run["leg"])
        if not match or not run["live_gateway"] or run["recorded_response"] or run["offline_http_fixture"]:
            raise ValueError("需要全程真实主答的合成回放")
        block, side = match.groups()
        if versions.setdefault(side, run["commit"]) != run["commit"]:
            raise ValueError("同一侧的提交版本不一致")
        rows = read_events(folder / run["leg"] / "events.jsonl")
        for request in read(folder / (block + ".json"))["cases"]:
            ident = request["case_id"]
            if group and expected.get(ident) != request:
                raise ValueError(f"群聊前情、对象或题面不匹配，{ident}")
            name, number = ident.rsplit("-", 1)
            index = int(number) - 1
            case = library.get(name)
            if (not case or not 0 <= index < len(case["turns"]) or case["turns"][index] != request["body"]
                    or request["cohort"] != "synthetic" or ident in streams[side]):
                raise ValueError(f"重复请求或题面不匹配，{ident}")
            turns[ident] = name, index
            if index == 0:
                snapshot = prelude(request)
                if history.setdefault(name, snapshot) != snapshot:
                    raise ValueError(f"两侧群聊前情不一致，{ident}")
            streams[side][ident] = rows[ident]

    sheets = {side: {} for side in SIDES}
    timing = {}
    for pair in report["pairs"]:
        ident = pair["case_id"]
        name, index = turns.pop(ident)
        measures = {}
        for side in SIDES:
            row = sheets[side].setdefault(name, dict(id=name, outputs=[None] * len(library[name]["turns"])))
            row["outputs"][index] = response(pair[side], streams[side][ident])
            measures[side] = measure_side(pair[side])
        timing[name, index + 1] = dict(**measures, comparable=pair["comparable"],
                                      first_answer_delta_ms=pair.get("first_answer_delta_ms"))
    if turns or any(None in row["outputs"] for row in sheets["candidate"].values()):
        raise ValueError("存在未完成的题目或轮次")
    selected = [with_context(case, history[name]) for name, case in library.items() if name in sheets["candidate"]]
    if len({case["split"] for case in selected}) != 1:
        raise ValueError("开发与保留题应分开盲评")
    prepare(selected, sheets["baseline"], sheets["candidate"], out, timing, versions=versions)
    return len(selected), len(timing)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    count, n = convert(args.folder, args.out)
    print(f"匿名评审包已生成，共 {count} 题、{n} 轮。")
