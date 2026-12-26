"""Test-only synthetic windows. Never throttle the host disk or touch a live Helper."""
from collections import Counter
from contextlib import closing, contextmanager, ExitStack
import json
import sqlite3
from threading import Event, Thread
from time import monotonic_ns
from unittest.mock import patch

MODES = ("active", "reader", "stalled", "low_space", "forbidden", "rotation")


def _postmortem(path, run, audit):
    # Isolated DB after teardown only. Live reader load must go through the real query boundary.
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=0)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.row_factory = sqlite3.Row
        status = dict(db.execute("SELECT allocated,committed,closed,coverage_unknown,pruned,gaps "
                                 "FROM runs WHERE run=?", (run,)).fetchone())
        gaps = json.loads(status.pop("gaps"))
        reasons = Counter()
        for gap in gaps:
            reasons[gap["reason"]] += gap["count"]
        kinds = dict(db.execute("SELECT kind,count(*) FROM events WHERE run=? GROUP BY kind", (run,)))
        audit.update(status, reasons=dict(reasons), dropped=sum(reasons.values()), kinds=kinds,
                     retained=sum(kinds.values()))


@contextmanager
def trace_session(directory, mode, build):
    if mode == "off":
        yield {}
        return
    if mode not in MODES:
        raise ValueError("unknown diagnostic test mode")
    from wxbot_framework import diagnostics as diag
    from wxbot_framework.diagnostics import reader, recorder, store

    if diag.active():
        raise RuntimeError("refuse to take over an existing trace installation")
    held, resume, escape, stop = (Event() for _ in range(4))
    queries = Counter()
    interval = Event()
    audit = dict(writer_held=False, writer_escape=False, dropped=None, closed=False, kinds={})

    def read_loop():
        while not stop.wait(0.025):
            if interval.is_set():
                page = reader.query(directory, limit=32)
                if interval.is_set():
                    queries[page["status"]] += 1

    with ExitStack() as stack:
        options = dict(build=build, reserve_bytes=0)
        if mode == "rotation":
            options["max_bytes"] = 1_048_576
        elif mode in ("stalled", "low_space"):
            options["capacity"] = 16
        if mode == "low_space":
            options["reserve_bytes"] = 2**60  # only this recorder believes free space is low
        elif mode == "forbidden":
            stack.enter_context(patch.object(recorder, "_prepare", side_effect=PermissionError))
        trace = diag.install(directory, **options)
        stack.callback(diag.uninstall)
        if mode not in ("forbidden", "low_space") and not trace.sync():
            raise RuntimeError("the isolated writer never initialized")
        if mode == "stalled":
            commit = store.Store.commit

            def pause(writer, *args):
                held.set()
                if not resume.wait(8):
                    escape.set()
                return commit(writer, *args)

            stack.enter_context(patch.object(store.Store, "commit", pause))
            stack.callback(resume.set)
            diag.emit("app.lifecycle", stage="runtime", status="framework_ready")
            if not held.wait(1):
                raise RuntimeError("diagnostic-only stall not exercised")
        if mode == "reader":
            audit["_measurement"] = interval
            worker = Thread(target=read_loop, daemon=True)
            worker.start()
            stack.callback(worker.join, 1)
            stack.callback(stop.set)
        try:
            yield audit
        finally:
            stop.set()
            resume.set()
            if mode == "reader":
                worker.join(1)
                audit.pop("_measurement")
            drain = monotonic_ns()
            if mode not in ("forbidden", "low_space"):
                audit["settled"] = trace.sync(timeout=3)
            audit.update(drain_ns=monotonic_ns()-drain, problem=trace.problem,
                         queries=dict(queries), writer_held=held.is_set(), writer_escape=escape.is_set())
    if (directory / recorder.DB).is_file():
        _postmortem(directory / recorder.DB, trace.run, audit)


def coverage_failure(run):
    mode = run["mode"]
    if mode == "off":
        return None
    info = run.get("diagnostic", {})
    if mode == "forbidden":
        return None if info.get("problem") == "setup" else "fault_not_reproduced"
    if mode == "low_space":
        return None if info.get("problem") == "low_space" else "fault_not_reproduced"
    if not info.get("closed") or not info.get("settled") or info.get("problem"):
        return "writer_not_settled"
    if mode == "stalled":
        if not info["writer_held"] or info["writer_escape"] or not info["dropped"]:
            return "stall_not_proven"
        return None
    if mode == "reader" and not sum(n for status, n in info["queries"].items()
                                    if status in ("ok", "pending_write", "partial")):
        return "no_concurrent_read"
    if mode == "rotation":
        return None if info.get("pruned") else "rotation_not_observed"
    if info.get("dropped") or info.get("coverage_unknown"):
        return "trace_gap"
    if info["kinds"].get("ingress.received", 0) < len(run["manifest"]) + run.get("warmup", 0):
        return "trace_admission_missing"
    return None
