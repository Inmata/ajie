"""Synthetic policy changes at ingestion, worker transfer and read boundaries."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from wxbot_framework import diagnostics as diag
from wxbot_framework.diagnostics import reader

ACCOUNT = "wxid_synthetic"
ROOM = "10001234@chatroom"
NUMBER = "18446744073709551615"


class PolicyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(diag.uninstall)
        self.base = Path(tmp.name)
        self.directory = self.base / ".runtime" / "local-trace"
        self.config = self.base / "bot_config.json"
        self.members = self.base / "members.json"
        self.db = self.base / "synthetic.sqlite3"
        self.config.write_text(json.dumps(dict(wechat_account=ACCOUNT, chat_allowlist=[ROOM],
                                               members_config_file="members.json")))
        self.policy()
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("CREATE TABLE chat_buffers(account, room, generation INTEGER, "
                         "context_floor INTEGER, PRIMARY KEY(account,room))")
            conn.execute("INSERT INTO chat_buffers VALUES(?,?,7,18)", (ACCOUNT, ROOM))

    def policy(self, **kwargs):
        fields = dict(history_enabled=True, daily_clear=False, database_file=self.db.name,
                      groups={ROOM: []})
        self.members.write_text(json.dumps({**fields, **kwargs}))

    def start(self):
        self.rec = diag.install(self.directory, policy_file=self.config)
        self.assertTrue(diag.active())
        self.scope = diag.scope_ref(ACCOUNT, ROOM)
        self.assertTrue(self.rec.sync())

    def record(self):
        self.start()
        self.assertIsNotNone(self.scope)
        self.assertIsNone(diag.scope_ref(ACCOUNT, "unknown"))
        self.assertIsNone(diag.scope_ref("other", ROOM))
        self.assertIsNone(diag.emit("image.vote"))
        self.assertIsNone(diag.emit("image.vote", scope=diag.new_ref()))
        self.assertIsNone(diag.emit("delivery.observation", status="server_ack_only"))
        self.root = diag.new_ref()
        diag.emit("ingress.received", root=self.root, scope=self.scope,
                  subject=diag.ref(f"native:{self.scope}:{NUMBER}"))
        self.assertTrue(self.rec.sync())

    def search(self, **kwargs):
        return reader.query(self.directory, scope=self.scope, policy_file=self.config, **kwargs)

    def reset_epoch(self):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE chat_buffers SET generation=8, context_floor=90")

    def test_no_business_orm_no_writes_and_no_historical_authority(self):
        before = self.db.read_bytes()
        with patch("wxbot_framework.storage.database.Database.connection",
                   side_effect=AssertionError("forbidden")):
            self.record()
            self.assertEqual(1, len(self.search()["rows"]))
            self.assertEqual(before, self.db.read_bytes())
            self.assertEqual("forbidden", reader.query(self.directory, scope=self.scope)["status"])
            self.assertEqual("forbidden", reader.query(self.directory, policy_file=self.config)["status"])
            self.assertEqual("forbidden", reader.query(self.directory, root=self.root)["status"])
            self.policy(history_enabled=False)
            self.assertEqual("forbidden", self.search()["status"])
            self.policy(daily_clear=True)
            self.assertEqual("forbidden", self.search()["status"])
            self.policy(groups={})
            self.assertEqual("forbidden", self.search()["status"])
            self.policy()
            self.reset_epoch()
            self.assertFalse(self.search()["rows"])
            old = self.scope
            self.start()
            self.assertNotEqual(old, self.scope)
            self.assertFalse(self.search()["rows"])

    def test_read_rechecks_scope_after_receiving_evidence(self):
        self.record()
        original = reader._read

        def change(*args, **kwargs):
            result = original(*args, **kwargs)
            self.assertEqual(1, len(result["rows"]))
            self.reset_epoch()
            return result

        with patch.object(reader, "_read", change):
            self.assertFalse(self.search()["rows"])

    def test_missing_business_db_never_created_or_repaired(self):
        absent = self.base / "never-create.sqlite3"
        self.policy(database_file=absent.name)
        self.start()
        self.assertIsNone(self.scope)
        self.assertFalse(absent.exists())
        self.assertIsNotNone(diag.emit("app.lifecycle", stage="runtime", status="started"))
        self.assertTrue(self.rec.sync())
        self.assertFalse(absent.exists())

    def test_malformed_number_is_rejected_before_the_reader_lease(self):
        self.record()
        with reader.read_slot(self.directory) as acquired:
            self.assertTrue(acquired)
            for invalid in ("0", "123\n4", str(2**64)):
                self.assertEqual("invalid", self.search(native_number=invalid)["status"])
            self.assertEqual("busy", self.search(native_number=NUMBER)["status"])

    def test_cli_no_implicit_scope_and_exact_number_not_in_output(self):
        self.record()
        # 多次启动独立 CLI 只校验授权和编号脱敏，使用已封存记录避开后台每秒的维护写入。
        diag.uninstall()
        args = [sys.executable, "-B", "-m", "tools.trace_query", str(self.directory), "find"]

        def run(extra, payload=b""):
            result = subprocess.run(args + extra, input=payload, capture_output=True, timeout=10)
            for private in (NUMBER, ACCOUNT, ROOM):
                self.assertNotIn(private.encode(), result.stdout + result.stderr)
            return json.loads(result.stdout)

        self.assertEqual("forbidden", run([])["status"])
        flags = ["--policy-file", str(self.config), "--scope", self.scope, "--native-stdin"]
        def expect_record(data):
            result = run(flags, data)
            self.assertEqual("ok", result["status"])
            self.assertEqual([self.root], [r["root"] for r in result["rows"]])

        expect_record(NUMBER.encode())
        for bad in (b"0", b"18446744073709551616", b"123\n4", b"z" * 1000):
            self.assertEqual("invalid", run(flags, bad)["status"])
        flags = ["--policy-file", str(self.config), "--request-stdin"]
        payload = json.dumps(dict(account=ACCOUNT, room=ROOM, native_number=NUMBER)).encode()
        with closing(sqlite3.connect(self.directory / reader.DB)) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            self.assertEqual("busy", run(flags, payload)["status"])
        expect_record(payload)
        self.assertEqual("forbidden", run(flags, payload.replace(b"wxid", b"fake"))["status"])

    def test_phrase_limited_to_authorized_group_live_floor_and_literal_window(self):
        import time

        from wxbot_framework.timeutil import iso_utc
        self.record()
        text = "fixture 50%_ ?' -- DROP TABLE messages"
        ts = iso_utc()
        old = "2001-12-02T01:02:03.000000Z"
        rows = [
            (18, ACCOUNT, ROOM, ts, text, "10", 0, 0, ""),
            (19, ACCOUNT, ROOM, ts, text, NUMBER, 0, 0, ""),
            (20, ACCOUNT, ROOM, ts, text, "11", 1, 0, ""),
            (21, "wxid_other", ROOM, ts, text, "12", 0, 0, ""),
            (22, ACCOUNT, "another@chatroom", ts, text, "13", 0, 0, ""),
            (23, ACCOUNT, ROOM, ts, "fixture 5000", "14", 0, 0, ""),
            (24, ACCOUNT, ROOM, old, text, "15", 0, 0, ""),
            (25, ACCOUNT, ROOM, ts, text, None, 0, 0, "voice"),
        ]
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, account, room, "
                       "received_at, text, context_message_id, is_self, bot_generated, context_kind)")
            db.execute("CREATE INDEX messages_by_room ON messages(account,room,id)")
            db.executemany("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?)", rows)
        before = self.db.read_bytes()
        result = self.search(phrase=text, account=ACCOUNT, room=ROOM, start_ns=time.time_ns() - 10**10,
                             end_ns=time.time_ns() + 10**10)
        self.assertEqual(3, len(result["origins"]))
        self.assertTrue(result["ambiguous"])
        self.assertEqual(1, sum(row["subject"] is None for row in result["origins"]))
        self.assertEqual({self.root}, {row["root"] for row in result["rows"]})
        for private in (ACCOUNT, ROOM, NUMBER, "DROP TABLE", "fixture 50%"):
            self.assertNotIn(private, json.dumps(result))
        self.assertEqual(before, self.db.read_bytes())
        self.assertEqual("invalid", self.search(phrase=text, account=ACCOUNT, room=ROOM,
                                                start_ns=0, end_ns=time.time_ns())["status"])
        self.assertEqual("invalid", self.search(phrase="")["status"])
        self.assertEqual("invalid", self.search(phrase="x" * 1000)["status"])
        self.assertEqual("invalid", self.search(phrase=text, native_number=NUMBER)["status"])
        self.policy(history_enabled=False)
        self.assertEqual("forbidden", self.search(phrase=text, account=ACCOUNT, room=ROOM)["status"])
        diag.request_scope_refresh()
        self.assertTrue(self.rec.sync())
        self.policy()
        diag.request_scope_refresh()
        self.assertTrue(self.rec.sync())
        self.scope = diag.scope_ref(ACCOUNT, ROOM)
        fresh = diag.emit("ingress.received", scope=self.scope,
                          subject=diag.ref(f"native:{self.scope}:667"))
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?)",
                       (26, ACCOUNT, ROOM, iso_utc(), "fresh evidence", "667", 0, 0, ""))
        self.assertTrue(self.rec.sync())
        renewed = self.search(phrase="fresh evidence", account=ACCOUNT, room=ROOM)
        self.assertEqual([fresh], [row["event_id"] for row in renewed["rows"]])
        hidden = self.search(phrase=text, account=ACCOUNT, room=ROOM)
        self.assertFalse(hidden["rows"])
        self.assertFalse(hidden["origins"])
        self.assertTrue(hidden["origin_window"]["renewed_scope_only"])

    def test_post_commit_refresh_advances_epoch_and_rejects_old_callback(self):
        self.record()
        old = self.scope
        self.reset_epoch()
        diag.revoke(old)
        diag.request_scope_refresh()
        self.assertTrue(self.rec.sync())
        active = diag.scope_ref(ACCOUNT, ROOM)
        self.assertTrue(active)
        self.assertNotEqual(active, old)
        self.assertIsNone(diag.emit("delivery.observation", scope=old))
        self.assertIsNone(diag.scope_ref(ACCOUNT, ROOM, 7))
        self.assertEqual(active, diag.scope_ref(ACCOUNT, ROOM, 8))
        event = diag.emit("ingress.received", scope=active)
        self.assertTrue(self.rec.sync())
        self.scope = active
        self.assertEqual([event], [e["event_id"] for e in self.search()["rows"]])
        self.policy(history_enabled=False)
        diag.request_scope_refresh()
        self.assertTrue(self.rec.sync())
        self.assertIsNone(diag.scope_ref(ACCOUNT, ROOM))
        self.assertIsNone(diag.emit("delivery.observation", scope=active))

    def test_refresh_is_nonwaiting_and_busy_failure_can_retry(self):
        self.record()
        old = self.scope
        self.reset_epoch()
        with reader.read_slot(self.directory) as acquired:
            self.assertTrue(acquired)
            diag.revoke(old)
            diag.request_scope_refresh()
            self.assertIsNone(diag.scope_ref(ACCOUNT, ROOM))
            self.assertIsNone(diag.emit("delivery.observation", scope=old))
            self.assertTrue(self.rec.sync())
            self.assertIsNone(diag.scope_ref(ACCOUNT, ROOM))
        diag.request_scope_refresh()
        self.assertTrue(self.rec.sync())
        self.assertTrue(diag.scope_ref(ACCOUNT, ROOM))

    def test_confirmed_withdrawal_then_same_business_epoch_renews_only_diagnostic_grant(self):
        self.record()
        old, old_root = self.scope, self.root
        for _ in range(2):
            previous = self.scope
            self.policy(history_enabled=False)
            diag.request_scope_refresh()
            self.assertTrue(self.rec.sync())
            self.assertIsNone(diag.scope_ref(ACCOUNT, ROOM))
            self.assertFalse(self.search()["rows"])
            self.policy()
            diag.request_scope_refresh()
            self.assertTrue(self.rec.sync())
            current = diag.scope_ref(ACCOUNT, ROOM)
            self.assertIsNotNone(current)
            self.assertNotIn(current, (old, previous))
            self.assertEqual(current, reader.scope_ref(self.directory, ACCOUNT, ROOM,
                                                       policy_file=self.config))
            self.assertIsNone(diag.emit("delivery.observation", scope=previous))
            self.assertFalse(self.search()["rows"])
            self.scope = current
            root = diag.new_ref()
            diag.emit("ingress.received", root=root, scope=current,
                      subject=diag.ref(f"native:{current}:{NUMBER}"))
            self.assertTrue(self.rec.sync())
            self.assertEqual([root], [r["root"] for r in self.search(native_number=NUMBER)["rows"]])
            self.start()
            self.assertEqual(current, self.scope)
            self.assertFalse(self.search(root=old_root)["rows"])
            self.assertEqual([root], [r["root"] for r in self.search()["rows"]])

    def test_temporary_unreadable_policy_does_not_permanently_revoke(self):
        self.record()
        old = self.scope
        with patch("wxbot_framework.diagnostics.recorder.authorization",
                   side_effect=PermissionError("transient")):
            diag.request_scope_refresh()
            self.assertTrue(self.rec.sync())
            self.assertIsNone(diag.scope_ref(ACCOUNT, ROOM))
        diag.request_scope_refresh()
        self.assertTrue(self.rec.sync())
        self.assertEqual(old, diag.scope_ref(ACCOUNT, ROOM))
        self.assertEqual(1, len(self.search()["rows"]))

    def test_withdraw_and_restore_before_query_release_does_not_leak_old_grant(self):
        self.record()
        old = self.scope
        original = reader._read

        def interrupt(*args, **kwargs):
            result = original(*args, **kwargs)
            diag.revoke(old)
            return result

        with patch.object(reader, "_read", interrupt):
            self.assertFalse(self.search()["rows"])

    def test_temporary_refusal_recovers_without_another_refresh_request(self):
        import time

        self.record()
        before = self.scope
        with reader.read_slot(self.directory) as acquired:
            self.assertTrue(acquired)
            diag.request_scope_refresh()
            self.assertTrue(self.rec.sync())
            self.assertIsNone(diag.scope_ref(ACCOUNT, ROOM))
            self.assertNotIn(before, self.rec.revoked)
            self.assertIsNotNone(diag.emit("app.lifecycle", stage="runtime", status="started"))
            self.assertTrue(self.rec.sync())
        deadline = time.monotonic() + 3
        while not diag.scope_ref(ACCOUNT, ROOM) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(before, diag.scope_ref(ACCOUNT, ROOM))
        self.assertEqual(1, len(self.search()["rows"]))

    def test_business_epoch_alone_rejects_external_reader_before_tombstone_commit(self):
        from wxbot_framework.diagnostics.store import Store

        self.record()
        # 多次启动独立 CLI 只校验授权和编号脱敏，使用已封存记录避开后台每秒的维护写入。
        diag.uninstall()
        args = [sys.executable, "-B", "-m", "tools.trace_query", str(self.directory),
                "find", "--scope", self.scope, "--policy-file", str(self.config)]

        def external():
            result = subprocess.run(args, capture_output=True, timeout=10)
            return json.loads(result.stdout)

        self.assertEqual([self.root], [r["root"] for r in external()["rows"]])
        with patch.object(Store, "commit", side_effect=PermissionError("isolated")):
            self.reset_epoch()
            diag.revoke(self.scope)
            self.assertFalse(self.rec.sync(timeout=0.15))
            hidden = external()
            self.assertEqual("forbidden", hidden["status"])
            self.assertFalse(hidden["rows"])

    def test_observed_same_epoch_withdrawal_keeps_reader_lease_until_durable(self):
        from wxbot_framework.diagnostics.store import Store

        self.record()
        old = self.scope
        args = [sys.executable, "-B", "-m", "tools.trace_query", str(self.directory),
                "find", "--scope", self.scope, "--policy-file", str(self.config)]

        def external():
            return json.loads(subprocess.run(args, capture_output=True, timeout=10).stdout)

        with patch.object(Store, "commit", side_effect=PermissionError("isolated")):
            self.policy(history_enabled=False)
            diag.request_scope_refresh()
            self.assertFalse(self.rec.sync(0.15))
            self.assertIn(old, self.rec.revoked)
            self.policy()
            diag.request_scope_refresh()
            pending = external()
            self.assertEqual("busy", pending["status"])
            self.assertFalse(pending["rows"])
            self.assertIsNone(diag.emit("delivery.observation", scope=old))
        self.assertTrue(self.rec.sync())
        self.assertEqual("forbidden", external()["status"])
        current = diag.scope_ref(ACCOUNT, ROOM)
        self.assertTrue(current)
        self.assertNotEqual(old, current)
