"""任务详情沿用实际事件和回执，缺失读数保持未知，导出不带可识别内容。"""
from contextlib import nullcontext
from plugins.vision import Vision
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

import test_ajie_management as fixture
from test_image_generation import PNG
from support import wait_for
from wxbot_framework.messaging.text_receipts import PendingText
from wxbot_framework import diagnostics as diag
from wxbot_framework.conversation import mention_tools
from wxbot_framework.diagnostics import reader
from wxbot_framework.diagnostics.dashboard import DASHBOARD_BUDGET, summarize, task_detail
from wxbot_framework.diagnostics.slots import read_slot
from wxbot_framework.diagnostics.reader import query, read_key
from wxbot_framework.diagnostics.store import Store
from wxbot_framework.diagnostics.task_evidence import evidence, model_names
from wxbot_framework.integrations.llm import LLMTimeoutError
from wxbot_framework.integrations.magpie_tools import MagpieTools
from wxbot_framework.integrations.reply_measure import model_call, usage_metadata
from wxbot_framework.recent_images import READY


UTC = timezone.utc
NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)


def event(ms, kind, *, subject=None, parent=None, **fields):
    ns = ms * 1_000_000
    return dict(kind=kind, subject=subject, parent=parent, monotonic_ns=ns,
                occurred_ns=int(NOW.timestamp()) * 1_000_000_000 + ns, fields=fields)


def summary(rows):
    events = [(r["occurred_ns"], r["monotonic_ns"], "T", r["kind"], "R", r["fields"]) for r in rows]
    metrics, (task,) = summarize(events, {"group_names": {}}, NOW)
    return metrics, task


class TaskMeasurements(TestCase):
    def test_first_answer_partitions_include_overlap_and_gaps_not_progress_or_tail(self):
        rows = [
            event(0, "ingress.received", mentioned=True),
            event(40, "slow.job", subject="job", state="queued"),
            event(80, "slow.job", subject="job", state="started"),
            event(90, "plan.call", subject="plan", tool="search_public"),
            event(100, "public.invoke", parent="web"),
            event(151, "delivery.attempt", role="progress", status="backend_submit_only", boundary_ns=150_000_000),
            event(200, "model.attempt", subject="draft", status="started"),
            event(400, "public.close", subject="web", state="result"),
            event(410, "plan.result", parent="plan", state="returned"),
            event(600, "model.attempt", subject="draft", status="returned", duration_ns=400_000_000),
            event(820, "delivery.request", role="answer", start_ns=700_000_000, duration_ns=120_000_000),
            event(821, "delivery.attempt", role="answer", status="backend_submit_only", boundary_ns=800_000_000),
            event(930, "delivery.attempt", role="answer", status="server_ack_only", boundary_ns=920_000_000),
        ]
        metrics, task = summary(rows)
        details = evidence(rows, {}, UTC)
        segments = {s["name"]: s["duration_ms"] for s in details["timing"]}
        self.assertEqual(segments, {"未定位": 160, "队列等待": 40, "联网搜索": 100,
                                    "并行处理": 200, "模型调用": 200, "提交消息": 100})
        self.assertEqual(sum(segments.values()), task["first_answer_ms"])
        self.assertEqual(details["first_at"], "2026-12-26T12:00:00.800+00:00")
        self.assertIn("后台已提交", task["summary"])
        self.assertEqual(len(details["tools"]), 1)
        self.assertIsNone(metrics["tokens"])
        self.assertEqual(metrics["usage_missing"], 1)

    def test_old_confirmation_without_boundary_keeps_unknown_and_actual_failure_stage(self):
        rows = [event(10, "ingress.received", mentioned=True),
                event(50, "delivery.attempt", role="answer", status="server_ack_only"),
                event(70, "writer.failed", reason="timeout"),
                event(80, "reply.closed", reason="model_error")]
        _, task = summary(rows)
        self.assertEqual(task["status"], "partial")
        self.assertIn("撰写与复核", task["issue"])
        self.assertIn("超时", task["issue"])
        self.assertIsNone(task["first_answer_ms"])
        self.assertFalse(evidence(rows, {}, UTC)["timing"])

    def test_failed_and_pending_tool_steps_and_local_cache_are_not_success(self):
        rows = [
            event(1, "plan.call", subject="history", tool="search_messages"),
            event(2, "history.read", parent="history", returned=0),
            event(3, "plan.result", parent="history", state="returned"),
            event(4, "plan.cached", tool="search_messages", cached=True),
            event(10, "public.invoke", parent="first"),
            event(25, "public.close", subject="first", state="empty"),
            event(30, "public.close", subject="next", state="cached", cached=True),
            event(50, "image.submit", link_ref="img"),
            event(60, "image.result", link_ref="img", status="pending"),
            event(100, "image.read", link_ref="retry"),
            event(160, "image.attempt_error", link_ref="retry", fallback=True),
            event(200, "image.read", link_ref="result"),
            event(250, "image.result", link_ref="result", status="obtained"),
            event(300, "voice.synthesis", subject="voice"),
        ]
        calls = evidence(rows, {}, UTC)["tools"]
        self.assertEqual([t["result"] for t in calls], ["返回 0 条消息", "已复用缓存", "未返回内容", "已复用缓存",
                         "等待生成", "调用失败", "已取得图片", "未见返回记录"])
        self.assertEqual(sum(not t["cached"] for t in calls), 6)
        self.assertIsNone(calls[-1]["duration_ms"])


