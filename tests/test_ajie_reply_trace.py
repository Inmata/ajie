"""从合成消息到本机评测、现场和导出的权限与计时检查。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import threading
import time
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

import test_ajie_management as fixture
from support import wait_for
from wxbot_framework import diagnostics as diag
from wxbot_framework.diagnostics import reply_archive
from wxbot_framework.diagnostics.recorder import DB
from wxbot_framework.diagnostics.slots import read_slot


class ReplyTraceTest(TestCase):
    def setUp(self):
        self.host = host = fixture.ManagementTest()
        self.addCleanup(host.doCleanups)
        host.setUp()
        host.configure(history=True)
        self.api = host.api
        self.folder = host.m.directory / ".runtime" / "local-trace"
        self.fragments = self.folder / reply_archive.FILE

    def start(self, capture=True):
        if capture:
            self.host.save({"logs.capture_scene": True})
        self.host.start_traced()
        self.scope = diag.scope_ref(fixture.BOT, fixture.ROOM)

    def recorded(self, capture=True):
        self.start(capture)
        self.host.receiver.receive(fixture.PRIVATE, sequence=56)
        self.assertTrue(self.host.receiver.sent.wait(5))
        self.api({"action": "stop"})
        state = self.host.m.state()
        self.assertTrue(state["tasks"], state["metrics"])
        task = state["tasks"][0]
        self.assertEqual(self.catalog()["tasks"][0]["id"], task["id"])
        self.root = task["id"]

    def act(self, action="detail", **options):
        return self.api({"action": "trace_" + action, "id": self.root, "room": fixture.ROOM, **options})

    def catalog(self, **options):
        return self.api(dict(action="trace_catalog", **options))

    def test_actual_prompt_output_delivery_and_off_by_default(self):
        self.recorded(False)
        self.assertFalse(self.fragments.exists())
        detail = self.act(reveal=True)
        self.assertEqual(detail["scene"]["state"], "off")
        self.assertNotIn(fixture.PRIVATE, json.dumps(detail, ensure_ascii=False))
        self.host.save({"logs.capture_scene": True})
        self.assertEqual(self.act(reveal=True)["scene"]["state"], "missing")
        self.act("mark", op="freeze")
        with self.assertRaisesRegex(ValueError, "本机原文"):
            self.act("replay")

    def test_visible_fields_match_exact_request_and_are_encrypted_and_scoped(self):
        self.recorded()
        public = self.act()
        self.assertEqual(public["scene"]["state"], "hidden")
        self.assertEqual(public["scene"]["items"], [])
        self.assertNotIn(fixture.PRIVATE, json.dumps([public, self.catalog(), self.host.m.state()], ensure_ascii=False))
        private = self.act(reveal=True)
        scene, flow = private["scene"], private["flow"]
        self.assertFalse(scene["partial"])
        self.assertEqual(scene["state"], "visible")
        links = {event for node in flow["nodes"] for event in node["events"]}
        self.assertTrue(all(item["event"] in links for item in scene["items"]))
        values = {part["label"]: part["value"] for item in scene["items"] for part in item["sections"]}
        messages = next(req["messages"] for req in self.host.target.inputs if "messages" in req)
        self.assertEqual(values["系统提示词"], messages[0]["content"])
        self.assertEqual(values["本轮输入"], messages[-1]["content"])
        self.assertEqual(values["当前提问"], fixture.PRIVATE)
        self.assertEqual(values["模型返回"], "一共六个。")
        self.assertEqual(values["选用答复"], "一共六个。")
        self.assertEqual(values["提交内容"], self.host.receiver.messages[0][1])
        self.assertNotIn(fixture.SECRET, json.dumps(private, ensure_ascii=False))
        self.assertEqual(flow["first_ms"], flow["complete_ms"])
        self.assertIsNone(private["record"]["observation"])
        for db in (self.fragments, self.folder / DB):
            raw = db.read_bytes()
            for word in (fixture.PRIVATE, fixture.SECRET, "一共六个。", fixture.ROOM):
                self.assertNotIn(word.encode("utf8"), raw)
        with self.assertRaises(ValueError):
            self.act(room=fixture.OFF, reveal=True)
        with self.assertRaises(ValueError):
            self.act(id="x", reveal=True)
        with read_slot(self.folder) as acquired:
            self.assertTrue(acquired)
            self.assertIn("正忙", self.host.m.state()["metrics"]["notice"])
            with self.assertRaisesRegex(ValueError, "正忙"):
                self.act(reveal=True)

    def test_encrypted_case_survives_event_rollover_replays_locally_and_forgets(self):
        self.recorded()
        self.act("mark", op="good")
        original = self.act(reveal=True)
        self.assertEqual(original["record"]["label"], "good")
        self.assertTrue(original["record"]["frozen_at"])
        self.act("mark", op="issue")
        self.act("mark", op="todo", note="待复查的私密备注")
        self.act("mark", op="done")
        self.act("mark", op="todo")
        self.assertNotIn("待复查的私密备注", json.dumps([self.catalog(saved=True), self.act()], ensure_ascii=False))
        self.assertEqual(self.act(reveal=True)["record"]["note"], "")
        editing = self.act(show_note=True)
        self.assertEqual(editing["record"]["note"], "待复查的私密备注")
        self.assertFalse(editing["scene"]["items"])
        with self.assertRaises(ValueError):
            self.act("mark", op="todo", note="过长" * 101)
        with sqlite3.connect(self.folder / DB) as db:
            db.execute("DELETE FROM events WHERE root=?", (self.root,))
        db.close()
        self.assertEqual(self.catalog()["tasks"], [])
        task, = self.catalog(saved=True)["tasks"]
        self.assertEqual((task["label"], task["todo"]), ("issue", "open"))
        self.assertEqual(self.act(reveal=True)["scene"], original["scene"])
        self.assertEqual(self.act()["flow"], original["flow"])
        with patch("socket.socket.connect", side_effect=AssertionError("回放试图联网")), \
                patch("subprocess.Popen", side_effect=AssertionError("回放试图执行外部程序")):
            result = self.act("replay")
        self.assertTrue(any(s["before"] == "一共六个。" and s["before"] == s["after"] for s in result["steps"]))
        self.assertEqual(len(self.host.receiver.messages), 1)
        self.act("mark", op="forget")
        self.assertEqual(self.catalog(saved=True)["tasks"], [])
        with self.assertRaises(ValueError):
            self.act(reveal=True)

    def test_wechat_clock_is_independent_no_answer_missing_receipt_and_safe_export(self):
        self.recorded()
        original = self.act()["flow"]
        times = dict(sent="2026-12-23T23:59:59+08:00", progress="2026-12-24T00:00:00+08:00",
                     first="2026-12-24T00:00:04+08:00", complete="2026-12-24T00:00:12+08:00",
                     no_answer=False, precision="second")
        for changes in ({"first": None}, {"sent": "bad"}, {"complete": times["progress"]},
                        {"progress": "2026-12-24T00:00:00"}, {"precision": "hour"}, {"no_answer": True}):
            with self.assertRaises(ValueError):
                self.act("observe", observation={**times, **changes})
        self.act("observe", observation=times)
        self.act("mark", op="todo", note="仅限自己的提示")
        self.assertEqual(self.act()["flow"], original)
        self.assertEqual(self.act()["record"]["observation"], times)
        path = Path(self.act("export")["path"])
        with ZipFile(path) as bundle:
            self.assertEqual(bundle.namelist(), ["trace.json"])
            raw = bundle.read("trace.json").decode("utf8")
        for secret in (self.root, self.scope, fixture.ROOM, fixture.BOT, fixture.FRIEND, fixture.PRIVATE,
                       fixture.SECRET, "一共六个", "仅限自己的提示", "小剧场", "gemini-helium"):
            self.assertNotIn(secret, raw)
        result = json.loads(raw)
        self.assertEqual(result["wechat"], dict(precision="second", no_answer=False, progress_ms=1000,
                                                first_ms=5000, complete_ms=13000))
        self.assertEqual(result["backend"]["first_ms"], original["first_ms"])
        self.assertTrue(any(e["facts"].get("input_tokens") == 77 for e in result["events"]))
        self.act("observe", observation={**times, "no_answer": True, "first": None, "complete": None})
        self.assertTrue(self.act()["record"]["observation"]["no_answer"])
        self.assertIsNone(self.act()["record"]["observation"]["first"])
        self.assertEqual(self.act()["flow"], original)
        self.act("observe", observation=None)
        self.assertIsNone(self.act()["record"]["observation"])

    def test_expired_permission_query_reports_timeout_without_marking_the_reply(self):
        self.recorded()
        with patch("wxbot_framework.diagnostics.dashboard.DASHBOARD_BUDGET", 0):
            state = self.host.m.state()
            self.assertEqual(state["tasks"], [])
            self.assertIn("超时", state["metrics"]["notice"])
            with self.assertRaisesRegex(ValueError, "超时"):
                self.act("mark", op="issue")
        with patch("wxbot_framework.diagnostics.reader.authorization", side_effect=TimeoutError):
            with self.assertRaisesRegex(ValueError, "超时"):
                self.act("mark", op="issue")
        self.assertIsNone(self.act()["record"]["label"])

    def test_stop_keeps_ownership_until_final_archive_write_allows_marking(self):
        from concurrent.futures import ThreadPoolExecutor
        from wxbot_framework.diagnostics import recorder

        self.start()
        self.host.receiver.receive(fixture.PRIVATE, sequence=56)
        self.assertTrue(self.host.receiver.sent.wait(5))
        session = diag._session
        self.assertTrue(session.sync())
        writing, release = threading.Event(), threading.Event()
        clear = recorder.clear_scopes

        def hold_final_write(*args, **kwargs):
            if session._stopping:
                with reply_archive.archive(self.folder, exclusive=True):
                    writing.set()
                    release.wait(6)
            return clear(*args, **kwargs)

        with patch.object(recorder, "clear_scopes", hold_final_write), ThreadPoolExecutor(1) as pool:
            stopped = pool.submit(self.api, {"action": "stop"})
            try:
                self.assertTrue(writing.wait(6))
                with self.assertRaises(TimeoutError):
                    stopped.result(timeout=1.2)
            finally:
                release.set()
            stopped.result(timeout=6)
        self.root = self.host.m.state()["tasks"][0]["id"]
        self.act("mark", op="issue")
        self.assertEqual(self.act()["record"]["label"], "issue")

    def test_another_instance_reading_does_not_hide_or_block_marking_a_reply(self):
        self.recorded()
        other = self.host.temp / "second" / ".runtime" / "local-trace"
        other.mkdir(parents=True)
        with read_slot(other) as acquired:
            self.assertTrue(acquired)
            self.assertEqual([task["id"] for task in self.host.m.state()["tasks"]], [self.root])
            self.act("mark", op="issue")
        self.assertEqual(self.act()["record"]["label"], "issue")

    def test_disabling_capture_clears_saved_scope_and_cannot_revive_it(self):
        self.recorded()
        self.act("mark", op="issue")
        self.act("mark", op="todo", note="核对原话")
        self.act("observe", observation=dict(sent="2026-12-24T12:12:00+08:00", no_answer=True, precision="second"))
        self.host.save({"logs.capture_scene": False})
        self.assertEqual(self.act(reveal=True)["scene"]["state"], "off")
        self.host.save({"logs.capture_scene": True})
        self.assertEqual(self.act(reveal=True)["scene"]["state"], "missing")
        item, = self.catalog(saved=True, reveal=True)["tasks"]
        self.assertEqual((item["label"], item["todo"]), ("issue", "open"))
        self.assertNotIn("answer", item)
        record = self.act(show_note=True)["record"]
        self.assertTrue(record["observation"]["no_answer"])
        self.assertEqual(record["note"], "核对原话")
        with self.assertRaises(ValueError):
            self.act("replay")

    def test_disabling_one_group_removes_its_copies_when_reenabled(self):
        self.recorded()
        self.act("mark", op="good")
        self.host.save({}, groups=[dict(item, enabled=False) for item in fixture.GROUPS])
        with self.assertRaises(ValueError):
            self.act(reveal=True)
        self.host.save({}, groups=fixture.GROUPS)
        self.assertFalse(self.catalog(saved=True)["tasks"])
        self.assertEqual(self.act(reveal=True)["scene"]["state"], "missing")

    def test_history_off_blocks_live_and_frozen_reads(self):
        self.recorded()
        self.act("mark", op="freeze")
        self.host.save({"members.history_enabled": False})
        self.assertFalse(self.catalog()["tasks"])
        for action in ("detail", "export", "replay", "mark"):
            with self.assertRaises(ValueError):
                self.act(action, reveal=True)
        self.host.save({"members.history_enabled": True})
        self.assertFalse(self.catalog(saved=True)["tasks"])

    def test_overview_allows_trace_writer_while_summarizing_the_snapshot(self):
        from contextlib import closing
        from wxbot_framework.diagnostics import dashboard

        self.recorded(capture=False)
        summarize = dashboard.summary_rows

        def while_summarizing(records, rooms, names):
            with closing(sqlite3.connect(self.folder / DB, timeout=0)) as writer:
                writer.execute("BEGIN EXCLUSIVE")
            return summarize(records, rooms, names)

        with patch.object(dashboard, "summary_rows", while_summarizing):
            state = self.host.m.state()
        self.assertEqual(state["metrics"]["notice"], "")
        self.assertEqual([task["id"] for task in state["tasks"]], [self.root])

    def test_overview_denies_revoked_snapshot_even_after_writer_exits(self):
        from wxbot_framework.diagnostics import dashboard

        self.start(capture=False)
        self.host.receiver.receive(fixture.PRIVATE, sequence=56)
        self.assertTrue(self.host.receiver.sent.wait(5))
        self.assertTrue(diag._session.sync())
        self.assertTrue(self.host.m.state()["tasks"])
        summarize = dashboard.summary_rows

        def withdraw(records, rooms, names):
            rows = summarize(records, rooms, names)
            self.assertIn(self.scope, rooms)
            diag.revoke(self.scope)
            diag.uninstall(timeout=5)
            self.assertNotIn(self.folder, dashboard.LIVE)
            return rows

        with patch.object(dashboard, "summary_rows", withdraw):
            state = self.host.m.state()
        self.assertTrue(state["metrics"]["notice"])
        self.assertEqual(state["tasks"], [])

    def test_cross_day_pages_and_direct_open_outside_the_dashboard(self):
        self.start()
        roots = []
        for _ in range(106):
            root = diag.new_ref()
            roots.append(root)
            self.assertTrue(diag.emit("ingress.received", root=root, scope=self.scope, mentioned=True, is_self=False))
            self.assertTrue(diag.emit("front.exit", root=root, scope=self.scope, reason="cancelled"))
        # 最老任务后来又记了一次停止。目录仍按首次可见事件排序。
        self.assertTrue(diag.emit("front.exit", root=roots[0], scope=self.scope, reason="cancelled"))
        self.api({"action": "stop"})
        with sqlite3.connect(self.folder / DB) as db:
            db.execute("UPDATE events SET occurred_ns=occurred_ns-? WHERE root=?", (2 * 86400 * 10**9, roots[0]))
        db.close()
        collected, before = [], None
        while True:
            result = self.catalog(before=before, room=fixture.ROOM)
            collected += [task["id"] for task in result["tasks"]]
            before = result["next_before"]
            if not before:
                break
        self.assertEqual(collected, roots[::-1])
        self.root = roots[0]
        self.assertNotIn(self.root, {r["id"] for r in self.host.m.state()["tasks"]})
        detail = self.act()
        self.assertIsNone(detail["flow"]["first_ms"])
        self.assertEqual(detail["task"]["status"], "cancelled")
        stamp = datetime.fromisoformat(detail["task"]["time"])
        self.assertLess(stamp, datetime.now(stamp.tzinfo)-timedelta(days=1))

    def test_revocation_purges_encrypted_rows_and_frozen_records(self):
        self.start()
        self.root = diag.new_ref()
        diag.emit("ingress.received", root=self.root, scope=self.scope, mentioned=True, scene=(("文本", "撤回内容"),))
        self.assertTrue(diag._session.sync())
        self.act("mark", op="freeze")
        diag.revoke(self.scope)
        self.assertTrue(diag._session.sync())
        self.assertEqual(self.catalog(saved=True)["tasks"], [])
        with sqlite3.connect(self.fragments) as db:
            for table in ("fragments", "saved"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        db.close()

    def test_scene_failures_do_not_stop_receipt_and_overflow_is_visible(self):
        self.start()
        self.root = diag.new_ref()
        diag.emit("ingress.received", root=self.root, scope=self.scope, mentioned=True,
                  scene=(("文本", "甲" * (reply_archive.MAX_TEXT + 2)),))
        self.assertTrue(diag._session.sync())
        captured = self.act(reveal=True)["scene"]
        self.assertTrue(captured["partial"])
        self.assertEqual(len(captured["items"][0]["sections"][0]["value"]), reply_archive.MAX_TEXT)
        with patch.object(reply_archive, "seal", side_effect=OSError):
            self.host.receiver.receive(fixture.PRIVATE, sequence=93)
            self.assertTrue(self.host.receiver.sent.wait(5))
            wait_for(lambda: diag._session.scene_problem, 3)
        self.assertEqual(len(self.host.receiver.messages), 1)
        self.assertTrue(diag._session.active)

    def test_receiver_does_not_wait_for_protected_scene_writes(self):
        self.start()
        entered, release = threading.Event(), threading.Event()
        seal = reply_archive.seal

        def slow_write(value):
            entered.set()
            release.wait(5)
            return seal(value)

        with patch.object(reply_archive, "seal", slow_write):
            try:
                self.assertTrue(diag.emit("ingress.received", scope=self.scope, mentioned=True,
                                          scene=(("正文", "合成现场"),)))
                self.assertTrue(entered.wait(3))
                self.host.receiver.receive(fixture.PRIVATE, sequence=92)
                self.assertTrue(self.host.receiver.sent.wait(3))
                self.assertFalse(release.is_set())
            finally:
                release.set()
            self.assertTrue(diag._session.sync())

    def test_directory_clips_require_explicit_reveal_and_matching_day(self):
        self.recorded()
        self.act("mark", op="issue")
        now = datetime.fromisoformat(self.act()["task"]["time"])
        for saved in (False, True):
            args = dict(saved=saved, day=now.date().isoformat())
            row, = self.catalog(**args)["tasks"]
            self.assertNotIn("question", row)
            self.assertNotIn("answer", row)
            visible, = self.catalog(**args, reveal=True)["tasks"]
            self.assertEqual(visible["question"], fixture.PRIVATE)
            self.assertIn("一共六个。", visible["answer"])
            self.assertNotIn("提示词", str(visible))
            yesterday = (now - timedelta(days=1)).date().isoformat()
            self.assertFalse(self.catalog(saved=saved, day=yesterday, reveal=True)["tasks"])
            self.assertFalse(self.catalog(saved=saved, room=fixture.OFF, reveal=True)["tasks"])
        with self.assertRaises(ValueError):
            self.catalog(day="2026-02-30")

    def test_progress_and_unconfirmed_content_never_preview_as_an_answer(self):
        self.start()
        self.root = diag.new_ref()
        with diag.bound(self.root, scope=self.scope):
            diag.emit("ingress.received", mentioned=True, scene=(("收到的文字", "问" * 111),))
            for role, status in (("progress", "backend_submit_only"), ("answer", "confirmation_pending")):
                ref = diag.new_ref()
                diag.emit("delivery.request", subject=ref, role=role, medium="text", status="returned",
                          scene=(("提交内容", "暂不确认"),))
                diag.emit("delivery.attempt", parent=ref, role=role, medium="text", status=status)
        self.api({"action": "stop"})
        self.act("mark", op="freeze")
        for saved in (False, True):
            row, = self.catalog(saved=saved, reveal=True)["tasks"]
            self.assertEqual(row["question"], "问" * 96)
            self.assertNotIn("answer", row)

    def test_opening_task_reconstructs_reply_segment_to_submission_links(self):
        self.recorded()
        detail = self.act(reveal=True)
        scene = detail["scene"]["items"]
        ids = {item["kind"]: item["event"] for item in scene}
        nodes = detail["flow"]["nodes"]
        linked = {event: n for n in nodes for event in n["events"]}
        selected = linked[ids["writer.selected"]]
        part = linked[ids["writer.part"]]
        sent = linked[ids["delivery.request"]]
        self.assertIn(linked[ids["writer.delivery_plan"]]["id"], selected["parents"])
        self.assertIn(selected["id"], part["parents"])
        self.assertIn(part["id"], sent["parents"])
        self.assertTrue(any(sent["id"] in n["parents"] and "回执" in n["title"] for n in nodes))
        self.assertIn("writer.context", ids)
        self.assertFalse(any(n["status"] == "pending" and n["detail"] == "记录齐全" for n in nodes))

    def test_readonly_logs_cannot_undo_revocation_or_resurrect_frozen_text(self):
        from stat import S_IREAD

        self.recorded()
        self.act("mark", op="freeze")
        log = self.host.m.log
        files = [log.directory / f"{name}-{log.date}.jsonl" for name in ("settings", "console")]
        modes = {path: path.stat().st_mode for path in files}
        try:
            for path in files:
                path.chmod(S_IREAD)
            saved = self.host.save({"logs.capture_scene": False})
        finally:
            for path, mode in modes.items():
                path.chmod(mode)
        data = self.host.m.store.load()
        self.assertEqual(saved["revision"], data["revision"])
        self.assertFalse(data["logs"]["capture_scene"])
        errors = [entry["message"] for entry in log.tail() if entry["level"] == "ERROR"]
        self.assertIn("修改记录写入失败", errors)
        self.assertIn("运行日志写入失败", errors)
        with sqlite3.connect(self.fragments) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM fragments").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(scene) FROM saved").fetchone()[0], 0)
        db.close()
        self.host.save({"logs.capture_scene": True})
        self.assertEqual(self.act(reveal=True)["scene"]["state"], "missing")

    def test_busy_scene_does_not_publish_unfinished_permission_change(self):
        from contextlib import closing

        self.recorded()
        for begin in ("BEGIN IMMEDIATE", "BEGIN"):
            with self.subTest(begin=begin), closing(sqlite3.connect(self.fragments)) as db:
                db.execute(begin)
                db.execute("SELECT count(*) FROM fragments").fetchone()
                with self.assertRaisesRegex(ValueError, "正忙"):
                    self.host.save({"logs.capture_scene": False})
                self.assertTrue(self.host.m.store.load()["logs"]["capture_scene"])
        self.host.save({"logs.capture_scene": False})
        self.host.save({"logs.capture_scene": True})
        self.assertEqual(self.act(reveal=True)["scene"]["state"], "missing")

    def test_receipt_without_freeze_survives_log_rotation_and_can_be_removed(self):
        self.recorded()
        self.act("observe", observation=dict(sent="2026-12-24T12:12:00+08:00", no_answer=True, precision="second"))
        with sqlite3.connect(self.folder / DB) as db:
            db.execute("DELETE FROM events WHERE root=?", (self.root,))
        db.close()
        detail = self.act(reveal=True)
        self.assertTrue(detail["record"]["observation"]["no_answer"])
        self.assertFalse(detail["record"]["frozen_at"])
        self.assertFalse(detail["scene"]["items"])
        self.act("observe", observation=None)
        self.assertFalse(self.catalog(saved=True)["tasks"])

    def test_earliest_acknowledged_text_with_missing_capture_never_substitutes_second(self):
        self.start()
        self.root = diag.new_ref()
        with diag.bound(self.root, scope=self.scope):
            diag.emit("ingress.received", mentioned=True, scene=(("收到的文字", "题目"),))
            for index in range(2):
                subject = diag.new_ref()
                diag.emit("delivery.request", subject=subject, role="answer", medium="text", status="returned",
                          index=index, scene=(("提交内容", f"答复{index}"),))
                diag.emit("delivery.attempt", parent=subject, role="answer", medium="text",
                          status="server_ack_only", boundary_ns=time.monotonic_ns())
        self.api({"action": "stop"})
        self.assertEqual(self.catalog(reveal=True)["tasks"][0]["answer"], "答复0")
        with sqlite3.connect(self.fragments) as db:
            db.execute("DELETE FROM fragments WHERE pos=(SELECT min(pos) FROM fragments WHERE kind='delivery.request')")
        db.close()
        self.assertTrue(self.act(reveal=True)["scene"]["partial"])
        self.act("mark", op="good")
        for saved in (True, False):
            row, = self.catalog(saved=saved, reveal=True)["tasks"]
            self.assertNotIn("answer", row)

    def test_timezone_change_aligns_frozen_list_filter_and_original_node_clock(self):
        self.recorded()
        self.act("mark", op="good")
        original = self.act()
        expected = datetime.fromisoformat(original["task"]["time"]).astimezone(timezone.utc)
        self.host.save({"system.display_timezone": "UTC"})
        day = expected.date().isoformat()
        row, = self.catalog(saved=True, day=day)["tasks"]
        self.assertEqual(row["time"], expected.isoformat(timespec="milliseconds"))
        self.assertEqual(self.act()["task"]["time"], row["time"])
        self.assertTrue(self.act()["flow"]["nodes"][0]["at"].endswith("+00:00"))

    def test_revocation_retries_after_scene_storage_unlocks(self):
        self.start()
        self.root = diag.new_ref()
        diag.emit("ingress.received", root=self.root, scope=self.scope, mentioned=True, scene=(("文本", "撤回内容"),))
        self.assertTrue(diag._session.sync())
        with sqlite3.connect(self.fragments) as db:
            db.execute("BEGIN IMMEDIATE")
            diag.revoke(self.scope)
            wait_for(lambda: diag._session.scene_problem, 3)
        db.close()
        with sqlite3.connect(self.fragments) as db:
            wait_for(lambda: db.execute("SELECT count(*) FROM fragments").fetchone()[0] == 0)
        db.close()

    def test_stopping_discards_already_expired_data_even_without_new_messages(self):
        self.start()
        self.root = diag.new_ref()
        diag.emit("ingress.received", root=self.root, scope=self.scope, mentioned=True, scene=(("现场", "过期"),))
        self.assertTrue(diag._session.sync())
        self.act("mark", op="good")
        with sqlite3.connect(self.fragments) as db:
            db.execute("UPDATE saved SET expires=0")
            db.execute("UPDATE fragments SET expires=0")
        db.close()
        self.api({"action": "stop"})
        with sqlite3.connect(self.fragments) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM saved UNION ALL SELECT 1 FROM fragments").fetchone())
        db.close()

    def test_frozen_content_over_three_quarters_does_not_drop_current_question(self):
        self.start()
        self.root = diag.new_ref()
        with patch.object(reply_archive, "MAX_PAGES", 64):
            with reply_archive.archive(self.folder) as db:
                db.execute("""INSERT INTO saved(scope,root,started,expires,body) VALUES(?,?,?, ?,zeroblob(176000))""",
                           (self.scope, diag.new_ref(), 0, time.time_ns() + 10**10))
            with diag.bound(self.root, scope=self.scope):
                diag.emit("ingress.received", mentioned=True, scene=(("文本", "首句"),))
                self.assertTrue(diag._session.sync())
                diag.emit("delivery.request", role="answer", medium="text", scene=(("提交内容", "第二句"),))
                self.assertTrue(diag._session.sync())
            scene = self.act(reveal=True)["scene"]
            self.assertEqual([s["sections"][0]["value"] for s in scene["items"]], ["首句", "第二句"])
            self.assertFalse(scene["partial"])

    def test_full_mention_queue_reports_a_missed_request_across_all_views(self):
        self.host.save({"system.plugin_queue_size": 1})
        self.start(capture=False)
        self.api(dict(action="plugin", name="stickers", op="enable"))
        self.api(dict(action="plugin", name="stickers", op="save", settings={"sender_scope": "仅维护者"}))
        record = self.host.m.runtime.app.plugins.records["mention_chat"]
        record.ready.clear()
        try:
            self.host.receiver.receive("@A姐\u2005第一条", sequence=1)
            wait_for(lambda: record.queue.unfinished_tasks and record.queue.empty())
            self.host.receiver.receive("@A姐\u2005第二条", sequence=2)
            self.host.receiver.receive("@A姐\u2005第三条", sequence=3)
            wait_for(lambda: record.dropped == 1)
            self.assertTrue(diag._session.sync())
            latest, waiting = self.host.m.state()["tasks"][:2]
            self.root = latest["id"]
            detail = self.act()
            current = self.api({"action": "task", "id": self.root})
            self.assertTrue(any(event["kind"] == "plugin.queue" and "队列已满" in event["message"]
                                for event in current["events"]))
            self.assertIn("队列已满", detail["flow"]["outcome"])
            self.assertNotEqual(waiting["status"], "failed")
            for task in (latest, current["task"], self.catalog()["tasks"][0], detail["task"]):
                self.assertEqual(task["id"], self.root)
                self.assertEqual(task["status"], "failed")
                self.assertIn("队列已满", task["issue"])
                self.assertIsNone(task["first_answer_ms"])
        finally:
            record.ready.set()

    def test_unrelated_queue_failures_do_not_turn_ordinary_chat_into_missed_mentions(self):
        self.start(capture=False)
        root = diag.new_ref()
        with diag.bound(root, scope=self.scope):
            diag.emit("ingress.received", mentioned=True)
            diag.emit("plugin.queue", plugin="stickers", status="queue_full")
        with diag.bound(diag.new_ref(), scope=self.scope):
            diag.emit("ingress.received", mentioned=False)
            diag.emit("plugin.queue", plugin="mention_chat", status="queue_full")
        self.api({"action": "stop"})
        for tasks in (self.host.m.state()["tasks"], self.catalog()["tasks"]):
            self.assertEqual([(t["id"], t["status"], t["issue"]) for t in tasks], [(root, "pending", None)])

    def test_list_overview_task_and_tracing_keep_missing_first_unknown(self):
        self.start()
        self.root = diag.new_ref()
        with diag.bound(self.root, scope=self.scope):
            diag.emit("ingress.received", mentioned=True)
            subject = diag.new_ref()
            diag.emit("delivery.request", subject=subject, index=1, medium="text", role="answer",
                      status="returned", scene=(("提交内容", "后半段"),))
            diag.emit("delivery.attempt", parent=subject, medium="text", role="answer",
                      boundary_ns=time.monotonic_ns(), status="backend_submit_only")
        self.api({"action": "stop"})
        overview = self.host.m.state()["tasks"][0]
        selected = self.api({"action": "task", "id": self.root})
        recent = self.catalog(reveal=True)["tasks"][0]
        detail = self.act()
        for task in (overview, selected["task"], recent, detail["task"]):
            self.assertIsNone(task["first_answer_ms"])
        self.assertIsNone(detail["flow"]["first_ms"])
        self.assertIsNone(selected["first_at"])
        self.assertNotIn("answer", recent)

    def test_budget_in_settings_reaches_writer_and_restore_respects_local_database_size(self):
        self.host.save({"logs.trace_budget_mib": 32})
        backup = self.api({"action": "backup"})
        self.host.save({"logs.trace_budget_mib": 96})
        self.start()
        self.assertEqual(diag._session.max_bytes, 96 * 1024**2)
        with self.assertRaises(ValueError):
            self.host.save({"logs.trace": False})
        self.api({"action": "stop"})
        with sqlite3.connect(self.folder / DB) as db:
            db.execute("CREATE TABLE trace_volume(data BLOB)")
            db.execute("INSERT INTO trace_volume VALUES(zeroblob(12000000))")
        db.close()
        with self.assertRaisesRegex(ValueError, "MiB"):
            self.host.save({"logs.trace_budget_mib": 32})
        self.api({"action": "restore", "id": backup["id"]})
        budget = self.host.m.store.load()["logs"]["trace_budget_mib"]
        self.assertGreater(budget * 1024**2, 3 * (self.folder / DB).stat().st_size)

    def test_saved_evaluation_counts_comparable_changes_only_and_never_returns_chat(self):
        self.host.target.picks = dict(scope="other", history="none", public="no", correction="no", available_source="given")
        self.recorded()
        self.act("mark", op="todo", note="备注不进入批量结果")
        with self.assertRaises(ValueError):
            self.act("evaluate")
        self.act("mark", op="good")
        with patch("socket.socket.connect", side_effect=AssertionError("回放不能向外请求")):
            result = self.act("evaluate")
        self.assertEqual(set(result), {"compared", "changed", "missing", "incomplete"})
        self.assertTrue(all(type(v) in (int, bool) for v in result.values()))
        self.assertGreater(result["compared"], 2)
        self.assertEqual(result["changed"], 0)
        self.assertFalse(result["incomplete"])
        with self.assertRaises(ValueError):
            self.act("evaluate", room=fixture.OFF)
        self.host.save({"logs.capture_scene": False})
        self.assertEqual(self.act("evaluate")["compared"], 0)
