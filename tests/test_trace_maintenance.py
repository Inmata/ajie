"""Management privacy and final return proof through the real ingress and router."""
from contextlib import contextmanager
import json
import time
from pathlib import Path
import subprocess
import sys
from queue import Queue
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from wxbot_framework import diagnostics as diag
from wxbot_framework.app.ingress import MessageIngress
from wxbot_framework.app.maintenance import MaintenanceRouter
from wxbot_framework.diagnostics import policy, reader
from wxbot_framework.diagnostics.reader import query
from wxbot_framework.messaging.message import Message
from wxbot_framework.messaging.delivery import ServiceFacade


OWNER = "wxid_owner_fixture"
ACCOUNT = "wxid_bot_fixture"
PRIVATE_TEXT = "synthetic-detail-not-stored"


class ManagementTraceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(diag.uninstall)
        base = Path(tmp.name)
        self.policy = base / "bot_config.json"
        self.members_path = base / "members.json"
        self.policy.write_text(json.dumps({"wechat_account": ACCOUNT, "members_config_file": "members.json"}))
        self.members_path.write_text(json.dumps({"groups": {}, "owner_wxid": OWNER}))
        self.directory = base / ".runtime" / "local-trace"
        self.rec = diag.install(self.directory, reserve_bytes=0, policy_file=self.policy)
        self.assertTrue(self.rec.active)
        self.members = SimpleNamespace(account=ACCOUNT, is_admin=lambda wxid: wxid == OWNER)
        self.backend = SimpleNamespace(session_id="fixture_session", send_text=Mock(return_value=True))
        self.facade = ServiceFacade(text_delay={"min_seconds": 0, "max_seconds": 0})
        self.facade.bind(self.backend)
        self.execute = Mock(return_value=PRIVATE_TEXT)
        service = SimpleNamespace(members=self.members,
                                  knowledge=SimpleNamespace(require_editor=self.require_editor),
                                  execute=self.execute)
        self.router = MaintenanceRouter(service, self.facade)
        self.ingress = MessageIngress(SimpleNamespace(config={"chat_allowlist": ["known@chatroom"]},
                                                     members=self.members, maintenance_router=self.router))

    def require_editor(self, actor):
        if actor != OWNER:
            from wxbot_framework.conversation.members import MemberError
            raise MemberError("not the test owner")

    def submit(self, text, *, actor=OWNER, session="fixture_session", **flags):
        self.ingress.submit(Message(text, actor, sender_id=actor, is_group=False,
                                    session_id=session, **flags))

    def process_one(self):
        self.router.process(self.router.queue.get_nowait())

    def management(self, **options):
        self.assertTrue(self.rec.sync())
        return query(self.directory, policy_file=self.policy, management=True, **options)

    def test_recorded_chain_on_isolated_store(self):
        directory = self.directory.parent / "isolated"
        self.rec = diag.install(directory, reserve_bytes=0)
        self.submit("/管理 帮助")
        self.process_one()
        self.assertTrue(self.rec.sync())
        page = query(directory)
        self.assertEqual("ok", page["status"], page)
        rows = page["rows"]
        self.assertEqual(1, len({row["root"] for row in rows}), rows)
        self.assertIn("management.send", {row["kind"] for row in rows})

    def test_authorized_command_has_one_opaque_root_and_submit_not_receipt(self):
        self.submit("/管理 帮助")
        self.process_one()
        self.backend.send_text.assert_called_once_with(OWNER, PRIVATE_TEXT)
        page = self.management()
        rows = page["rows"]
        self.assertEqual("ok", page["status"])
        self.assertEqual(1, len({row["root"] for row in rows}), rows)
        self.assertEqual(
            [("ingress.decision", "maintenance_private"), ("management.queue", "enqueued"),
             ("management.command", "allowed"), ("management.command", "returned"),
             ("management.send", "backend_submit_only")],
            [(row["kind"], row["fields"].get("status", row["fields"].get("reason"))) for row in rows],
        )
        root = rows[0]["root"]
        self.assertEqual(rows, self.management(view="trace", root=root)["rows"])
        self.assertEqual("invalid", self.management(scope=diag.new_ref())["status"])
        diag.uninstall()
        command = subprocess.run([sys.executable, "-B", "-m", "tools.trace_query", str(self.directory),
                                  "trace", "--root", root, "--management", "--policy-file", str(self.policy)],
                                 capture_output=True, text=True, timeout=4, check=True)
        archived = json.loads(command.stdout)
        self.assertEqual("ok", archived["status"])
        self.assertEqual(rows, archived["rows"])
        self.assertEqual("forbidden", query(self.directory, view="trace", root=root, policy_file=self.policy)["status"])
        self.assertEqual("forbidden", query(self.directory, management=True)["status"])
        raw = json.dumps(page, ensure_ascii=False)
        for value in (OWNER, ACCOUNT, PRIVATE_TEXT, "帮助", "fixture_session"):
            self.assertNotIn(value, raw)

    def test_archived_management_uses_the_same_read_budget_and_rechecks_authority(self):
        self.submit("/管理 帮助")
        self.process_one()
        events = self.management()["rows"]
        diag.uninstall()
        original = reader.diagnostic_reader

        @contextmanager
        def cold_open(path):
            with original(path) as db:
                time.sleep(0.032)
                yield db

        with patch.object(reader, "diagnostic_reader", cold_open):
            result = query(self.directory, policy_file=self.policy, management=True,
                           view="trace", root=events[0]["root"], budget=0.4)
        self.assertEqual("ok", result["status"])
        self.assertEqual(events, result["rows"])

    def test_an_ordinary_private_message_and_untrusted_return_do_not_claim_sends(self):
        self.submit("普通聊天")
        self.submit("/管理 帮助", actor="wxid_other_fixture")
        # Null scope and a station name alone are not proof of this route.
        diag.emit("management.queue", status="enqueued", is_group=False)
        diag.emit("management.command", stage="execute", status="returned", is_group=True)
        self.assertIsNone(diag.emit("delivery.attempt", status="backend_submit_only"))
        self.submit("/管理 帮助", is_self=True)
        self.submit("/管理 帮助", session="stale_fixture_session")
        self.process_one()
        self.backend.send_text.assert_not_called()
        self.assertEqual([], [row for row in self.management()["rows"] if row["kind"] == "management.send"])
        self.backend.send_text.return_value = None
        self.submit("/管理 帮助")
        self.process_one()
        self.assertEqual(["submit_unknown"], [row["fields"]["status"] for row in self.management()["rows"]
                                              if row["kind"] == "management.send"])
        self.assertEqual(2, len({row["root"] for row in self.management()["rows"]}))

    def test_full_queue_and_current_configuration_are_checked(self):
        self.router.queue = Queue(maxsize=1)
        self.submit("/管理 帮助")
        self.submit("/管理 帮助")
        rows = self.management()["rows"]
        refused = next(row for row in rows if row["fields"].get("status") == "queue_full")
        self.assertEqual(["ingress.decision", "management.queue"],
                         [row["kind"] for row in rows if row["root"] == refused["root"]])
        self.backend.send_text.assert_not_called()
        self.members_path.write_text(json.dumps({"groups": {}}))
        page = self.management(view="trace", root=refused["root"])
        self.assertEqual("forbidden", page["status"])
        self.assertEqual([], page["rows"])

    def test_failed_facade_is_not_proof_of_no_submit(self):
        self.backend.send_text.side_effect = RuntimeError("private-error-not-stored")
        self.submit("/管理 帮助")
        with self.assertRaises(RuntimeError):
            self.process_one()
        rows = self.management()["rows"]
        send = [row for row in rows if row["kind"] == "management.send"]
        self.assertEqual(["failed"], [row["fields"]["status"] for row in send])
        self.assertEqual(1, len({row["root"] for row in rows}))
        self.assertNotIn("private-error-not-stored", json.dumps(send))

    def test_unified_profile_reads_once_per_check_and_rechecks_before_return(self):
        data = {"wechat_account": ACCOUNT, "members_config_file": self.policy.name, "owner_wxid": OWNER}
        self.policy.write_text(json.dumps(data))
        self.submit("/管理 帮助")
        self.process_one()
        with patch.object(policy, "_options", wraps=policy._options) as loads:
            result = self.management()
            self.assertEqual(result["status"], "ok")
            self.assertTrue(result["rows"])
            self.assertEqual(loads.call_count, 2)

        read = reader._read

        def transfer(*args, **kwargs):
            page = read(*args, **kwargs)
            self.policy.write_text(json.dumps({**data, "owner_wxid": "wxid_replacement"}))
            return page

        with patch.object(reader, "_read", side_effect=transfer):
            page = self.management()
        self.assertEqual(page["status"], "forbidden")
        self.assertEqual(page["rows"], [])

    def test_a_replacement_owner_and_account_cannot_read_predecessor_metadata(self):
        self.submit("/管理 帮助")
        self.process_one()
        old = self.management()["rows"]
        self.assertEqual(5, len(old))
        old_root = old[0]["root"]

        next_owner = "wxid_new_fixture_owner"
        self.members_path.write_text(json.dumps({"groups": {}, "owner_wxid": next_owner}))
        self.assertEqual([], self.management(view="trace", root=old_root)["rows"])
        self.members.is_admin = lambda wxid: wxid == next_owner
        self.router.service.knowledge.require_editor = lambda wxid: self.assertEqual(next_owner, wxid)
        self.submit("/管理 帮助", actor=next_owner)
        self.process_one()
        new = self.management()["rows"]
        self.assertEqual(5, len(new))
        self.assertNotEqual(old_root, new[0]["root"])
        self.assertTrue(all(row["subject"] is None for row in new))

        self.policy.write_text(json.dumps({"wechat_account": "wxid_new_fixture_bot",
                                           "members_config_file": "members.json"}))
        self.assertEqual([], self.management()["rows"])

    def test_trace_does_not_call_backend_return_values_protocol(self):
        class Unexpected:
            def __bool__(self):
                raise AssertionError("observations must not call an unknown __bool__")

            def __eq__(self, other):
                raise AssertionError("observations must not call an unknown __eq__")

        from wxbot_framework.messaging.message import IdentifiedSubmission
        from wxbot_framework.messaging.text_receipts import PendingText
        for result in (IdentifiedSubmission(Unexpected(), "42"),
                       PendingText(OWNER, PRIVATE_TEXT, (), 0, submitted_on_return=Unexpected())):
            self.backend.send_text.return_value = result
            self.submit("/管理 帮助")
            self.process_one()
        self.assertEqual(["submit_unknown", "submit_unknown"], [row["fields"]["status"]
                         for row in self.management()["rows"] if row["kind"] == "management.send"])