class TraceProducers(TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.rec = diag.install(self.temp)
        self.addCleanup(diag.uninstall)
        self.root = diag.new_ref()
        self.enterContext(diag.bound(self.root, scope=diag.scope_ref(fixture.BOT, fixture.ROOM)))

    def details(self):
        self.assertTrue(self.rec.sync())
        page = query(self.temp, view="trace", root=self.root, budget=DASHBOARD_BUDGET)
        self.assertEqual(page["status"], "ok")
        self.assertFalse(page["gaps"])
        for private in (fixture.SECRET, fixture.PRIVATE, fixture.BOT, fixture.ROOM):
            self.assertNotIn(private, json.dumps(page["rows"], ensure_ascii=False))
        return evidence(page["rows"], model_names(read_key(self.temp), {"llm": {"model": "fixture-main"}}), UTC)

    def test_multiple_provider_readings_zero_missing_and_unknown_response_model(self):
        payloads = [
            {"usage": {"prompt_tokens": 53, "completion_tokens": 12, "prompt_tokens_details": {"cached_tokens": 0}}},
            {"usageMetadata": {"promptTokenCount": 64, "candidatesTokenCount": 9, "cachedContentTokenCount": 45}},
            {"usage": {"input_tokens": 20, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 8}},
            {"usage": {"prompt_tokens": 15, "prompt_cache_hit_tokens": 4, "completion_tokens": -1}},
            {"usage": {"input_tokens": True, "output_tokens": 6, "input_tokens_details": {"cache_write_tokens": 2}}},
        ]
        for payload in payloads:
            with model_call("simulator", "fixture-main") as result:
                result.update(usage_metadata(dict(payload, model=fixture.PRIVATE, id=fixture.SECRET)))
        with self.assertRaises(LLMTimeoutError), model_call("simulator", "fixture-main"):
            raise LLMTimeoutError(fixture.SECRET)
        details = self.details()
        calls = details["models"]
        self.assertEqual(len(calls), 6)
        self.assertTrue(all(c["requested"] == "fixture-main" and c["actual"] is None for c in calls))
        self.assertEqual([c["cache_read_tokens"] for c in calls], [0, 45, 3, 4, None, None])
        self.assertEqual([c["cache_write_tokens"] for c in calls], [None, None, 8, None, 2, None])
        self.assertEqual(calls[-1]["status"], "请求超时")
        self.assertEqual(details["usage"]["output_tokens"], {"reports": 3, "tokens": 27})
        self.assertEqual(details["usage"]["input_tokens"], {"reports": 4, "tokens": 152})

    def test_vision_timeout_retry_and_cached_result_use_real_tool_path(self):
        path = self.temp / "sample.png"
        path.write_bytes(PNG)
        client = MagpieTools()
        vision = Vision(client)
        tools = mention_tools.MentionTools(router=None, service=lambda _: nullcontext(vision), images=None,
                                           image_supported=True, logger=logging.getLogger("test"))
        image = SimpleNamespace(room=fixture.ROOM, md5="d" * 32, path=str(path), status=READY)
        with patch.object(client._vision, "call", side_effect=[TimeoutError(fixture.SECRET), "模拟画面"]) as endpoint:
            for _ in range(2):
                self.assertTrue(tools._vision(image, fixture.PRIVATE, time.monotonic() + 10).ok)
        self.assertEqual(endpoint.call_count, 2)
        calls = self.details()["tools"]
        self.assertEqual([t["result"] for t in calls], ["请求超时", "已取得结果", "已复用缓存"])


class TaskPrivacy(TestCase):
    def test_dropped_events_mark_overview_incomplete_without_hiding_kept_messages(self):
        host = fixture.ManagementTest()
        self.addCleanup(host.doCleanups)
        host.setUp()
        host.configure(history=True)
        host.start_traced()
        scope = diag.scope_ref(fixture.BOT, fixture.ROOM)
        started, release = threading.Event(), threading.Event()
        commit = Store.commit

        def pause(store, *args):
            started.set()
            release.wait(3)
            commit(store, *args)

        recorder = diag._session
        self.assertTrue(recorder.sync())
        self.assertFalse(host.m.state()["metrics"]["incomplete"])
        with patch.object(recorder, "capacity", 1), patch.object(Store, "commit", pause):
            try:
                self.assertTrue(diag.emit("ingress.received", scope=scope))
                self.assertTrue(started.wait(2))
                self.assertTrue(diag.emit("ingress.received", scope=scope))
                self.assertIsNone(diag.emit("ingress.received", scope=scope))
            finally:
                release.set()
        self.assertTrue(recorder.sync())
        metrics = host.m.state()["metrics"]
        self.assertTrue(metrics["incomplete"])
        self.assertEqual(metrics["messages"], 2)
        self.assertEqual(metrics["notice"], "")

    def test_task_click_handles_slow_grant_check_and_reports_read_slot_contention(self):
        host = fixture.ManagementTest()
        self.addCleanup(host.doCleanups)
        host.setUp()
        host.configure(history=True)
        host.start_traced()
        host.receiver.receive(fixture.PRIVATE, sequence=72)
        self.assertTrue(host.receiver.sent.wait(5))
        wait_for(lambda: host.m.state()["metrics"]["paired"] == 1, 5)
        task = host.m.state()["tasks"][0]
        data = host.m.store.load()
        authorization = reader.authorization

        def slow_check(*args):
            time.sleep(.09)
            return authorization(*args)

        with patch.object(reader, "authorization", slow_check):
            detail = host.api({"action": "task", "id": task["id"]})
            self.assertTrue(detail["events"])
        with read_slot(host.m.directory / ".runtime" / "local-trace") as acquired:
            self.assertTrue(acquired)
            with self.assertRaisesRegex(ValueError, "暂时无法读取"):
                host.api({"action": "task", "id": task["id"]})
            with self.assertRaisesRegex(ValueError, "暂时无法读取"):
                task_detail(host.m.store, data, task)
        with self.assertRaisesRegex(ValueError, "已停用"):
            task_detail(host.m.store, data, dict(task, room="other@chatroom"))

    def test_late_submission_corrects_pending_attempt_and_keeps_server_receipt_separate(self):
        host = fixture.ManagementTest()
        self.addCleanup(host.doCleanups)
        host.setUp()
        host.configure(history=True)
        ack = host.temp / "ack.json"
        sent = []

        def send_pending(room, text):
            host.receiver.messages.append((room, text))
            sent.append(PendingText(room, text, (), time.monotonic(), server_ack_path=str(ack), local_id=45))
            host.receiver.sent.set()
            return sent[-1]

        host.receiver.send_text = send_pending
        host.start_traced()
        host.receiver.receive(fixture.PRIVATE, sequence=74)
        self.assertTrue(host.receiver.sent.wait(5))
        wait_for(lambda: host.m.state()["metrics"]["unknown"] == 1, 5)
        before = host.m.state()
        self.assertEqual((before["metrics"]["paired"], before["metrics"]["unpaired"]), (0, 1))
        pending, = sent
        pending.confirm()
        pending.confirm()
        wait_for(lambda: host.m.state()["metrics"]["paired"] == 1, 5)
        ack.write_text(json.dumps({"local_id": 45, "server_id": "510013770003"}), encoding="utf-8")
        pending.check_report()
        pending.check_report()
        self.assertTrue(diag._session.sync())
        task = before["tasks"][0]
        detail = host.api({"action": "task", "id": task["id"]})
        kinds = [event["kind"] for event in detail["events"]]
        self.assertEqual(kinds.count("delivery.confirmation"), 1)
        self.assertEqual(kinds.count("delivery.server_ack"), 1)
        self.assertEqual(len(host.receiver.messages), 1)
        metrics = host.m.state()["metrics"]
        self.assertEqual([metrics[k] for k in ("unknown", "unpaired", "paired", "replies")], [0, 0, 1, 1])
        self.assertNotIn("510013770003", json.dumps(detail))
        self.assertEqual(sum(s["duration_ms"] for s in detail["timing"]), detail["task"]["first_answer_ms"])

    def test_actual_management_task_and_default_export_keep_secrets_out(self):
        host = fixture.ManagementTest()
        self.addCleanup(host.doCleanups)
        host.setUp()
        host.configure(history=True)
        host.start_traced()
        host.receiver.receive(fixture.PRIVATE, sequence=73)
        self.assertTrue(host.receiver.sent.wait(5))
        end = time.monotonic() + 4
        while time.monotonic() < end:
            state = host.m.state()
            if state["metrics"]["paired"]:
                break
            time.sleep(.025)
        self.assertEqual(state["metrics"]["paired"], 1, (state["tasks"], state["metrics"]["notice"]))
        self.assertIn("一共六个", host.receiver.messages[0][1])
        task = state["tasks"][0]
        detail = host.api({"action": "task", "id": task["id"]})
        self.assertTrue(detail["models"])
        self.assertIn(state["config"]["llm.model"], task["model"])
        self.assertTrue(all(c["input_tokens"] == 77 and c["output_tokens"] == 5 for c in detail["models"]))
        self.assertTrue(all(c["cache_read_tokens"] is None for c in detail["models"]))
        self.assertEqual(sum(s["duration_ms"] for s in detail["timing"]), task["first_answer_ms"])
        self.assertNotIn(fixture.PRIVATE, json.dumps(detail, ensure_ascii=False))
        host.m.log.write(f"{fixture.PRIVATE} {fixture.SECRET} {fixture.OWNER}")
        path = host.api({"action": "export_diagnostics"})["path"]
        with ZipFile(path) as archive:
            raw = "".join(archive.read(name).decode() for name in archive.namelist())
            for marker in (fixture.SECRET, fixture.OWNER, fixture.BOT, fixture.ROOM, "小剧场", fixture.FRIEND,
                           fixture.PRIVATE, state["config"]["llm.model"], "一共六个", host.temp.name):
                self.assertNotIn(marker, raw)
            exported = json.loads(archive.read("tasks.json"))
            self.assertTrue(any(e["facts"].get("input_tokens") == 77 for e in exported[0]["events"]))
            self.assertNotIn("room", exported[0])
            self.assertNotIn("message", exported[0]["events"][0])
