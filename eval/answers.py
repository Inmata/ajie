"""改写题答卷、逐轮输入与验收证据。不会访问模型、微信或附件。"""
import json

from tools.acceptance.report import build_report, read_events

from .run import output_turns, read
from .textdiff import text_comparison

SIDES = ("baseline", "candidate")
MODELS = {"gemini-helium", "agy-tui/gemini-helium"}
EVENT_KEYS = ("kind", "text", "at_ms", "duration_ms", "purpose", "medium", "stage", "status", "verified")
TIMING_KEYS = (
    "source", "cohort", "state", "ingress_ns", "end_ns", "first_submission_ns", "first_answer_ns",
    "first_progress_ms", "first_answer_ms", "first_backend_answer_ms", "final_answer_ms",
    "confirmed_answers", "unknown_receipts", "unverified_receipts", "late_receipts", "gaps",
    "first_answer_coverage", "final_answer_coverage", "preparation_coverage",
    "gateway_extra_attempts", "gateway_unknown_calls", "gateway_retry_detail",
)


def rows(path):
    with path.open(encoding="utf-8-sig") as source:
        for line_no, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path.name} 第 {line_no} 行 JSON 无效") from exc
            if not isinstance(value, dict):
                raise ValueError(f"{path.name} 第 {line_no} 行应为对象")
            yield value


def answers(path, cases):
    selected = {c["id"]: c for c in cases}
    results = {}
    for row in rows(path):
        name = row.get("id")
        if name not in selected or name in results:
            raise ValueError(f"答卷有重复题号或题目超出选定范围 {name}")
        outputs = output_turns(selected[name], row.get("outputs"), partial=True)
        results[name] = dict(row, outputs=outputs)
    return results


def events(output):
    if output is None:
        return []
    if isinstance(output, str):
        return [{"kind": "answer", "text": output}] if output.strip() else []
    if not isinstance(output, dict):
        raise ValueError("每轮应填写答复文字或事件对象")
    items = output.get("events", [output])
    if not isinstance(items, list):
        raise ValueError("每轮 events 应为数组")
    result = []
    for event in items:
        if not isinstance(event, dict):
            raise ValueError("事件应为对象")
        if event.get("role", "assistant") not in {"assistant", "tool"}:
            raise ValueError("答卷事件只接收助手和工具输出")
        public = {key: event[key] for key in EVENT_KEYS if key in event}
        if "text" in public and not isinstance(public["text"], str):
            raise ValueError("答复文字应为字符串")
        if event.get("role") == "tool":
            public["kind"] = "tool"
        elif not public.get("kind") and public.get("text"):
            public["kind"] = "answer"
        if not isinstance(public.get("kind"), str) or not public["kind"].strip():
            raise ValueError("事件缺少 kind")
        if public["kind"] == "text_compare":
            public["ref"] = event.get("ref", event.get("id"))
            public["comparison"] = text_comparison(event)
        result.append(public)
    return result


def next_requests(cases, prior):
    for case in cases:
        history = []
        outputs = prior.get(case["id"], {}).get("outputs", [])
        for index, turn in enumerate(case["turns"]):
            if index == len(outputs):
                yield dict(id=case["id"], kind=case["kind"], context=case["context"],
                           turn=index + 1, text=turn, history=history)
                break
            previous = [event for event in events(outputs[index])
                        if event["kind"] != "tool" and (event.get("text", "").strip() or event.get("status"))]
            if not previous:
                raise ValueError("缺失的轮次不能用于后续生成 " + case["id"])
            history.append(dict(user=turn, events=previous))


def route_status(route, recorded):
    if recorded:
        return "recorded"
    if not route:
        return "missing"
    if not isinstance(route, dict):
        raise ValueError("route 需要对象")
    attempts = route.get("attempts")
    if not isinstance(attempts, list) or not attempts:
        return "missing"
    if len(attempts) != 1 or not isinstance(attempts[0], dict):
        return "mismatch"
    for part in (route, attempts[0]):
        if not all(part.get(key) for key in ("provider", "model", "reasoning_effort")):
            return "missing"
        if (part["provider"] != "agy-tui" or part["model"] not in MODELS
                or part.get("served_model", part["model"]) not in MODELS
                or part["reasoning_effort"] != "low" or part.get("fallback")):
            return "mismatch"
    if attempts[0].get("status") not in ("ok", "success"):
        return "mismatch"
    return "verified" if route.get("verified") is True else "missing"


def evidence(items):
    if not isinstance(items, list):
        raise ValueError("evidence 应为证据标签或匿名引用数组")
    result = []
    for item in items:
        if isinstance(item, str) and item.strip():
            result.append({"kind": item})
        elif isinstance(item, dict) and isinstance(item.get("kind"), str):
            result.append({key: item[key] for key in ("kind", "ref") if key in item})
        else:
            raise ValueError("证据应为标签或包含 kind 的对象")
    return result


