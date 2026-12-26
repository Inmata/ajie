"""只有实际运行和通过记录可进入开发题离线证据。"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import json
import unittest

from eval.coverage import FAILED, PASSED, SKIPPED, UNKNOWN, main, observations, summarize
from eval.coverage_plan import PLAN
from eval.run import catalog


class CoverageReportTests(unittest.TestCase):
    def test_linked_checks_must_run_in_full_regression(self):
        required = Path(__file__).with_name("offline-required.txt").read_text(encoding="utf8").splitlines()
        self.assertSetEqual(set(PLAN), {row["id"] for row in catalog() if row["split"] == "development"})
        for name, evidence in PLAN.items():
            with self.subTest(case=name):
                self.assertTrue(evidence.tests)
                self.assertFalse(set(evidence.tests).difference(required))

    def test_timing_success_skip_failure_and_absent_are_separate(self):
        fixture = {"results": [
            {"timing": {"ok": 0.3, "bad": 0.25, "skip": 0.1}, "passed": {"ok": 1},
             "skipped": [["skip", "本机条件不具备"]], "ok": False},
            {"timing": {"unverified": 0.1}, "passed": {}, "skipped": [], "ok": True},
        ]}
        report = observations(fixture, {"ok", "bad", "skip", "missing", "unverified"})
        self.assertEqual({test: entry["状态"] for test, entry in report.items()},
                         {"ok": PASSED, "bad": FAILED, "skip": SKIPPED, "unverified": UNKNOWN})

    def test_an_original_test_success_does_not_carry_over_to_a_mechanism_or_open_case(self):
        cases = [row for row in catalog() if row["id"] in {"ACK10", "ACK02"}]
        cases.append({"id": "NEW", "issue": "ROOM", "kind": "dialogue"})
        found = summarize(cases, {PLAN["ACK10"].tests[0]: {"状态": PASSED, "秒": 0.3}})
        self.assertEqual(found["状态统计"], {"原题输入 · 通过": 1, "机制回归 · 未观测": 1, "尚无证据 · 未关联": 1})
        exact, = [row for row in found["题目"] if row["题号"] == "ACK10"]
        self.assertTrue(exact["尚待"])

    def test_development_cli_does_not_disclose_other_split(self):
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(main(["--json"]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["题数"], len(report["题目"]))
        self.assertEqual({row["题号"] for row in report["题目"]},
                         {row["id"] for row in catalog() if row["split"] == "development"})
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            main(["--case", "题库之外"])
