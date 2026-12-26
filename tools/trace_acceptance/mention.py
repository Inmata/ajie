"""Three real mention_chat follow-ups using the repository's loopback-only synthetic series."""
from contextlib import ExitStack
from hashlib import sha256
import json
import sys
from pathlib import Path
from time import monotonic_ns as clock, process_time_ns
from unittest.mock import patch

from tools.acceptance import series
from tools.acceptance.replay import CASE, Receiver
from wxbot_framework.plugin_engine.manager import PluginRecord
from .modes import trace_session
from .probe import ObservedLock, boundaries, competition, for_case, observe_queue, resources, size


def cases():
    return [dict(c, cohort="mention_"+c["case_id"]) for c in series.cases()]


def _decode(row, events, result):
    # The event set is the existing independent replay stream, not a trace under test.
    row.update(offered_ns=None, target_ns=None, return_ns=None, failure=None if result["ok"] else "series")
    submits = {}
    for event in events:
        at = event["at_ns"]
        kind = event["kind"]
        if kind == "ingress":
            row.update(offered_ns=at, target_ns=at)
        elif kind == "stage" and event["stage"] == "入口解析后的落库与分发":
            row["return_ns"] = at
        elif kind == "stage" and event["stage"] == "插件入口.mention_chat":
            row["callback_ns"] = event["start_ns"]
            row["done_ns"] = at
        elif kind == "model":
            row["calls"].append({k: event.get(k) for k in (
                "purpose", "provider", "model", "served_model", "attempt", "attempt_kind",
                "status", "helper_session_reused", "request_sha256")})
        elif kind == "submitted":
            submits[event["delivery_id"]] = at
        elif kind == "received":
            body = event["body"].encode()
            row["deliveries"].append(dict(kind=event["medium"], purpose=event["purpose"],
                submitted_ns=submits[event["delivery_id"]], received_ns=at,
                digest=sha256(body).hexdigest(), size=len(body)))
    boundaries(row)


def measure_mentions(folder, mode, build):
    if mode not in ("off", "active"):
        raise ValueError("series changes the SQLite adapter; no concurrent disk-reader claim")
    rows = {c["case_id"]: for_case(c) for c in cases()}
    records, recipients = [], []
    init, send = PluginRecord.__init__, Receiver.send_at_text

    def record_init(record, *args, **kwargs):
        init(record, *args, **kwargs)
        if record.spec.name == "mention_chat":
            # This is a text experiment. Preserve the actual voice policy; fix only its random draw.
            # Otherwise some runs choose automatic voice and hit the intentionally absent local codec.
            module = sys.modules[type(record.instance.voice_reply).__module__]
            stack.enter_context(patch.object(module, "random", lambda: 0.999999))
            records.append(record)
            observe_queue(record, lambda: rows)
            service = record.context._service
            service._send_lock = ObservedLock(service._send_lock, lambda: rows.get(CASE.get()))

    def send_at(receiver, room, body, members):
        recipients.append([CASE.get(), room, list(members), sha256(body.encode()).hexdigest()])
        return send(receiver, room, body, members)

    path = folder / "series"
    diag_dir = folder / "diagnostics"
    competitors = competition()
    t0, cpu0, start_os = clock(), process_time_ns(), resources()
    with ExitStack() as stack:
        audit = stack.enter_context(trace_session(diag_dir, mode, build))
        # The old series randomly named the plant. Pin the exact answer, keep response ids distinct.
        seen = iter(range(1, 10_001))
        stack.enter_context(patch.object(series, "token_hex", lambda n: f"{next(seen):0{2*n}x}"))
        stack.enter_context(patch.object(PluginRecord, "__init__", record_init))
        stack.enter_context(patch.object(Receiver, "send_at_text", send_at))
        checks = series.run(Path(__file__).resolve().parents[2], path)
        app_stopped = clock()
    closed = clock()
    cpu, end_os = process_time_ns()-cpu0, resources()
    events = [json.loads(line) for line in (path / "replay/events.jsonl").read_bytes().splitlines()]
    for check in checks:
        key = check["case_id"]
        _decode(rows[key], [e for e in events if e["case_id"] == key], check)
    receipts = [[e["case_id"], e["purpose"], e["status"], sha256(e["body"].encode()).hexdigest()]
                for e in events if e["kind"] == "send_result"]
    return dict(mode=mode, rows=list(rows.values()), receipts=receipts, attempts=recipients,
                manifest=[[case["case_id"], case["cohort"]] for case in cases()],
                background=[competitors, competition()], diagnostic=audit, errors=sum(record.errors for record in records),
                dropped=sum(record.dropped for record in records), timeout=False,
                duration_ns=closed-t0, cpu_ns=cpu, start_os=start_os, final_os=end_os, samples=[],
                drain_ns=None, teardown_ns=closed-app_stopped, business_bytes=None,
                diag_bytes_after_close=size(diag_dir), scope="cold_series_including_boot_and_shutdown")
