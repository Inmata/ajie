"""Synthetic entry/receipt chain. Never loads production config or talks to a backend."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from support.recyclable_tempdir import RecyclableTemporaryDirectory
from wxbot_framework.app.ingress import MessageIngress
from wxbot_framework.messaging.message import IdentifiedSubmission, Message
from wxbot_framework.messaging.delivery import ServiceFacade
from wxbot_framework.plugin_engine.context import PluginContext

ROOM, OTHER = "12345@chatroom", "54321@chatroom"
BOT, HUMAN = "wxid_fixture_robot", "wxid_fixture_author"
NATIVE = "18446744073709551615"
PRIVATE = "synthetic diagnostic payload must not be persisted"


class LocalIngressTests(TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[1] / ".runtime" / "tests"
        scratch.mkdir(parents=True, exist_ok=True)
        temp = RecyclableTemporaryDirectory(dir=scratch)
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        self.members = SimpleNamespace(
            record=Mock(return_value=True), account=BOT, history_enabled=True,
            groups={ROOM, OTHER}, is_admin=lambda value: False,
            profile_queries=SimpleNamespace(prepare=lambda m: m),
        )
        self.captured = []
        self.plugins = SimpleNamespace(capture=lambda m: m, dispatch=self.captured.append)
        self.app = SimpleNamespace(members=self.members, config={"chat_allowlist":[ROOM, OTHER]}, plugins=self.plugins)
        self.backend = Mock(session_id="isolated")
        self.backend.send_text.return_value = True
        self.service = ServiceFacade(text_delay={"enabled": False})
        self.service.bind(self.backend)
        self.context = PluginContext("fixture", {}, self.service, set())

    def message(self, room=ROOM, *, payload=PRIVATE, native=NATIVE):
        return Message(payload, room, sender_id=HUMAN, is_group=True, session_id="isolated",
                       data={"native_message_id": native})

    def enable(self):
        # First assertion below fails on an unchanged entry rather than only on a missing new class.
        self.assertIn("trace_ref", Message.__dataclass_fields__)
        from wxbot_framework import diagnostics as diag
        from wxbot_framework.diagnostics.reader import query
        recorder = diag.install(self.data, build="trace-fixture", reserve_bytes=0)
        self.addCleanup(diag.uninstall)
        return diag, recorder, query

    def test_unclassified_is_outside_message_scope(self):
        _, recorder, query = self.enable()
        self.app.config["chat_allowlist"] = [OTHER]
        MessageIngress(self.app).submit(self.message())
        self.assertFalse(self.captured)
        self.assertTrue(recorder.sync(timeout=3))
        results = query(self.data, view="find", limit=50)
        self.assertNotIn(NATIVE, repr(results))
        self.assertNotIn(ROOM, repr(results))
        self.assertNotIn(PRIVATE, repr(results))
        self.assertNotIn("ingress.received", repr(results))

    def test_same_number_and_words_in_different_rooms_never_share_event(self):
        _, recorder, query = self.enable()
        for room in (ROOM, OTHER):
            MessageIngress(self.app).submit(self.message(room))
        first, second = self.captured
        self.assertNotEqual(first.trace_ref, second.trace_ref)
        self.assertNotEqual(first.trace_scope, second.trace_scope)
        self.assertTrue(first.trace_ref)
        self.assertTrue(recorder.sync(timeout=3))
        values = query(self.data, view="trace", root=first.trace_ref, limit=50)
        self.assertIn("ingress.received", repr(values))
        self.assertNotIn(second.trace_ref, repr(values))
        self.assertNotIn(PRIVATE, repr(values))
        self.assertNotIn(NATIVE, repr(values))

    def test_successful_submission_is_not_receipt_or_delivery(self):
        _, recorder, query = self.enable()
        MessageIngress(self.app).submit(self.message())
        carried, = self.captured
        self.assertTrue(self.context.reply(carried, "isolated test response"))
        self.assertTrue(recorder.sync(timeout=3))
        values = query(self.data, view="trace", root=carried.trace_ref, limit=50)
        self.assertIn("delivery.attempt", repr(values))
        self.assertIn("backend_submit_only", repr(values))
        self.assertNotIn("server_ack_only", repr(values))
        self.assertNotIn("isolated test response", repr(values))
        self.assertEqual(self.backend.send_text.call_count, 1)

    def test_wechat_number_from_backend_still_not_independent_echo(self):
        _, recorder, query = self.enable()
        self.backend.send_text.return_value = IdentifiedSubmission("text", NATIVE)
        MessageIngress(self.app).submit(self.message(native=""))
        carried, = self.captured
        self.assertTrue(self.context.reply(carried, "isolated payload"))
        self.assertTrue(recorder.sync(timeout=3))
        values = query(self.data, view="trace", root=carried.trace_ref, limit=50)
        self.assertIn("server_ack_only", repr(values))
        self.assertNotIn("independent_echo", repr(values))
        self.assertNotIn(NATIVE, repr(values))



    def test_native_voice_executor_and_ingress_share_one_trace(self):
        # Parse a constructed native structure; no injection, process IO, or external service.
        from test_image_native import native_imports
        native_imports()
        from filehelper_service import ReceivedMediaMessageV5
        from text_service import NativeTextService
        from wxbot_framework.integrations.wechat import NativeFileHelperBackend

        diag, recorder, query = self.enable()
        transcribed = []
        def transcribe(payload, metadata):
            transcribed.append((bytes(payload), diag.current_root()))
            return PRIVATE
        raw = NativeTextService(pid=123, voice_rooms=(ROOM,), trace_rooms=(ROOM,),
                                transcriber=SimpleNamespace(transcribe=transcribe))
        raw.router.set_account(BOT)
        raw.start = lambda: True
        backend = NativeFileHelperBackend.__new__(NativeFileHelperBackend)
        backend.raw, backend.session_id = raw, "isolated"
        backend.start(MessageIngress(self.app).submit)
        with ThreadPoolExecutor(max_workers=1) as worker:
            raw._voice_worker = worker
            packet = ReceivedMediaMessageV5(type=34, sender=ROOM.encode(), receiver=BOT.encode(),
                text=(HUMAN + ":\nsynthetic metadata").encode(), sequence=7, native_message_id=7, payload_size=2)
            packet.payload[0:2] = (1, 2)
            self.assertIsNone(raw._map_message(packet))
        self.assertEqual(len(self.captured), 1)
        received, = self.captured
        self.assertEqual(transcribed, [(b"\x01\x02", received.trace_ref)])
        self.assertTrue(recorder.sync(timeout=3))
        details = repr(query(self.data, view="trace", root=received.trace_ref, limit=50))
        self.assertIn("ingress.bridge_media", details)
        self.assertIn("transcript_ready", details)
        self.assertIn("ingress.received", details)
        self.assertNotIn(PRIVATE, details)


    def test_unauthorized_nested_offer_is_not_attributed_to_authorized_case(self):
        diag, recorder, query = self.enable()
        MessageIngress(self.app).submit(self.message())
        authorized, = self.captured
        self.app.config["chat_allowlist"] = [ROOM]
        with diag.bound(authorized.trace_ref, scope=authorized.trace_scope):
            MessageIngress(self.app).submit(self.message(OTHER))
            self.assertEqual(diag.current_scope(), authorized.trace_scope)
        self.assertTrue(recorder.sync(timeout=3))
        values = query(self.data, view="trace", root=authorized.trace_ref, limit=50)
        self.assertNotIn("not_allowed", repr(values))
        self.assertEqual(len(self.captured), 1)

class ReceiptConflictEvidenceTests(TestCase):
    def run_claims(self, amount):
        import test_outbound_confirmation_ledger as fixture
        from wxbot_framework import diagnostics as diag
        from wxbot_framework.diagnostics.reader import query

        scenario = fixture.Scenarios()
        scenario.setUp()
        self.addCleanup(scenario.doCleanups)
        directory = scenario.base / "diagnostic"
        recorder = diag.install(directory, reserve_bytes=0)
        self.addCleanup(diag.uninstall)
        scope = diag.scope_ref(fixture.A, fixture.R)
        scenario.backend.send_text.return_value = IdentifiedSubmission("text", fixture.N)
        roots = []
        for ordinal in range(amount):
            draft = f"synthetic send claim {ordinal}"
            root = diag.new_ref()
            roots.append(root)
            with diag.bound(root, scope=scope):
                self.assertTrue(scenario.ctx.send_text(fixture.R, draft))
        scenario.group("isolated self echo", sender=fixture.A, n=fixture.N)
        self.assertTrue(recorder.sync(timeout=3))
        self.assertEqual([row[1] for row in scenario.attempts()], ["conflict"] * amount)
        self.assertEqual(scenario.backend.send_text.call_count, amount)
        observed = query(directory, view="find", scope=scope, native_number=fixture.N, limit=100)
        self.assertNotIn("synthetic send claim", repr(observed))
        self.assertNotIn(fixture.N, repr(observed))
        links = [r for r in observed["rows"] if r["kind"] == "delivery.link"]
        cluster = [r for r in observed["rows"] if r["kind"] == "delivery.link_set"]
        return query, directory, scope, roots, links, cluster

    def test_all_three_claims_get_separate_conflict_rows(self):
        query, directory, scope, roots, links, cluster = self.run_claims(3)
        for root in roots:
            chain = query(directory, view="trace", scope=scope, root=root)
            attempt, = [r for r in chain["rows"] if r["kind"] == "delivery.attempt"]
            self.assertEqual(attempt["fields"]["status"], "server_ack_only")
            terminal = [r for r in links if r["subject"] == attempt["subject"]]
            self.assertTrue(terminal)
            self.assertEqual({r["fields"]["status"] for r in terminal}, {"conflict"})
        self.assertTrue(cluster)
        total = cluster[-1]
        self.assertEqual((total["fields"]["count"], total["fields"]["selected"], total["fields"]["queued"],
                          total["fields"]["truncated"]), (3, 3, 3, False))

    def test_pathological_claim_fanout_has_explicit_summary_reachable_from_last(self):
        query, directory, scope, roots, links, cluster = self.run_claims(10)
        self.assertEqual(len({r["subject"] for r in links}), 8)
        last = query(directory, view="trace", scope=scope, root=roots[-1])
        attempt, = [r for r in last["rows"] if r["kind"] == "delivery.attempt"]
        bridge = query(directory, view="impact", scope=scope, subject=attempt["fields"]["native_ref"])
        cluster_row = [r for r in bridge["rows"] if r["kind"] == "delivery.link_set"][-1]
        self.assertEqual((cluster_row["fields"]["count"], cluster_row["fields"]["selected"], cluster_row["fields"]["queued"],
                          cluster_row["fields"]["truncated"]), (10, 8, 8, True))
        self.assertEqual(cluster[-1]["event_id"], cluster_row["event_id"])
        self.assertEqual(bridge["status"], "partial")
        self.assertIn(cluster_row["event_id"], bridge["coverage_limits"])
