"""正式的离线收件端要能核对多段文案，也要还原自发消息的提交记录。"""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from tools.acceptance.report import expectation_met
from tools.acceptance.scenes import scenarios


class TestSyntheticScenes(unittest.TestCase):
    def test_two_people_reply_to_the_same_conversation_without_crossing_instances(self):
        from tools.acceptance.run import schedule

        cases = scenarios()
        for width in (1, 2, 3):
            blocks = [part for _, _, part, _ in schedule(cases, width)]
            self.assertEqual(len(blocks), 2)
            self.assertTrue({c["room"] for c in blocks[0]}.isdisjoint(c["room"] for c in blocks[1]))
        first, second = [c for c in cases if c["case_id"].startswith("KEEP15-")]
        self.assertNotEqual(first["sender"], second["sender"])
        self.assertEqual(second["sender"], first["snapshot"][0]["sender"])
        self.assertFalse(second["snapshot"])
        singles = scenarios(single_turn=True)
        self.assertGreater(len(singles), 3)
        self.assertEqual(len({c["room"] for c in singles}), len(singles))

    def test_allow_multiple_only_for_unconstrained_text(self):
        bubbles = [{"medium": "text"}, {"medium": "text"}]
        self.assertTrue(expectation_met("text_reply", bubbles))
        self.assertFalse(expectation_met("text", bubbles))
        self.assertFalse(expectation_met("text_reply", []))
        self.assertFalse(expectation_met("text_reply", bubbles + [{"medium": "voice"}]))

    def replay(self, cases, *, captured=False):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            manifest = base / "question.json"
            manifest.write_text(json.dumps({"schema": 1, "cases": cases}), encoding="utf8")
            result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", """
from pathlib import Path
import sys
from tools.acceptance import replay, series
d = Path(sys.argv[1])
with series.fixture(d, require_previous=False) as (config, name):
    replay.main(["--source", ".", "--out", str(d / "replay"), "--manifest", str(d / "question.json"),
                 "--gateway-config", str(config)], offline_gateway=True, series=sys.argv[2]=="1")
""", str(base), str(int(captured))], cwd=Path(__file__).resolve().parents[1],
                capture_output=True, text=True, encoding="utf8", timeout=25)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            events = [json.loads(line) for line in (base / "replay/events.jsonl").read_text("utf8").splitlines()]
            self.assertEqual([e["status"] for e in events if e["kind"] == "end"], ["ok"] * len(cases), events[-1])
            return events

    def test_classroom_history_and_wire_are_checked_in_isolation(self):
        case = next(c for c in scenarios() if c["case_id"] == "COMPLETE01-1")
        events = self.replay([case])
        self.assertTrue(any(e["kind"] == "received" and e["body"].startswith("花苗") for e in events))
        self.assertTrue(all("http_request" not in e for e in events))

    def test_second_speaker_sees_actual_confirmed_reply_and_the_frozen_date(self):
        cases = [c for c in scenarios() if c["case_id"].startswith("KEEP15-")]
        events = self.replay(cases, captured=True)
        answer = next(e["body"] for e in events if e["kind"] == "received" and e["purpose"] == "answer")
        first, second = [e["http_request"]["messages"][-1]["content"] for e in events if e.get("write_attempt")]
        self.assertIn(answer, second)
        self.assertIn("[机器人发言] " + answer, second)
        self.assertIn("【当前发言者】[P2]", first)
        self.assertIn("【当前发言者】[P1]", second)
        self.assertIn("【日期】2026-01-06", second)
        self.assertIn("【当前时间】01-06 15:22", second)
