"""Adversarial local-only tests, including failures below the event API."""
from contextlib import closing
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from wxbot_framework import diagnostics as diag
from wxbot_framework.diagnostics import reader
from wxbot_framework.diagnostics.recorder import DB
from wxbot_framework.diagnostics.store import Store


class Faults(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.addCleanup(diag.uninstall)

    def test_cold_start_rolls_back_partial_tables_before_retry(self):
        owner = SimpleNamespace(directory=self.directory, max_bytes=33554432, policy_tag="test")
        broken = "CREATE TABLE policy(id, tag); SELECT value FROM missing_table;"
        with patch("wxbot_framework.diagnostics.store.DDL", broken):
            with self.assertRaises(sqlite3.OperationalError):
                Store(owner)
        with closing(sqlite3.connect(self.directory / DB)) as db:
            self.assertEqual([], db.execute("SELECT name FROM sqlite_master").fetchall())
        with closing(Store(owner)) as store:
            self.assertEqual([("test",)], store.db.execute("SELECT tag FROM policy").fetchall())

    def test_safe_schema_rejects_verbatim_and_unbounded(self):
        rec = diag.install(self.directory)
        sentinel = "secretFixture"
        bad = [
            {"status": sentinel}, {"reason": sentinel}, {"plugin": sentinel},
            {"response_ref": sentinel}, {"attempt": float("nan")}, {"source": ["mutable"]},
            {"target": sentinel}, {"duration_ns": 1 << 1000}, {"stage": "C:/hidden.png"},
            {"action": "https://site/?token=h"}, {"role": "真实群昵称"}, {"key": "synthetic"},
        ]
        for fields in bad:
            with self.subTest(fields=fields):
                self.assertIsNone(diag.emit("model.attempt", **fields))
        self.assertIsNone(diag.emit("secret.fixture"))
        self.assertIsNone(diag.ref("a" * 257))
        self.assertIsNone(diag.ref(object()))
        self.assertIsNone(diag.emit("model.attempt", parent=sentinel))
        opaque = diag.ref(sentinel)
        diag.emit("model.attempt", model_ref=opaque, response_ref=None,
                  actual_model_ref=opaque, input_tokens=23, output_tokens=None,
                  usage_reported=True, status="returned", stage="intent")
        self.assertTrue(rec.sync())
        result = reader.query(self.directory)
        self.assertEqual(1, len(result["rows"]))
        self.assertEqual(opaque, result["rows"][0]["fields"]["actual_model_ref"])
        self.assertIn("rejected", {gap["reason"] for gap in result["gaps"]})
        self.assertNotIn(sentinel.encode(), (self.directory / DB).read_bytes())

    def test_retired_scope_takes_priority_even_with_stray_stored_row(self):
        rec = diag.install(self.directory)
        scope = diag.scope_ref("self", "room")
        root, subject = diag.new_ref(), diag.new_ref()
        diag.emit("ingress.received", scope=scope, root=root, subject=subject)
        self.assertTrue(rec.sync())
        diag.uninstall()
        with closing(sqlite3.connect(self.directory / DB)) as db, db:
            db.execute("INSERT INTO retired VALUES(?)", (scope,))
        for filters in ({}, {"scope": scope}, {"root": root}, {"subject": subject}):
            self.assertEqual([], reader.query(self.directory, **filters)["rows"])
        rec = diag.install(self.directory)
        self.assertTrue(rec.sync())
        self.assertIsNone(diag.emit("delivery.observation", scope=scope))
        self.assertFalse(reader.query(self.directory)["rows"])

    def test_try_publish_busy_slot_cannot_wait_or_claim_complete(self):
        rec = diag.install(self.directory)
        self.assertTrue(rec.sync())
        completed = threading.Event()
        with rec._slot:
            def publish():
                diag.emit("ingress.received")
                completed.set()
            thread = threading.Thread(target=publish, daemon=True)
            thread.start()
            self.assertTrue(completed.wait(0.5))
        thread.join()
        self.assertTrue(rec.sync())
        result = reader.query(self.directory)
        self.assertTrue(result["watermarks"][0]["coverage_unknown"])
        self.assertEqual("partial", result["status"])

    def test_active_read_slot_shared_with_other_processes(self):
        rec = diag.install(self.directory)
        self.assertTrue(rec.sync())
        with reader.read_slot(self.directory) as acquired:
            self.assertTrue(acquired)
            self.assertEqual("busy", reader.query(self.directory)["status"])
            child = subprocess.run([sys.executable, "-B", "-m", "tools.trace_query",
                                    str(self.directory), "find"], check=False,
                                   capture_output=True, timeout=10)
            self.assertIn(b'"status":"busy"', child.stdout)

    def test_crash_tail_reports_last_confirmed_not_false_zero(self):
        code = ("import os, sys; from wxbot_framework import diagnostics as d;"
                "r=d.install(sys.argv[1]); d.emit('ingress.received');"
                "assert r.sync(); os._exit(0)")
        subprocess.run([sys.executable, "-B", "-c", code, str(self.directory)],
                       timeout=10, check=True)
        missing = reader.query(self.directory, root=diag.new_ref())
        self.assertEqual("partial", missing["status"])
        self.assertEqual("unknown", missing["watermarks"][0]["tail"])
        self.assertEqual(1, missing["watermarks"][0]["committed"])
        reloaded = diag.install(self.directory)
        self.assertTrue(reloaded.sync())
        self.assertEqual(1, len(reader.query(self.directory)["rows"]))

    def test_writer_hang_bounded_slots_and_visible_pressure(self):
        rec = diag.install(self.directory, capacity=4)
        self.assertTrue(rec.sync())
        self.enterContext(diag.bound(diag.new_ref(), scope=diag.scope_ref("guest", "group")))
        started, release = threading.Event(), threading.Event()
        original = Store.commit

        def hold(store, *args):
            started.set()
            release.wait(2)
            original(store, *args)

        with patch.object(Store, "commit", hold):
            try:
                diag.emit("ingress.received")
                self.assertTrue(started.wait(1))
                for _ in range(3):
                    self.assertTrue(diag.emit("status.candidate", chars=10))
                self.assertIsNone(diag.emit("status.candidate", chars=20))
                self.assertTrue(diag.emit("delivery.observation"))
                self.assertIsNone(diag.emit("ingress.received"))
                self.assertEqual("pending_write", reader.query(self.directory)["status"])
                self.assertFalse(rec.sync(timeout=0.025))
            finally:
                release.set()
        self.assertTrue(rec.sync())
        result = reader.query(self.directory)
        self.assertEqual([1, 2, 3, 4, 6], [r["seq"] for r in result["rows"]])
        self.assertEqual({"queue_full", "detail_full"}, {g["reason"] for g in result["gaps"]})
        self.assertEqual(7, result["watermarks"][0]["committed"])

    def test_writer_permission_error_low_disk_then_recovery(self):
        rec = diag.install(self.directory)
        self.assertTrue(rec.sync())
        with patch.object(Store, "commit", side_effect=PermissionError()):
            diag.emit("ingress.received")
            self.assertFalse(rec.sync(0.15))
            self.assertEqual("storage", rec.problem)
        self.assertTrue(rec.sync())
        with patch("wxbot_framework.diagnostics.recorder.shutil.disk_usage") as usage:
            usage.return_value.free = 0
            diag.emit("delivery.observation")
            self.assertFalse(rec.sync(0.15))
            self.assertEqual("low_space", rec.problem)
        self.assertTrue(rec.sync())
        self.assertEqual(2, len(reader.query(self.directory)["rows"]))

    def test_setup_failure_never_creates_a_business_path_or_leaks(self):
        path = self.directory / "not-a-directory"
        path.write_text("existing")
        rec = diag.install(path)
        self.assertFalse(diag.active())
        self.assertEqual("setup", rec.problem)
        self.assertIsNone(diag.emit("ingress.received"))
        self.assertEqual("existing", path.read_text())

    def test_time_roll_and_corrupt_bytes(self):
        rec = diag.install(self.directory, retention_seconds=0.15)
        scope = diag.scope_ref("account", "a")
        diag.emit("ingress.received", scope=scope)
        self.assertTrue(rec.sync())
        time.sleep(0.18)
        self.assertEqual([], reader.query(self.directory, scope=scope)["rows"])
        diag.uninstall()
        path = self.directory / DB
        path.write_bytes(b"invalid header with no sqlite contents")
        self.assertEqual("unavailable", reader.query(self.directory)["status"])
        self.assertEqual(b"invalid header with no sqlite contents", path.read_bytes())

    def test_idle_writer_does_not_probe_disk_each_poll(self):
        import shutil

        rec = diag.install(self.directory, interval=0.005)
        self.assertTrue(rec.sync())
        with patch("wxbot_framework.diagnostics.recorder.shutil.disk_usage",
                   wraps=shutil.disk_usage) as usage:
            time.sleep(0.12)
            self.assertLessEqual(usage.call_count, 1)
            diag.emit("ingress.received")
            self.assertTrue(rec.sync())
            self.assertGreater(usage.call_count, 0)
