"""直接从合成回放的原始收件事件和已核对的网关账单生成匿名评审包。"""
from __future__ import annotations

import argparse
from hashlib import sha256
from time import time
from pathlib import Path
import re

from tools.acceptance.gateway import HELIUM_LOW, reconcile_billing
from tools.acceptance.run import billing_rows, retake_cases, route_audit
from tools.acceptance.replay import SYNTHETIC_CREATOR
from tools.acceptance.report import WRITE_PURPOSES, build_report, delivery_evidence, read_events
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
    lines = []
    for m in request.get("snapshot", ()):
        role = "A 姐" if m["is_self"] else "提问者" if m["sender"] == request["sender"] else "另一位群友"
        if request.get("creator") == m["sender"] and not m["is_self"]:
            role += f"（{SYNTHETIC_CREATOR}，创造者）"
        lines.append((role, m["text"]))
    return lines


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
                and source["status"] == call["status"] == "ok"
                and source["purpose"] == call["purpose"] and call["purpose"] in WRITE_PURPOSES
                and call.get("evidence") == "live" and HELIUM_LOW.verified({**source, **call})):
            raise ValueError("请求和已核实的 Helium low 回执不匹配")
        seen.add(key)
    attempt = {k: call[k] for k in ("provider", "model", "served_model", "reasoning_effort", "status")}
    start = observation["ingress_ns"]
    records = []
    deliveries = []
    for event in stream:
        # 题面允许搜索和实际调用过搜索是两回事。评审只看替身回执，不带查询词和内部字段。
        search = (event["kind"] == "stage" and event.get("stage") == "模拟搜索未返回内容"
                  and event.get("status") == "empty")
        if event["kind"] == "received" and event.get("verified"):
            if event["medium"] != "text" or not event.get("body"):
                raise ValueError("本组仅支持有收件正文的文字题")
        elif event["kind"] != "submitted" and not search:
            continue
        if not start <= event["at_ns"] <= observation["end_ns"]:
            raise ValueError("收件回执超出当前请求的记录范围")
        if search:
            records.append(dict(kind="tool", stage=event["stage"], verified=True,
                                at_ms=round((event["at_ns"] - start) / 1e6, 3)))
        else:
            deliveries.append(event)
    _, received, _, gaps = delivery_evidence(sorted(deliveries, key=lambda event: event["at_ns"]))
    if gaps:
        raise ValueError("收件分段缺失或与提交记录不符")
    evidence = ["receipt"] if received else []
    if records:
        evidence.append("tool")
    for event in received:
        records.append(dict(kind=event["purpose"], text=event["body"], medium="text", verified=True,
                            at_ms=round((event["at_ns"] - start) / 1e6, 3)))
    if sum(event["kind"] == "answer" for event in records) != observation["confirmed_answers"]:
        raise ValueError("收件记录和统计的段数不匹配")
    return dict(events=sorted(records, key=lambda row: row["at_ms"]), evidence=evidence,
                route=dict(**attempt, verified=True, attempts=[attempt], writing_calls=len(writes)))


def replay_inputs(folder, report, retakes):
    streams = {side: {} for side in SIDES}
    conditions = {}
    questions = {}
    expected = None
    earliest = time()
    for attempt, path in enumerate((folder, *retakes)):
        data = read(path / "report/report.json") if attempt else report
        audit = data.get("route_audit") or {}
        if not audit.get("valid") and attempt == len(retakes):
            raise ValueError("请先核实两侧实际网关路由")
        received = {side: set() for side in SIDES}
        for run in data["runs"]:
            match = re.fullmatch(r"(synthetic-\d+)-(baseline|candidate)", run["leg"])
            if not match or not run["live_gateway"] or run["recorded_response"] or run["offline_http_fixture"]:
                raise ValueError("需要全程真实主答的合成回放")
            block, side = match.groups()
            manifest = path / (block + ".json")
            if retakes:
                earliest = min(earliest, manifest.stat().st_mtime)
                if sha256(manifest.read_bytes()).hexdigest() != run["manifest_sha256"]:
                    raise ValueError("补测清单与实际回放输入不符")
            settings = tuple(run.get(k) for k in ("commit", "tracked_patch_sha256", "untracked_source_sha256",
                                                  "batch_size", "time_scale", "max_gap", "fixed_route"))
            if conditions.setdefault(side, settings) != settings:
                raise ValueError("同一侧的版本、并发、时间或路由条件不一致")
            rows = read_events(path / run["leg"] / "events.jsonl")
            for request in read(manifest)["cases"]:
                uid = request["case_id"]
                if uid in received[side] or questions.setdefault(uid, request) != request:
                    raise ValueError(f"重复请求或两侧群聊前情、对象、时间不一致，{uid}")
                received[side].add(uid)
                streams[side][uid] = rows.get(uid, [])
        if expected is not None and any(ids != expected for ids in received.values()):
            raise ValueError("补测须原样覆盖路由未核实的整段双侧对话")
        if attempt < len(retakes):
            failed = retake_cases([questions[uid] for uid in received["baseline"]], audit)
            if not failed:
                raise ValueError("没有可按路由补测的合成题")
            expected = {q["case_id"] for q in failed}
    if retakes:
        # 各次报告不留账号标识。用同一份本地账单核对最终选中的所有回复。
        flat = [e for side in SIDES for rows in streams[side].values() for e in rows]
        billed = iter(reconcile_billing(flat, billing_rows(time() - earliest)))
        for side in SIDES:
            for uid, rows in streams[side].items():
                streams[side][uid] = [next(billed) for _ in rows]
        combined = {s: [e for rows in streams[s].values() for e in rows] for s in SIDES}
        if not route_audit(combined, HELIUM_LOW)["valid"]:
            raise ValueError("合并后路由或账号未核实，保留所有原始记录")
        report = build_report(streams["baseline"], streams["candidate"], questions)
    return questions, streams, {s: data[0] for s, data in conditions.items()}, report["pairs"]


def replay_library(questions):
    library = {case["id"]: case for case in catalog()}
    grouped = [uid for uid in questions if uid.startswith("GRP")]
    if grouped:
        split = "holdout" if any(uid.startswith("GRPH") for uid in grouped) else "development"
        expected = {r["case_id"]: r for r in group_chat.requests(split)}
        for uid in grouped:
            if expected.get(uid) != questions[uid]:
                raise ValueError(f"群聊前情、对象或题面不匹配，{uid}")
        library.update((case["id"], case) for case in group_chat.cases(split))
    return library


def convert(folder, out, *, retakes=()):
    report = read(folder / "report/report.json")
    questions, streams, versions, pairs = replay_inputs(folder, report, retakes)
    library = replay_library(questions)
    turns, history = {}, {}
    for ident, request in questions.items():
        name, number = ident.rsplit("-", 1)
        index = int(number) - 1
        case = library.get(name)
        if (not case or not 0 <= index < len(case["turns"]) or case["turns"][index] != request["body"]
                or request["cohort"] != "synthetic" or any(not streams[s].get(ident) for s in SIDES)):
            raise ValueError(f"缺少双侧记录或题面不匹配，{ident}")
        turns[ident] = name, index
        if index == 0:
            history[name] = prelude(request)

    sheets = {side: {} for side in SIDES}
    timing = {}
    for pair in pairs:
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
    parser.add_argument("--retake", type=Path, action="append", default=[], help="按时间顺序加入整段双侧补测目录")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    count, n = convert(args.folder, args.out, retakes=args.retake)
    print(f"匿名评审包已生成，共 {count} 题、{n} 轮。")
