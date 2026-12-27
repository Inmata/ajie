"""Background root evidence with a real local business transaction."""
from unittest import TestCase
from unittest.mock import Mock, patch
import sqlite3
import json
from time import monotonic, sleep

import test_learning_batch as batch_tests
from wxbot_framework import diagnostics as diag
from wxbot_framework.diagnostics.reader import query
from wxbot_framework.memory.worker import MemoryWorker


ROOM = batch_tests.ROOM


class BackgroundEvidenceTests(TestCase):
    def setUp(self):
        self.business = batch_tests.BatchAtomicityTests(methodName="test_generation_change_discards_the_whole_batch")
        self.business.setUp()
        self.addCleanup(self.business.tearDown)
        self.directory = self.business.root / "trace"
        self.trace = diag.install(self.directory, reserve_bytes=0, build="fixture")
        self.addCleanup(diag.uninstall)
        self.knowledge = self.business.kb()
        source = self.business.record("我喜欢吉他")
        self.extractor = Mock(complete_json=Mock(return_value={"entities": [], "memories": [
            {"subject_type": "speaker", "subject": "P1", "key": "爱好", "kind": "本人陈述",
             "content": "喜欢吉他", "message_ids": [source], "receipts": ["我喜欢吉他"], "tags": []},
        ]}))
        self.worker = MemoryWorker(self.knowledge, self.extractor)

    def data(self):
        self.assertTrue(self.trace.sync(timeout=3))
        return repr(query(self.directory, view="find", limit=50))

    def test_real_worker_commit_preserves_batch_separate_from_consumption(self):
        self.worker.process(ROOM, self.knowledge.learning.batch(ROOM))
        self.assertTrue(self.knowledge.search(ROOM, "吉他"))
        data = self.data()
        self.assertIn("learning.batch", data)
        self.assertIn("learning.commit", data)
        self.assertIn("committed", data)
        self.assertNotIn("喜欢吉他", data)

    def test_failed_commit_never_claims_write(self):
        with patch.object(self.knowledge, "put", side_effect=sqlite3.OperationalError("fixture")):
            with self.assertRaises(sqlite3.OperationalError):
                self.worker.process(ROOM, self.knowledge.learning.batch(ROOM))
        self.assertFalse(self.knowledge.search(ROOM, "吉他"))
        data = self.data()
        self.assertIn("learning.batch", data)
        self.assertIn("failed", data)
        self.assertNotIn("'status': 'committed'", data)



    def test_proactive_planner_keeps_unrounded_comparison_and_candidate(self):
        from wxbot_framework.conversation.planner import JevSpeakPlanner, WAIT
        from test_proactive_chat import context, fake_jev

        room = diag.scope_ref(self.business.store.account, ROOM)
        root = diag.new_ref()
        probability = .349999
        with diag.bound(root, scope=room):
            chosen = JevSpeakPlanner(fake_jev(reply_called=probability, silent_irrelevant=1-probability)).decide(
                context(streak=1))
        self.assertEqual(chosen.type, WAIT)
        self.assertTrue(self.trace.sync(timeout=3))
        rows = query(self.directory, root=root, view="trace", limit=50)["rows"]
        vote = next(row for row in rows if row["kind"] == "background.proactive")
        self.assertEqual(vote["fields"]["threshold"], .35)
        self.assertEqual(vote["fields"]["probability"], probability)
        self.assertEqual(vote["fields"]["action"], "wait")
        self.assertTrue(any(row["kind"] == "background.proactive.candidate"
                            and row["fields"]["choice"] == "reply_called" for row in rows))


    def test_context_reset_revokes_old_scope_and_accepts_new_epoch(self):
        # Real business reset and real policy metadata, using only the synthetic fixture.
        diag.uninstall()
        path = self.business.root / "bot_config.json"
        path.write_text(json.dumps({"wechat_account": self.business.store.account,
                                    "members_config_file": self.business.path.name,
                                    "chat_allowlist": [ROOM]}), encoding="utf-8")
        directory = self.business.root / ".runtime" / "local-trace"
        recorder = diag.install(directory, policy_file=path, reserve_bytes=0)
        old = diag.scope_ref(self.business.store.account, ROOM)
        self.assertIsNotNone(old)
        root = diag.new_ref()
        diag.emit("learning.batch", root=root, scope=old, stage="batch", status="started")
        self.assertTrue(recorder.sync(timeout=3))
        self.business.store.reset_context(ROOM)
        end = monotonic() + 3
        new = None
        while monotonic() < end:
            new = diag.scope_ref(self.business.store.account, ROOM)
            if new and new != old:
                break
            sleep(.02)
        self.assertIsNotNone(new)
        self.assertNotEqual(new, old)
        self.assertIsNone(diag.emit("learning.batch", root=root, scope=old, stage="batch", status="returned"))
        updated = diag.new_ref()
        diag.emit("learning.batch", root=updated, scope=new, stage="batch", status="started")
        self.assertTrue(recorder.sync(timeout=3))
        self.assertEqual(query(directory, view="trace", scope=old, root=root, policy_file=path)["rows"], [])
        self.assertEqual(len(query(directory, view="trace", scope=new, root=updated, policy_file=path)["rows"]), 1)

    def test_learning_commit_count_is_not_capped_by_retained_detail(self):
        source = self.knowledge.learning.batch(ROOM)[0]["id"]
        snapshot = self.knowledge.learning.snapshot(ROOM)
        items = [self.business.item(self.knowledge, source, slot=f"fixture_{i}") for i in range(21)]
        scope = diag.scope_ref(self.business.store.account, ROOM)
        root = diag.new_ref()
        with diag.bound(root, scope=scope):
            self.assertTrue(self.knowledge.learning.commit(snapshot, items=items, cursor=source))
        self.assertEqual(self.business.counts(self.knowledge), (21, 21))
        self.assertTrue(self.trace.sync(timeout=3))
        page = query(self.directory, scope=scope, root=root, view="trace", limit=50)
        events = page["rows"]
        commit, = [e for e in events if e["kind"] == "learning.commit"]
        self.assertEqual(page["status"], "partial")
        self.assertIn(commit["event_id"], page["coverage_limits"])
        f = commit["fields"]
        self.assertEqual((f["status"], f["total"], f["count"], f["selected"], f["queued"],
                          f["truncated"]), ("committed", 21, 21, 20, 20, True))
        self.assertEqual(sum(e["kind"] == "learning.commit.item" for e in events), 20)

    def test_optional_diagnostics_accept_the_business_iterable_without_altering_transaction(self):
        source = self.knowledge.learning.batch(ROOM)[0]["id"]
        snapshot = self.knowledge.learning.snapshot(ROOM)
        scope = diag.scope_ref(self.business.store.account, ROOM)
        with diag.bound(diag.new_ref(), scope=scope):
            self.assertTrue(self.knowledge.learning.commit(snapshot,
                items=iter([self.business.item(self.knowledge, source)]), cursor=source))
        self.assertEqual(self.business.counts(self.knowledge), (1, 1))

    def test_repeated_learning_no_op_is_not_a_new_write(self):
        source = self.knowledge.learning.batch(ROOM)[0]["id"]
        snapshot = self.knowledge.learning.snapshot(ROOM)
        item = self.business.item(self.knowledge, source)
        first, second = diag.new_ref(), diag.new_ref()
        scope = diag.scope_ref(self.business.store.account, ROOM)
        for root in first, second:
            with diag.bound(root, scope=scope):
                self.assertTrue(self.knowledge.learning.commit(snapshot, items=[item], cursor=source))
        self.assertTrue(self.trace.sync(timeout=3))
        for root, mutation in ((first, 1), (second, 0)):
            page = query(self.directory, scope=scope, root=root, view="trace", limit=50)
            commit, = [r["fields"] for r in page["rows"] if r["kind"] == "learning.commit"]
            self.assertEqual((commit["total"], commit["returned"], commit["count"]), (1, 1, mutation))

    def test_real_dialogue_reports_memory_revision_it_rendered_not_later_value(self):
        from test_mention_chat import DialoguePayloadTests
        from wxbot_framework.conversation.dialogue import Dialogue
        source = self.knowledge.learning.batch(ROOM)[0]["id"]
        learning, answer = diag.new_ref(), diag.new_ref()
        scope = diag.scope_ref(self.business.store.account, ROOM)
        with diag.bound(learning, scope=scope):
            self.assertTrue(self.knowledge.learning.commit(self.knowledge.learning.snapshot(ROOM),
                items=[self.business.item(self.knowledge, source)], cursor=source))
        row, = self.knowledge.search(ROOM, "吉他")

        def complete(_system, prompt, **options):
            self.assertIn("喜欢吉他", prompt)
            with self.knowledge.database.transaction() as db:
                db.execute("UPDATE knowledge_items SET revision=revision+1,content=? WHERE id=?",
                           ("after render synthetic value", row["id"]))
            return "当然可以"
        writer = Mock(complete_text=Mock(side_effect=complete))
        with diag.bound(answer, scope=scope):
            self.assertEqual(Dialogue(writer).reply(DialoguePayloadTests().snapshot(), knowledge=[row]), "当然可以")
        self.assertTrue(self.trace.sync(timeout=3))
        changed = self.knowledge.connection().execute("SELECT revision FROM knowledge_items WHERE id=?",
                                                       (row["id"],)).fetchone()[0]
        self.assertEqual(changed, row["revision"] + 1)
        out = query(self.directory, scope=scope, root=answer, view="trace", limit=50)["rows"]
        used, = [e for e in out if e["kind"] == "writer.memory_item"]
        self.assertEqual(used["fields"]["revision"], row["revision"])
        self.assertNotIn("喜欢吉他", repr(out))
        chain = query(self.directory, scope=scope, view="impact", subject=used["subject"])["rows"]
        self.assertEqual({e["kind"] for e in chain}, {"learning.commit.item", "writer.memory_item"})
        self.assertEqual(next(e for e in chain if e["kind"] == "writer.memory_item")["relation"], "consumed")
