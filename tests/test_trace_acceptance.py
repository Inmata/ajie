"""离线计量必须由外部真值保住错答、进度和丢失的分母。"""
import copy
from pathlib import Path
import unittest

from support.recyclable_tempdir import RecyclableTemporaryDirectory
from tools.trace_acceptance.probe import measure, workload
from tools.trace_acceptance.report import compare, distribution


class TraceAcceptance(unittest.TestCase):
    def test_real_dispatch_and_receipt_boundary(self):
        scratch = Path(__file__).resolve().parents[1] / ".runtime" / "tests"
        scratch.mkdir(parents=True, exist_ok=True)
        with RecyclableTemporaryDirectory(dir=scratch) as folder:
            observed = measure(Path(folder), workload(1), "off", "test")
        rows = observed["rows"]
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(row["accepted_ns"] >= row["offered_ns"] for row in rows))
        self.assertTrue(all(row["callback_ns"] >= row["accepted_ns"] for row in rows))
        text, image, voice, stalled = rows
        self.assertLess(text["progress_ns"], text["first_ns"])
        self.assertLess(text["first_ns"], text["last_ns"])
        self.assertEqual([event["kind"] for event in image["deliveries"]], ["image"])
        self.assertEqual([event["kind"] for event in voice["deliveries"]], ["voice"])
        self.assertIsNotNone(stalled["progress_ns"])
        self.assertIsNone(stalled["first_ns"])
        self.assertEqual(len(observed["receipts"]), 6)
        self.assertEqual(len(observed["attempts"]), 6)
        self.assertTrue(all(row["locks"] for row in rows))
        self.assertEqual(observed["errors"], 0)
        self.assertEqual(observed["dropped"], 0)
        summary = compare([(observed, copy.deepcopy(observed))])
        self.assertEqual(summary["a"]["offered"], 4)
        self.assertEqual(summary["b"]["unanswered"], 1)
        self.assertEqual(summary["differences"], [])
        self.assertEqual(summary["gate"], "insufficient")
        self.assertIsNone(summary["chains"]["no_answer"]["first_ms"]["a"]["p99"])
        self.assertEqual(summary["chains"]["image"]["first_ms"]["paired"]["n"], 1)

        # A backend changed a body, a plugin was not dispatched and one observation vanished.
        changed = copy.deepcopy(observed)
        changed["rows"][0]["deliveries"][1]["digest"] = "not_the_same_answer"
        changed["rows"][1]["accepted_ns"] = None
        changed["rows"].pop()
        check = compare([(observed, changed)])
        self.assertEqual(check["gate"], "blocked")
        self.assertGreaterEqual(len(check["differences"]), 3)
        self.assertEqual(check["b"]["offered"], 4)
        self.assertEqual(check["b"]["missing"], 1)
        self.assertEqual(check["chains"]["text"]["first_ms"]["paired"]["n"], 1)

    def test_tail_includes_worst_and_short_samples_do_not_qualify(self):
        numbers = list(range(1, 101))
        self.assertEqual(distribution(numbers), dict(n=100, p50=50, p95=95, p99=99, maximum=100))
        self.assertIsNone(distribution([])["maximum"])
        with self.assertRaises(ValueError):
            compare([])

    def test_stalled_diagnostic_writer_does_not_lose_a_business_obligation(self):
        scratch = Path(__file__).resolve().parents[1] / ".runtime" / "tests"
        scratch.mkdir(parents=True, exist_ok=True)
        def replay(mode):
            with RecyclableTemporaryDirectory(dir=scratch) as folder:
                return measure(Path(folder), workload(2), mode, "abc0123")
        control = replay("off")
        active = replay("active")
        stalled = replay("stalled")
        self.assertTrue(active["diagnostic"]["closed"])
        self.assertEqual(active["diagnostic"]["dropped"], 0)
        self.assertGreaterEqual(active["diagnostic"]["kinds"]["ingress.received"], 8)
        self.assertTrue(stalled["diagnostic"]["writer_held"])
        self.assertFalse(stalled["diagnostic"]["writer_escape"])
        self.assertGreater(stalled["diagnostic"]["dropped"], 0)
        self.assertTrue(stalled["diagnostic"]["closed"])
        for alternative in (active, stalled):
            summary = compare([(control, alternative)])
            self.assertEqual(summary["differences"], [])
            self.assertEqual(summary["evidence_issues"], [])
            self.assertEqual(summary["b"]["completed"], 8)
            self.assertEqual(summary["b"]["progress_only"], 2)
        active["diagnostic"]["kinds"].clear()
        lost = compare([(control, active)])
        self.assertEqual(lost["gate"], "blocked")
        self.assertEqual(lost["differences"], [])
        self.assertEqual(lost["evidence_issues"][0][-1], "trace_admission_missing")

    def test_missing_segment_and_progress_are_not_timed_as_answers(self):
        from tools.trace_acceptance.probe import boundaries, for_case
        row = for_case(dict(case_id=8, cohort="no_answer"))
        row["deliveries"] = [dict(kind="text", purpose="progress", received_ns=50)]
        boundaries(row)
        self.assertEqual(row["progress_ns"], 50)
        self.assertIsNone(row["first_ns"])
        row["callback_ns"] = 20
        row["locks"] = [(30, 35, 55), (70, 80, 110)]
        row["deliveries"].append(dict(kind="text", purpose="answer", received_ns=100))
        boundaries(row)
        self.assertEqual(row["send_to_first_ns"], 55)
        self.assertEqual(row["unattributed_to_first_ns"], 25)

    def test_real_mention_series_uses_an_isolated_receiver_and_accounted_queue(self):
        import json
        import subprocess
        import sys
        root = Path(__file__).resolve().parents[1]
        scratch = root / ".runtime" / "tests"
        scratch.mkdir(parents=True, exist_ok=True)
        with RecyclableTemporaryDirectory(dir=scratch) as folder:
            check = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c",
                "import sys,json; from pathlib import Path;"
                "from tools.trace_acceptance.mention import measure_mentions;"
                "print(json.dumps(measure_mentions(Path(sys.argv[1]), 'active', 'abc0123'))) ", folder],
                cwd=root, capture_output=True, timeout=25)
            self.assertEqual(check.returncode, 0, check.stderr.decode("utf8", errors="replace"))
            self.assertNotIn("本机语音合成失败", check.stderr.decode("utf8", errors="replace"))
            result = json.loads(check.stdout.splitlines()[-1])
        self.assertEqual([r["case_id"] for r in result["rows"]], ["T1", "T2", "T3"])
        self.assertEqual(result["diagnostic"]["kinds"]["ingress.received"], 3)
        for row in result["rows"]:
            self.assertLessEqual(row["offered_ns"], row["accepted_ns"])
            self.assertLessEqual(row["accepted_ns"], row["callback_ns"])
            self.assertLessEqual(row["callback_ns"], row["first_ns"])
            self.assertTrue(any(call["purpose"] == "写回复" for call in row["calls"]))
            self.assertTrue(row["locks"])
            self.assertIsNone(row["failure"])
