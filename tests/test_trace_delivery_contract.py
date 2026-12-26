"""The optional witness must never run an extension's code to inspect a submission."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase

from support.recyclable_tempdir import RecyclableTemporaryDirectory
from wxbot_framework import diagnostics as diag
from wxbot_framework.diagnostics.reader import query
from wxbot_framework.messaging.delivery import ServiceFacade
from wxbot_framework.messaging.message import IdentifiedSubmission, VoiceSubmission
from wxbot_framework.messaging.text_receipts import PendingText, TextNotSubmitted


ROOM = "12345@chatroom"


class OpaqueMeta(type):
    def __eq__(cls, other):
        raise AssertionError("class equality is not a receipt")


class Opaque(metaclass=OpaqueMeta):
    @property
    def __class__(self):
        raise AssertionError("only exact runtime types may be inspected")

    def __bool__(self):
        raise AssertionError("diagnostics must not probe truthiness")

    def __getattr__(self, name):
        raise AssertionError("diagnostics must not ask a foreign callback for attributes")


class DeliveryContract(TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[1] / ".runtime" / "tests"
        scratch.mkdir(parents=True, exist_ok=True)
        temp = RecyclableTemporaryDirectory(dir=scratch)
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.service = ServiceFacade(text_delay={"enabled": False})
        self.sent = []

        def backend(*args):
            self.sent.append(args)
            return self.response

        self.service.bind(SimpleNamespace(session_id="isolated", send_text=backend,
                                          send_voice=backend, send_image=backend))

    def enable(self):
        self.recorder = diag.install(self.directory, reserve_bytes=0)
        self.addCleanup(diag.uninstall)
        self.root = diag.new_ref()
        self.enterContext(diag.bound(self.root, scope=diag.scope_ref("wxid_fixture", ROOM)))

    def proofs(self):
        self.assertTrue(self.recorder.sync())
        page = query(self.directory, view="trace", root=self.root)
        return [item["fields"]["status"] for item in page["rows"] if item["kind"] == "delivery.attempt"]

    def test_unrecognized_receipts_are_returned_unchanged_without_running_user_code(self):
        class BoolTrap:
            def __bool__(self):
                raise AssertionError("unexpected truth check")

        class Extension(VoiceSubmission):
            pass

        def send():
            for name, result in (("text", BoolTrap()), ("image", Opaque()), ("voice", Extension())):
                self.response = result
                callbacks = []
                returned = getattr(self.service, "send_" + name)(
                    ROOM, "synthetic", expected_session="isolated", receipt=lambda item: callbacks.append(item))
                self.assertIs(returned, result)
                self.assertEqual(len(callbacks), 1)
                self.assertIs(callbacks[0], result)

        send()
        self.enable()
        send()
        self.assertEqual(len(self.sent), 6)
        self.assertEqual(self.proofs(), ["submit_unknown"] * 3)

    def test_trusted_types_still_require_matching_scalar_fields(self):
        self.enable()
        for obj in (IdentifiedSubmission(Opaque(), "300"), IdentifiedSubmission("text", Opaque()),
                    IdentifiedSubmission("image", "300"),
                    PendingText(ROOM, "synthetic", (), 0, submitted_on_return=Opaque()),
                    True, PendingText(ROOM, "synthetic", (), 0), IdentifiedSubmission("text", "300"),
                    TextNotSubmitted("isolated")):
            self.response = obj
            self.assertIs(self.service.send_text(ROOM, "synthetic"), obj)
        self.response = VoiceSubmission()
        self.service.send_voice(ROOM, "synthetic")
        self.assertEqual(self.proofs(), ["submit_unknown"] * 4 + [
            "backend_submit_only", "confirmation_pending", "server_ack_only",
            "not_submitted", "backend_submit_only"])

    def test_untrusted_callback_or_ledger_ticket_never_interposed(self):
        class Callback(Opaque):
            def __call__(self, value):
                completed.append(value)

        self.enable()
        completed = []
        self.response = True
        self.assertTrue(self.service.send_text(ROOM, "synthetic", receipt=Callback()))
        self.service.outbound = SimpleNamespace(prepare=lambda *args: Opaque(),
            finish=lambda ticket, result, **kwargs: completed.append(result))
        self.assertTrue(self.service.send_text(ROOM, "synthetic"))
        self.assertEqual(completed, [True, True])
        self.assertEqual(len(self.sent), 2)