def proof_gap(kind, output, timing):
    records = output["events"]
    refs = output["evidence"]
    if kind in {"audio", "media"}:
        required = {"audio", "voice"} if kind == "audio" else {"image", "media"}
        if not any(ref["kind"] in required and isinstance(ref.get("ref"), str)
                   and ref["ref"].strip() for ref in refs):
            return "missing_audio" if kind == "audio" else "missing_image"
    if kind == "events":
        comparisons = [e["comparison"] for e in records if e["kind"] == "text_compare"]
        if comparisons:
            return "missing_text" if any(c["strict_match"] is None for c in comparisons) else None
        if (timing.get("ingress_ns") is not None and timing.get("end_ns") is not None
                and timing.get("state") not in ("blocked", "evidence_gap", "receiver_evidence_missing")):
            return None
        if not any(event.get("stage") or event.get("at_ms") is not None
                   or event.get("kind") in ("receipt", "received", "tool", "submitted", "progress", "trace",
                                            "end", "state", "silence", "model", "failure", "cancelled")
                   for event in records):
            return "missing_events"
        if not refs and not any(event.get("status") or event.get("verified") is True for event in records):
            return "missing_evidence"
        return None
    if not any((event.get("text", "").strip() and event["kind"] != "tool")
               or (event["kind"] in ("silence", "audio", "voice", "image", "media") and event.get("status") and refs)
               for event in records):
        return "missing_output"
    return None


def delivery_facts(records):
    """只将显式标注的分段作为交付序列，普通文字不推断用途。"""
    progress = [i for i, event in enumerate(records) if event.get("kind") == "progress"]
    answers = [i for i, event in enumerate(records) if event.get("kind") == "answer"]
    return dict(progress_count=len(progress), answer_parts=len(answers),
                status_count=sum(event.get("kind") == "status" for event in records),
                progress_after_answer=bool(answers and progress and progress[-1] > answers[0]),
                first_progress_ms=records[progress[0]].get("at_ms") if progress else None,
                first_answer_ms=records[answers[0]].get("at_ms") if answers else None,
                last_answer_ms=records[answers[-1]].get("at_ms") if answers else None)


def inspect_turn(case, row, index, measurement, recorded):
    outputs = row.get("outputs", [])
    item = outputs[index] if index < len(outputs) else None
    detail = item if isinstance(item, dict) else {}
    refs = evidence(row.get("evidence", [])) + evidence(detail.get("evidence", []))
    public = dict(events=events(item), evidence=refs)
    route = detail.get("route", row.get("route"))
    status = route_status(route, recorded or row.get("recorded") or detail.get("recorded"))
    checks = dict(gap=proof_gap(case["kind"], public, measurement or {}), route=status)
    if detail and any(record.get("kind") in ("progress", "answer", "status")
                      for record in detail.get("events", [detail])):
        checks["delivery"] = delivery_facts(public["events"])
    # 原始时间、词元与分段成本能暴露版本，存进私有计时结果即可。
    if case["kind"] == "events":
        if measurement:
            public["measurement"] = {k: measurement[k] for k in (
                "source", "state", "first_progress_ms", "first_backend_answer_ms", "first_answer_ms",
                "final_answer_ms", "confirmed_answers", "unknown_receipts", "gaps",
            ) if k in measurement}
    else:
        for event in public["events"]:
            event.pop("at_ms", None)
            event.pop("duration_ms", None)
    return public, checks


def measure_side(data):
    item = {key: data.get(key) for key in TIMING_KEYS}
    if data.get("text_check"):
        item["text_check"] = {key: data["text_check"].get(key) for key in (
            "text_matches_fixture", "historical_text_parts", "actual_text_parts", "historical_answer_roles_known",
        )}
    accounting = data.get("accounting", {})
    if accounting:
        item["usage"] = {
            group: {key: value for key, value in metrics.items() if type(value) in (int, float) or value is None}
            for group, metrics in accounting.items()
            if group in ("foreground", "background_memory", "preparation", "failures", "retries", "fallbacks")
        }
    return item


def measurements(cases, report_path=None, mapping_path=None, baseline_events=None, candidate_events=None):
    if baseline_events or candidate_events:
        if not baseline_events or not candidate_events or report_path:
            raise ValueError("请选择成对的事件流或单个 report.json")
        report = build_report(read_events(baseline_events), read_events(candidate_events))
    elif report_path:
        report = read(report_path)
    elif mapping_path:
        raise ValueError("映射需要配套的事件流或报告")
    else:
        return {}
    if not isinstance(report, dict) or not isinstance(report.get("pairs"), list):
        raise ValueError("验收报告缺少 pairs")
    mapping = read(mapping_path) if mapping_path else {}
    if not isinstance(mapping, dict):
        raise ValueError("验收映射需要 case_id 到题号的对象")
    selected = {c["id"]: len(c["turns"]) for c in cases}
    output, linked = {}, set()
    for pair in report["pairs"]:
        source = pair["case_id"]
        if mapping_path and source not in mapping:
            continue
        target = mapping.get(source, source)
        name = target.get("id") if isinstance(target, dict) else target
        if not mapping_path and name not in selected:
            continue
        turn = target.get("turn") if isinstance(target, dict) else 1
        if name not in selected or type(turn) is not int or not 1 <= turn <= selected[name]:
            raise ValueError("验收映射的题号或轮次无效")
        if selected[name] > 1 and not isinstance(target, dict):
            raise ValueError("多轮题的验收映射须指定 turn " + name)
        if (name, turn) in output:
            raise ValueError("同一轮重复关联验收记录 " + name)
        linked.add(source)
        item = {side: measure_side(pair[side]) for side in SIDES}
        item["comparable"] = pair["comparable"]
        item["first_answer_delta_ms"] = pair.get("first_answer_delta_ms") if pair["comparable"] else None
        output[name, turn] = item
    if mapping_path and set(mapping) - linked:
        raise ValueError("映射中存在未找到的验收记录")
    if not output:
        raise ValueError("验收记录未匹配本次题目，请提供明确的编号映射")
    return output
