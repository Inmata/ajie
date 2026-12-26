"""Instrument only the synthetic caller, queue, lock and isolated receiving backend.

The witness never reads the diagnostics under test to count business outcomes.
"""
from contextlib import contextmanager, ExitStack
from hashlib import sha256
import json
from pathlib import Path
from threading import Event, Thread
from time import monotonic_ns as clock, process_time_ns, sleep
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from .modes import MODES, trace_session
from tools.acceptance.replay import BOT, CASE, bound, native_message
from wxbot_framework.app.ingress import MessageIngress
from wxbot_framework.conversation.members import MemberStore
from wxbot_framework.integrations.reply_measure import DELIVERY_PURPOSE
from wxbot_framework.messaging.delivery import ServiceFacade
from wxbot_framework.messaging.message import VoiceSubmission
from wxbot_framework.plugin_engine.context import PluginContext
from wxbot_framework.plugin_engine.manager import PluginManager, PluginRecord
from wxbot_framework.recent_images import RECENT_IMAGES


def workload(rounds):
    """Four independent synthetic identities; repeated bodies intentionally do not identify a task."""
    return [
        dict(case_id=i, cohort=kind, source_id=str(100_000 + i),
             room=f"{12345+i%2}@chatroom", sender=f"wxid_fixture{i%4}",
             mode="mention", body=body)
        for i, (kind, body) in enumerate([
            ("text", "概括一下，两句就好"), ("image", "画一个橙子"),
            ("voice", "语音读一下"), ("no_answer", "看一下进度"),
        ] * rounds, 1)
    ]


class ObservedLock:
    """Measure the existing send lock, not a substitute and not the trace writer's own lock."""

    def __init__(self, actual, current=CASE.get):
        self.actual = actual
        self.current = current

    def __enter__(self):
        start = clock()
        self.actual.acquire()
        self.active = (start, clock())

    def __exit__(self, *_):
        times = (*self.active, clock())
        self.actual.release()
        row = self.current()
        if row is not None:
            row["locks"].append(times)


def observe_queue(record, lookup):
    # Queue._put runs after admission and before wake-up; qsize() here would deadlock.
    put = record.queue._put

    def witnessed_put(message):
        put(message)
        if message is None:  # 插件退出信号不属于业务消息
            return
        row = lookup().get(message.data.get("acceptance_id"))
        if row is not None:
            row["accepted_ns"] = clock()
            row["depth"] = record.queue._qsize()

    record.queue._put = witnessed_put


class Synthetic:
    session_id = "trace-acceptance"

    def __init__(self, folder, media_bytes):
        self.rows = {}
        self.paths = {}
        for kind, filename in (("image", "fixture.png"), ("voice", "fixture.silk")):
            path = folder / filename
            path.write_bytes(kind[0].encode() * media_bytes)
            self.paths[kind] = path

    @contextmanager
    def guard(self, message):
        start = clock()
        allowed = self.session_id == message.session_id
        CASE.get()["guards"].append((start, clock(), allowed))
        if not allowed:
            raise RuntimeError("wrong session")
        yield

    def deliver(self, room, kind, payload, mentions=()):
        row = CASE.get()
        submitted = clock()
        raw = payload.encode() if kind == "text" else Path(payload).read_bytes()
        event = dict(kind=kind, room=room, mentions=list(mentions),
                     purpose=DELIVERY_PURPOSE.get(), digest=sha256(raw).hexdigest(),
                     size=len(raw), submitted_ns=submitted, received_ns=clock())
        row["deliveries"].append(event)
        return True

    def send_at_text(self, room, body, members):
        return self.deliver(room, "text", body, members)

    def send_text(self, room, body):
        return self.deliver(room, "text", body)

    def send_image(self, room, path):
        return self.deliver(room, "image", path)

    def send_voice(self, room, path):
        self.deliver(room, "voice", path)
        return VoiceSubmission(str(UUID(int=CASE.get()["case_id"])))

    def on_message(self, message, ctx):
        row = self.rows[message.data["acceptance_id"]]
        row["callback_ns"] = clock()
        with bound(CASE, row):
            try:
                self.respond(row, message, ctx)
            finally:
                row["done_ns"] = clock()

    def respond(self, row, message, ctx):
        # Fixed fixture: no production decision plugin, model, file conversion, search or gateway.
        kind = row["cohort"]
        row["calls"].append((kind, message.chat_id, message.sender_id))
        options = dict(delivery_guard=lambda: self.guard(message))
        if kind in ("text", "no_answer"):
            with bound(DELIVERY_PURPOSE, "progress"):
                ctx.reply(message, "隔离进度", **options)
            if kind == "text":
                ctx.reply_at(message, "隔离答案一", display_name="测试者", **options)
                ctx.reply(message, "隔离答案二", **options)
        elif kind == "image":
            ctx.reply_image(message, self.paths[kind], **options)
        else:
            ctx.reply_voice(message, self.paths[kind], transcript="隔离语音", **options)


