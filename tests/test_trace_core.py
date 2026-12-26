"""Isolated synthetic fixtures. No production paths, accounts or models."""
import tempfile
import unittest
from pathlib import Path

from wxbot_framework import diagnostics as diag
from wxbot_framework.diagnostics import reader


class CoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name) / "trace"
        self.addCleanup(diag.uninstall)

    def test_disabled_and_readonly_missing(self):
        self.assertFalse(diag.active())
        self.assertIsNone(diag.emit("ingress.received"))
        self.assertEqual("missing", reader.query(self.directory)["status"])
        self.assertFalse(self.directory.exists())

    def test_identity_interleave_nested_context_and_restart(self):
        rec = diag.install(self.directory)
        scope = diag.scope_ref("synthetic", "room", 1)
        token = diag.ref("native:" + scope + ":100")
        self.assertNotEqual(scope, diag.scope_ref("synthetic", "room", 2))
        root = diag.new_ref()
        with diag.bound(root, scope=scope):
            first = diag.emit("ingress.received", subject=token)
            with diag.bound(diag.new_ref()):
                diag.emit("ingress.received", subject=token)
            last = diag.emit("delivery.observation", parent=first,
                             edge="consumes", submitted=True)
        self.assertIsNone(diag.current_root())
        self.assertTrue(rec.sync())
        rows = reader.query(self.directory, view="trace", root=root)["rows"]
        self.assertEqual([first, last], [r["event_id"] for r in rows])
        self.assertEqual([scope, scope], [r["scope"] for r in rows])
        self.assertTrue(rows[1]["fields"]["submitted"])
        self.assertEqual(2, len(reader.query(self.directory, subject=token)["rows"]))
        impacts = reader.query(self.directory, view="impact", parent=first)["rows"]
        self.assertEqual([last], [r["event_id"] for r in impacts])
        diag.uninstall()
        self.assertEqual(token, reader.ref(self.directory, "native:" + scope + ":100"))
        diag.install(self.directory)
        self.assertEqual(scope, diag.scope_ref("synthetic", "room", 1))
        self.assertNotEqual(root, diag.new_ref())

    def test_clear_before_and_after_drain_rejects_late_callback(self):
        rec = diag.install(self.directory)
        scope = diag.scope_ref("acct", "r", 1)
        diag.emit("ingress.received", scope=scope)
        self.assertTrue(rec.sync())
        diag.emit("delivery.observation", scope=scope)
        diag.revoke(scope)
        self.assertIsNone(diag.emit("delivery.observation", scope=scope))
        self.assertFalse(reader.query(self.directory, scope=scope)["rows"])
        self.assertTrue(rec.sync())
        diag.uninstall()
        self.assertEqual("cleared", reader.query(self.directory, scope=scope)["status"])
        self.assertFalse(reader.query(self.directory)["rows"])

    def test_projection_does_not_infer_consumption_or_silently_choose_between_votes(self):
        rec = diag.install(self.directory)
        scope = diag.scope_ref("fixture", "1")
        def case(a, p, actual):
            root, identity, link = diag.new_ref(), diag.new_ref(), diag.new_ref()
            with diag.bound(root, scope=scope):
                for request in a:
                    diag.emit("public.authorized", parent=identity, target_ref=diag.ref(request),
                              link_ref=link)
                if p:
                    diag.emit("public.project", subject=identity, target_ref=diag.ref(p), link_ref=link)
                diag.emit("public.invoke", parent=identity, subject=diag.new_ref(),
                          target_ref=diag.ref(actual), link_ref=link)
            self.assertTrue(rec.sync())
            page = reader.query(self.directory, view="trace", root=root)
            self.assertEqual(1, len(page["projections"]))
            return page["projections"][0]

        self.assertEqual("observed_same", case(["A"], "A", "A")["comparison"])
        self.assertEqual("authorized_to_project", case(["A"], "B", "B")["comparison"])
        self.assertEqual("project_to_client", case(["A"], "A", "B")["comparison"])
        self.assertEqual("unknown", case(["A"], None, "B")["comparison"])
        self.assertEqual("unknown", case(["A", "B"], "B", "B")["comparison"])
        self.assertEqual("unknown", case(["A"], "A", "x" * 300)["comparison"])

    def test_native_filter_also_exposes_late_ledger_links_but_not_unrelated_roots(self):
        rec = diag.install(self.directory)
        scope = diag.scope_ref("fixture", "r")
        subject = diag.ref(f"native:{scope}:2")
        attempt = diag.new_ref()
        direct = diag.emit("delivery.attempt", scope=scope, subject=attempt,
                           native_ref=subject, status="server_ack_only")
        diag.emit("delivery.attempt", scope=scope, subject=diag.new_ref(),
                  status="backend_submit_only")
        link = diag.emit("delivery.link", scope=scope, subject=attempt,
                         native_ref=subject, status="conflict")
        observed = diag.emit("delivery.observation", scope=scope, subject=subject,
                             status="server_ack_derived")
        self.assertTrue(rec.sync())
        result = reader.query(self.directory, scope=scope, native_number="2")
        self.assertEqual([direct, link, observed], [r["event_id"] for r in result["rows"]])
        self.assertTrue(result["ambiguous"])


    def test_explicit_null_scope_does_not_inherit_parent_authority(self):
        rec = diag.install(self.directory)
        scope, root = diag.scope_ref("acct", "room"), diag.new_ref()
        with diag.bound(root, scope=scope):
            with diag.bound(diag.new_ref()):
                self.assertEqual(scope, diag.current_scope())
            with diag.bound(None, scope=None):
                self.assertIsNone(diag.current_root())
                self.assertIsNone(diag.current_scope())
                self.assertIsNone(diag.emit("image.vote"))
            self.assertEqual((root, scope), (diag.current_root(), diag.current_scope()))
        self.assertTrue(rec.sync())

    def test_fixed_high_water_cursor_excludes_late_rows_and_rejects_cross_filter(self):
        rec = diag.install(self.directory)
        root = diag.new_ref()
        for _ in range(3):
            diag.emit("ingress.received", root=root)
        self.assertTrue(rec.sync())
        page = reader.query(self.directory, root=root, limit=2)
        self.assertTrue(page["next_cursor"])
        diag.emit("ingress.received", root=root)
        self.assertTrue(rec.sync())
        last = reader.query(self.directory, root=root, limit=2, cursor=page["next_cursor"])
        self.assertEqual([3], [r["position"] for r in last["rows"]])
        self.assertEqual(page["cutoff_position"], last["cutoff_position"])
        self.assertFalse(last["stable_snapshot"])
        self.assertEqual("invalid", reader.query(self.directory, root=diag.new_ref(),
                                                cursor=page["next_cursor"])["status"])
        legacy = reader.query(self.directory, root=root, after=page["next_after"])
        self.assertEqual("partial", legacy["status"])
        self.assertEqual("per_page_only", legacy["as_of_policy"])
