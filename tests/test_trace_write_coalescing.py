"""Bounded isolated writer probes. No global reader slots or production data."""
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from wxbot_framework import diagnostics as diag
from wxbot_framework.diagnostics.recorder import DB
from wxbot_framework.diagnostics.store import Store


class CoalescingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.addCleanup(diag.uninstall)

    def test_healthy_idle_has_no_writes_but_retention_and_coverage_still_advance(self):
        with patch("wxbot_framework.diagnostics.recorder.Recorder._write"):
            rec = diag.install(self.directory)
            self.assertIsNotNone(diag.emit("ingress.received"))
            with closing(Store(rec)) as store:
                db = store.db
                store.commit(rec._take(), set(), False)
                pending = rec._take()
                changes = db.total_changes
                store.commit(pending, set(), False)
                self.assertEqual(db.total_changes, changes)
                with db:
                    db.execute("UPDATE events SET expires_ns=0")
                store.commit(pending, set(), False)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone(), (0,))
                self.assertEqual(db.execute("SELECT pruned, committed FROM runs").fetchone(), (1, 1))
                # 看板按时间窗标记缺失，裁剪后的空闲轮次也需要刷新时间。
                changes = db.total_changes
                store.commit(pending, set(), False)
                self.assertGreater(db.total_changes, changes)
                store.commit(pending, set(), True)
                self.assertEqual(db.execute("SELECT closed FROM runs").fetchone(), (1,))

    def test_clean_shutdown_without_new_events_still_closes_run(self):
        rec = diag.install(self.directory)
        self.assertTrue(rec.sync())
        diag.uninstall()
        with closing(sqlite3.connect(self.directory / DB)) as db:
            self.assertEqual(db.execute("SELECT closed, committed FROM runs").fetchall(), [(1, 0)])

    def test_oldest_event_bounds_wait_and_urgent_transitions_bypass_it(self):
        with patch("wxbot_framework.diagnostics.recorder.Recorder._write"):
            rec = diag.install(self.directory)
            scope = diag.scope_ref("synthetic", "room")
            diag.emit("ingress.received", scope=scope)
            oldest = rec._queue[0][3]
            self.assertGreater(rec._coalesce_delay_ns(oldest), 0)
            self.assertLessEqual(rec._coalesce_delay_ns(oldest), 40_000_000)
            self.assertEqual(0, rec._coalesce_delay_ns(oldest + 40_000_000))
            # Advancing the newest arrival does not extend the deadline.
            diag.emit("ingress.received", scope=scope)
            self.assertEqual(0, rec._coalesce_delay_ns(oldest + 40_000_000))
            diag.revoke(scope)
            self.assertEqual(0, rec._coalesce_delay_ns(oldest))

    def test_shutdown_and_fault_cover_force_a_batch_without_filling_it(self):
        with patch("wxbot_framework.diagnostics.recorder.Recorder._write"):
            rec = diag.install(self.directory)
            diag.emit("ingress.received")
            oldest = rec._queue[0][3]
            rec.coverage_unknown = True
            self.assertEqual(0, rec._coalesce_delay_ns(oldest))
            rec._dirty = True
            rec._stopping = True
            self.assertEqual(0, rec._coalesce_delay_ns(oldest))

    def test_backlog_drains_in_bounded_large_transactions(self):
        from wxbot_framework.diagnostics import recorder
        from shutil import disk_usage

        capacity = 1024
        arrived, release = threading.Event(), threading.Event()
        hold = False
        transactions = []
        store_commit = Store.commit

        def disk(path):
            if hold and not release.is_set():
                arrived.set()
                release.wait(2)
            return disk_usage(path)

        def count(store, pending, retired, final):
            if pending[0]:
                transactions.append(len(pending[0]))
            store_commit(store, pending, retired, final)

        with patch.object(recorder.shutil, "disk_usage", disk), patch.object(Store, "commit", count):
            rec = diag.install(self.directory, capacity=capacity, interval=0.005, reserve_bytes=0)
            self.assertTrue(rec.sync())
            hold = True
            scope = diag.scope_ref("synthetic", "room")
            try:
                self.assertIsNotNone(diag.emit("ingress.received", scope=scope, count=0))
                self.assertTrue(arrived.wait(1))
                for index in range(1, 512):
                    self.assertIsNotNone(diag.emit("ingress.received", scope=scope, count=index))
            finally:
                release.set()
            self.assertTrue(rec.sync())
        diag.uninstall()
        self.assertEqual([128] * 4, transactions)
        with closing(sqlite3.connect(self.directory / DB)) as db:
            rows = db.execute("SELECT seq FROM events WHERE scope=? ORDER BY position", (scope,)).fetchall()
            self.assertEqual(list(range(1, 513)), [row[0] for row in rows])
            self.assertEqual((512, 512, 0), db.execute(
                "SELECT allocated,committed,coverage_unknown FROM runs").fetchone())

    def test_small_store_reuses_old_materialization_bound(self):
        with patch("wxbot_framework.diagnostics.recorder.Recorder._write"):
            rec = diag.install(self.directory, max_bytes=524288, reserve_bytes=0)
            for i in range(100):
                self.assertIsNotNone(diag.emit("ingress.received", count=i))
            self.assertLessEqual(len(rec._take()[0]), 64)

    def test_append_between_slices_preserves_watermarks_and_retirement(self):
        class Interleave:
            """Run one real producer callback after slice one releases its lock."""

            def __init__(self, callback):
                self.lock = threading.Lock()
                self.callback = callback

            def acquire(self, *args):
                return self.lock.acquire(*args)

            def release(self):
                self.lock.release()

            def __enter__(self):
                self.acquire()
                return self

            def __exit__(self, *_):
                self.release()
                if self.callback:
                    callback, self.callback = self.callback, None
                    thread = threading.Thread(target=callback)
                    thread.start()
                    thread.join(1)

        with patch("wxbot_framework.diagnostics.recorder.Recorder._write"):
            rec = diag.install(self.directory)
            dropped_scope = diag.scope_ref("synthetic", "disallow-after")
            retained_scope = diag.scope_ref("synthetic", "continue")
            for _ in range(129):
                self.assertIsNotNone(diag.emit("ingress.received", scope=dropped_scope))

            appended = []

            def interleave():
                diag.revoke(dropped_scope)
                appended.append(diag.emit("delivery.observation", scope=dropped_scope))
                appended.append(diag.emit("ingress.received", scope=retained_scope))

            rec._slot = Interleave(interleave)
            pending = rec._take()
            self.assertEqual(2, len(appended))
            self.assertIsNone(appended[0])
            self.assertIsNotNone(appended[1])
            self.assertEqual((128, 130), pending[1:3])
            self.assertEqual(list(range(1, 129)), [row[0] for row in pending[0]])
            remaining = rec._take()
            self.assertEqual((130, 130), remaining[1:3])
            self.assertEqual([129, 130], [row[0] for row in remaining[0]])
            self.assertEqual(0, rec._coalesce_delay_ns(pending[0][0][3]))
            store = Store(rec)
            try:
                store.commit(pending, rec.revoked.copy(), False)
                rec._erased = len(rec.revoked)
                store.commit(remaining, rec.revoked.copy(), True)
            finally:
                store.close()
            with closing(sqlite3.connect(self.directory / DB)) as db:
                self.assertEqual([(130, appended[1])], db.execute(
                    "SELECT seq,event_id FROM events").fetchall())
                self.assertEqual([(dropped_scope,)], db.execute("SELECT scope FROM retired").fetchall())

    def test_small_queue_pressure_does_not_use_fill_latency_budget(self):
        with patch("wxbot_framework.diagnostics.recorder.Recorder._write"):
            rec = diag.install(self.directory, capacity=4)
            scope = diag.scope_ref("fixture", "room")
            self.assertIsNotNone(diag.emit("status.candidate", scope=scope))
            oldest = rec._queue[0][3]
            self.assertGreater(rec._coalesce_delay_ns(oldest), 0)
            self.assertIsNotNone(diag.emit("status.candidate", scope=scope))
            self.assertEqual(0, rec._coalesce_delay_ns(oldest))
            # The reserve remains source policy, never a coalescing admission change.
            self.assertIsNotNone(diag.emit("status.candidate", scope=scope))
            self.assertIsNone(diag.emit("status.candidate", scope=scope))
            self.assertIsNotNone(diag.emit("ingress.received", scope=scope))
            self.assertIsNone(diag.emit("ingress.received", scope=scope))
            reasons = {key[2] for key in rec._gaps}
            self.assertEqual({"detail_full", "queue_full"}, reasons)

    def test_sqlite_full_rollback_splits_once_without_replay_or_premature_close(self):
        from shutil import disk_usage
        from wxbot_framework.diagnostics import recorder

        started, release = threading.Event(), threading.Event()
        hold = False
        attempts = []
        faults = []
        original = Store.commit
        revoked = None

        def disk(path):
            if hold and not release.is_set():
                started.set()
                release.wait(2)
            return disk_usage(path)

        def commit(store, pending, retired, final):
            batch, through, allocated, _ = pending
            if batch:
                attempts.append((len(batch), through, allocated, final, revoked in retired))
            if len(batch) > 64:
                # Write a real row inside the transaction, then exhaust the
                # real SQLite page limit. It must roll back that first row.
                seq, event, utc, tick, kind, root, parent, subject, scope, _ = batch[0]
                db = store.db
                pages = db.execute("PRAGMA page_count").fetchone()[0]
                try:
                    with db:
                        db.execute("INSERT INTO events(run,seq,event_id,occurred_ns,monotonic_ns,"
                                   "kind,root,parent,subject,scope,fields,collected_ns,expires_ns)"
                                   "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                   (store.owner.run, seq, event, utc, tick, kind, root, parent,
                                    subject, scope, "{}", utc, utc + store.owner.retention_ns))
                        db.execute(f"PRAGMA max_page_count={pages + 2}")
                        db.execute("CREATE TABLE force_full(blob BLOB)")
                        db.execute("INSERT INTO force_full VALUES(zeroblob(2097152))")
                except sqlite3.Error as exc:
                    faults.append(exc.sqlite_errorcode)
                    raise
                finally:
                    db.execute(f"PRAGMA max_page_count={store.pages}")
                raise AssertionError("SQLite did not reject oversized transaction")
            original(store, pending, retired, final)
            if through == 64:
                diag.revoke(revoked)

        with patch.object(recorder.shutil, "disk_usage", disk), patch.object(Store, "commit", commit):
            rec = diag.install(self.directory, capacity=1024, interval=0.005, reserve_bytes=0)
            self.assertTrue(rec.sync())
            keep = diag.scope_ref("fixture", "keep")
            revoked = diag.scope_ref("fixture", "withdraw")
            hold = True
            try:
                self.assertIsNotNone(diag.emit("ingress.received", scope=keep))
                self.assertTrue(started.wait(1))
                for index in range(1, 128):
                    scope = revoked if index in (40, 110) else keep
                    self.assertIsNotNone(diag.emit("ingress.received", scope=scope))
                rec.close(timeout=0)
            finally:
                release.set()
            rec.close()
            self.assertFalse(rec._thread.is_alive())
        self.assertEqual([sqlite3.SQLITE_FULL], faults)
        self.assertEqual([(128, 128, 128, True, False),
                          (64, 64, 128, False, False),
                          (64, 128, 128, True, True)], attempts)
        with closing(sqlite3.connect(self.directory / DB)) as db:
            rows = db.execute("SELECT seq FROM events ORDER BY position").fetchall()
            self.assertEqual([n for n in range(1, 129) if n not in (41, 111)],
                             [row[0] for row in rows])
            self.assertEqual((128, 128, 1), db.execute(
                "SELECT allocated,committed,closed FROM runs").fetchone())
            self.assertEqual(0, db.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE name='force_full'").fetchone()[0])

    def test_shutdown_does_not_seal_an_admitted_producer_outside_snapshot(self):
        snapshot, resume_writer = threading.Event(), threading.Event()
        checked_active, resume_producer = threading.Event(), threading.Event()
        final_before_publish = threading.Event()
        writer_reached_boundary = threading.Event()
        admitted = []
        from wxbot_framework.diagnostics.recorder import Recorder

        take, commit = Recorder._take, Store.commit

        class GateAtAdmission(set):
            def __contains__(self, scope):
                if threading.current_thread() is producer:
                    checked_active.set()
                    resume_producer.wait(2)
                return super().__contains__(scope)

        class ProbeSlot:
            def __init__(self, original):
                self.original = original

            def acquire(self, *args):
                return self.original.acquire(*args)

            def release(self):
                self.original.release()

            def __enter__(self):
                if snapshot.is_set() and checked_active.is_set() and rec._stopping:
                    # Positive boundary on the fixed path: writer is about to
                    # wait for the in-flight producer, not attempting a commit.
                    writer_reached_boundary.set()
                self.acquire()
                return self

            def __exit__(self, *_):
                self.release()

        def pause_after_snapshot(rec):
            pending = take(rec)
            if pending[1] == 1 and not snapshot.is_set():
                snapshot.set()
                resume_writer.wait(2)
            return pending

        def observe(store, pending, retired, final):
            if final and not resume_producer.is_set():
                final_before_publish.set()
                writer_reached_boundary.set()
            return commit(store, pending, retired, final)

        with patch.object(Recorder, "_take", pause_after_snapshot), patch.object(Store, "commit", observe):
            rec = diag.install(self.directory, interval=0.005, reserve_bytes=0)
            self.assertTrue(rec.sync())
            rec.revoked = GateAtAdmission()
            rec._slot = ProbeSlot(rec._slot)
            producer = threading.Thread(target=lambda: admitted.append(diag.emit("ingress.received", count=2)))
            self.assertIsNotNone(diag.emit("ingress.received", count=1))
            self.assertTrue(snapshot.wait(1))
            producer.start()
            try:
                self.assertTrue(checked_active.wait(1))
                rec.close(timeout=0)
                resume_writer.set()
                self.assertTrue(writer_reached_boundary.wait(1))
                self.assertFalse(final_before_publish.is_set())
            finally:
                resume_writer.set()
                resume_producer.set()
                producer.join(1)
                rec.close()
        self.assertEqual(1, len(admitted))
        self.assertIsNotNone(admitted[0])
        with closing(sqlite3.connect(self.directory / DB)) as db:
            self.assertEqual([(1,), (2,)], db.execute("SELECT seq FROM events ORDER BY position").fetchall())
            self.assertEqual((2, 2, 1), db.execute("SELECT allocated,committed,closed FROM runs").fetchone())