def for_case(case):
    return dict(case_id=case["case_id"], cohort=case["cohort"], accepted_ns=None, callback_ns=None,
                done_ns=None, locks=[], guards=[], calls=[], deliveries=[], progress_ns=None,
                first_ns=None, last_ns=None, media_submit_ns=None, depth=None, failure=None)


def boundaries(row):
    for event in row["deliveries"]:
        if event["purpose"] == "progress":
            row["progress_ns"] = row["progress_ns"] or event["received_ns"]
        elif event["purpose"] == "answer":
            row["first_ns"] = row["first_ns"] or event["received_ns"]
            row["last_ns"] = event["received_ns"]
            if event["kind"] in ("image", "voice"):
                row["media_submit_ns"] = event["submitted_ns"]
    # Additive independent segments: ingress + queue + send + residual = first.
    # Lock hold crossing the submission boundary is clipped, not counted a second time.
    if row["first_ns"] is not None and row["callback_ns"] is not None:
        covered = sum(max(0, min(row["first_ns"], end) - start) for start, _, end in row["locks"])
        row["send_to_first_ns"] = covered
        row["unattributed_to_first_ns"] = row["first_ns"] - row["callback_ns"] - covered


def _ingest(ingress, plugin, record, cases, gap_ms):
    plugin.rows = {case["case_id"]: for_case(case) for case in cases}
    base = clock()
    for index, case in enumerate(cases):
        message = native_message(case, case["case_id"], plugin.session_id)
        row = plugin.rows[case["case_id"]]
        row["target_ns"] = base + index * gap_ms * 1_000_000
        remaining = row["target_ns"] - clock()
        if remaining > 0:
            sleep(remaining / 1e9)
        row["offered_ns"] = clock()
        try:
            ingress.submit(message)
        except Exception as exc:
            row["failure"] = type(exc).__name__
        row["return_ns"] = clock()
    deadline = clock() + 10_000_000_000
    while record.queue.unfinished_tasks and clock() < deadline:
        sleep(0.001)
    end = clock()
    rows = list(plugin.rows.values())
    for row in rows:
        boundaries(row)
    return rows, end, bool(record.queue.unfinished_tasks)


def competition():
    """Two external snapshots. Report only anonymous counts, not process names or command lines."""
    try:
        import psutil
    except ImportError:
        return {}
    this = psutil.Process()
    exclude = {this.pid, this.ppid()}
    try:
        others = sum(1 for item in psutil.process_iter(["name"]) if item.pid not in exclude
                     and (item.info["name"] or "").lower().startswith(("python", "pypy")))
        times = psutil.cpu_times()
        return dict(other_python=others, at_ns=clock(), system_busy_s=times.user+times.system,
                    system_idle_s=times.idle)
    except (psutil.Error, OSError):
        return {}


def resources():
    # Optional independent OS process metrics. No psutil dependency in the bot or mandatory tests.
    try:
        import psutil
    except ImportError:
        return {}
    process = psutil.Process()
    io = process.io_counters()
    return dict(rss=process.memory_info().rss, read_bytes=io.read_bytes, write_bytes=io.write_bytes)


def sample(stop, result, origin):
    while not stop.wait(0.05):
        result.append(dict(offset_ns=clock()-origin, cpu_ns=process_time_ns(), **resources()))


def size(folder):
    return sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())


