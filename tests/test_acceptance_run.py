import json
from pathlib import Path
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import unittest

from tempfile import TemporaryDirectory
from tools.acceptance.gateway import HELIUM_LOW, FixedRoute
from tools.acceptance.run import main, route_audit, schedule


ROOT = Path(__file__).resolve().parents[1]


class AcceptanceRunTest(unittest.TestCase):
    def test_schedule_preserves_every_case_once_per_side_and_keeps_batch_boundaries(self):
        for width in (1, 2, 3, 7):
            for count in range(1, 54):
                with self.subTest(width=width, count=count):
                    cases = [dict(case_id=f"R{i}", cohort="sample") for i in range(count)]
                    cases += [dict(case_id=f"H{i}", cohort="history") for i in range(count % 8)]
                    schedule_rows = list(schedule(cases, width))
                    for side in ("baseline", "candidate"):
                        self.assertEqual([c for _, _, part, order in schedule_rows if side in order for c in part], cases)
                    for cohort in {c["cohort"] for c in cases}:
                        parts = [(part, order) for name, _, part, order in schedule_rows if name == cohort]
                        if len(parts) == 2:
                            self.assertEqual(len(parts[0][0]) % width, 0)
                            self.assertEqual(parts[0][1], parts[1][1][::-1])

    def test_success_without_a_matching_route_cannot_qualify_a_comparison(self):
        route = FixedRoute("vendor/other-model", "high", "flex")
        call = dict(case_id="case", kind="model", status="ok", pinned_route=True, model=route.model,
                    served_model="other-model", provider="vendor", reasoning_effort="high", tier_sent="flex",
                    gateway_tries="", provider_account_key="a")
        self.assertTrue(route_audit(dict(baseline=[call], candidate=[call]), route)["valid"])
        for mutation in (dict(served_model="alternate"), dict(tier_sent="priority"), dict(gateway_tries="2"),
                         dict(provider_account_key="different"), dict(provider_account_key=None),
                         dict(pinned_route=False, served_model="remote-judge"),
                         dict(status="failed", served_model=None),
                         dict(status="failed", served_model="alternate", route_mismatch=True)):
            with self.subTest(mutation=mutation):
                candidate = [call, dict(call, **mutation)]
                self.assertFalse(route_audit(dict(baseline=[call], candidate=candidate), route)["valid"])
        self.assertFalse(route_audit(dict(baseline=[], candidate=[]), HELIUM_LOW)["valid"])

    def test_reported_service_tier_must_match_the_pin_and_the_other_leg(self):
        call = dict(case_id="case", kind="model", status="ok", pinned_route=True, model=HELIUM_LOW.model,
                    served_model=HELIUM_LOW.model, provider="agy-tui", reasoning_effort="low", tier_sent="flex",
                    tier_served="flex", gateway_tries="1", provider_account_key="a")
        changed = dict(call, tier_served="priority")
        pinned = FixedRoute(HELIUM_LOW.model, "low", "flex")
        self.assertTrue(pinned.verified(call))
        self.assertFalse(pinned.verified(changed))
        self.assertFalse(route_audit(dict(baseline=[call], candidate=[changed]), HELIUM_LOW)["valid"])
        unknown = dict(call, tier_served=None)
        different_request = dict(unknown, tier_sent="priority")
        self.assertFalse(route_audit(dict(baseline=[unknown], candidate=[different_request]), HELIUM_LOW)["valid"])
        for value in ("", None):
            other = dict(call, tier_served=value)
            self.assertFalse(route_audit(dict(baseline=[call], candidate=[other]), HELIUM_LOW)["valid"])
            self.assertTrue(route_audit(dict(baseline=[unknown], candidate=[other]), HELIUM_LOW)["valid"])

    def test_one_command_runs_both_versions_and_separates_case_cohorts(self):
        with TemporaryDirectory() as directory:
            workspace = Path(directory)
            manifest = workspace / "cases.json"
            out = workspace / "run"
            cases = [dict(case_id=f"case-{i}", source_id=100 + i, cohort=cohort, arrived_at=f"2026-01-01T00:00:0{i}Z",
                          room="12345678@chatroom", sender="wxid_test", mode="command", body="/人格 保密正文",
                          expectation=["text"], context_message_id="", reply_to=0, snapshot=[], receipts=[])
                     for i, cohort in enumerate(("sample", "sample", "history"))]
            manifest.write_text(json.dumps(dict(schema=1, cases=cases)), encoding="utf-8")
            # 同一进程调度，六个版本和分组仍分别启动独立回放。超时按单批计算。
            console = StringIO()
            with redirect_stdout(console), redirect_stderr(console):
                main(["--baseline", str(ROOT), "--candidate", str(ROOT), "--manifest", str(manifest),
                      "--out", str(out), "--batch-size", "1", "--timeout", "35", "--recorded-response"])
            raw = (out / "report" / "report.json").read_text(encoding="utf-8")
            self.assertNotIn("保密正文", raw + console.getvalue())
            data = json.loads(raw)
            self.assertEqual([r["leg"] for r in data["runs"]], [
                "sample-1-baseline", "sample-1-candidate", "sample-2-candidate", "sample-2-baseline",
                "history-1-baseline", "history-1-candidate"])
            self.assertEqual(len(data["pairs"]), 3)
            self.assertTrue(all(pair["comparable"] for pair in data["pairs"]))
            self.assertEqual(data["paired_confirmations"]["sample"]["baseline"]["first_ms"]["n"], 2)
            self.assertEqual(data["paired_confirmations"]["history"]["candidate"]["last_ms"]["n"], 1)