def measure(folder, cases, mode, build, *, gap_ms=5, media_bytes=4096):
    if not cases or mode not in ("off", *MODES):
        raise ValueError("expected synthetic input and explicit mode")
    diag_dir = folder / "diagnostics"
    plugin = Synthetic(folder, media_bytes)
    rooms = sorted({case["room"] for case in cases})
    cfg = folder / "members.json"
    cfg.write_text(json.dumps(dict(history_enabled=True, database_file="business.db", daily_clear=False,
                                   groups={room: [] for room in rooms})), encoding="utf-8")
    with ExitStack() as stack:
        diagnostic = stack.enter_context(trace_session(diag_dir, mode, build))
        members = MemberStore(cfg, BOT)
        stack.callback(members.close)
        service = ServiceFacade(text_delay={"enabled": False})
        service.bind(plugin)
        capabilities = {"group.image.send", "voice.send"}
        # Do not replace an outer test's image observer.
        stack.enter_context(patch.object(RECENT_IMAGES, "bind_observer", lambda members: None))
        ctx = PluginContext("fixture", {}, service, capabilities, member_store=members)
        manager = PluginManager(folder, SimpleNamespace(load=dict), service, capabilities, member_store=members)
        spec = SimpleNamespace(name=ctx.name, api="v1")
        record = PluginRecord(spec, plugin, ctx, "__trace_acceptance_fixture__", 128)
        manager.records[ctx.name] = record
        record.thread.start()
        stack.callback(record.join)
        stack.callback(record.deactivate, force=True)

        observe_queue(record, lambda: plugin.rows)
        service._send_lock = ObservedLock(service._send_lock)
        ingress = MessageIngress(SimpleNamespace(config={"chat_allowlist": rooms}, members=members,
                                                 plugins=manager))
        # Warm all four paths. Distinct native and sequence ids, excluded from denominators.
        warm = [dict(c, case_id=c["case_id"]+900_000, source_id=str(999_000+c["case_id"]))
                for c in workload(1)]
        _, _, timed_out = _ingest(ingress, plugin, record, warm, 0)
        if timed_out or record.errors or record.dropped:
            raise RuntimeError("incomplete fixture warmup")
        db = members.connection()
        last_attempt, last_receipt = (db.execute("SELECT COALESCE(MAX(id),0) FROM " + t).fetchone()[0]
                                      for t in ("outbound_attempts", "reply_receipts"))
        competitors = competition()
        start_os = resources()
        stop, readings = Event(), []
        sampler = Thread(target=sample, args=(stop, readings, clock()), daemon=True)
        sampler.start()
        stack.callback(stop.set)
        if mode == "reader":
            diagnostic["_measurement"].set()
        t0, cpu0 = clock(), process_time_ns()
        rows, end, timed_out = _ingest(ingress, plugin, record, cases, gap_ms)
        if mode == "reader":
            diagnostic["_measurement"].clear()
        cpu = process_time_ns()-cpu0
        stop.set()
        sampler.join(timeout=1)
        final_os = resources()

        receipts = [list(row) for row in db.execute(
            "SELECT room,source_id,generation,revision,kind,status,output FROM reply_receipts "
            "WHERE id>? ORDER BY id", (last_receipt,))]
        attempts = [list(row) for row in db.execute(
            "SELECT room,source_id,generation,kind,state,CASE WHEN kind='image' THEN '' ELSE body END "
            "FROM outbound_attempts WHERE id>? ORDER BY id", (last_attempt,))]
        observation = dict(mode=mode, warmup=len(warm), diagnostic=diagnostic, rows=rows, receipts=receipts, attempts=attempts,
                           manifest=[[c["case_id"], c["cohort"]] for c in cases],
                           errors=record.errors, dropped=record.dropped, timeout=timed_out,
                           duration_ns=end-t0, drain_ns=end-rows[-1]["return_ns"], cpu_ns=cpu,
                           start_os=start_os, final_os=final_os, samples=readings,
                           background=[competitors, competition()],
                           business_bytes=sum(p.stat().st_size for p in folder.glob("business.db*")))
        tail = clock()
    observation["teardown_ns"] = clock()-tail
    observation["closed_os"] = resources()
    observation["diag_bytes_after_close"] = size(diag_dir)
    return observation
