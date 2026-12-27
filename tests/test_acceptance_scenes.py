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

    def replay(self, cases, *, captured=False, width=1, expected=None):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            manifest = base / "question.json"
            manifest.write_text(json.dumps({"schema": 1, "cases": cases}), encoding="utf8")
            result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", """
from pathlib import Path
import sys
from unittest.mock import patch
from tools.acceptance import replay, series
from wxbot_framework.messaging.pacing import TextSendDelay

d = Path(sys.argv[1])
# 这组检查核对实际提示、分段和回执，打字等待另有独立计时回放。
with series.fixture(d, require_previous=False) as (config, name), patch.object(TextSendDelay, "seconds_for", return_value=0):
    replay.main(["--source", ".", "--out", str(d / "replay"), "--manifest", str(d / "question.json"),
                 "--limit", sys.argv[3], "--batch-size", sys.argv[4], "--gateway-config", str(config)], offline_gateway=True, series=sys.argv[2]=="1")
""", str(base), str(int(captured)), str(len(cases)), str(width)], cwd=Path(__file__).resolve().parents[1],
                capture_output=True, text=True, encoding="utf8", timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            events = [json.loads(line) for line in (base / "replay/events.jsonl").read_text("utf8").splitlines()]
            ending = {e["case_id"]: e["status"] for e in events if e["kind"] == "end"}
            self.assertEqual(ending, expected or {c["case_id"]: "ok" for c in cases}, events[-1])
            return events

    def test_all_dialogue_prompts_preserve_turns_and_keep_other_rooms_out(self):
        cases = scenarios()
        events = self.replay(cases, captured=True)
        requests = {e["case_id"]: e["http_request"]["messages"][-1]["content"]
                    for e in events if e.get("write_attempt")}
        answers = {e["case_id"]: e["body"] for e in events if e["kind"] == "received" and e["purpose"] == "answer"}
        self.assertEqual(requests.keys(), {c["case_id"] for c in cases})
        self.assertEqual(answers.keys(), requests.keys())
        creators = {c["room"]: c["creator"] for c in cases if c.get("creator")}
        systems = {e["case_id"]: e["http_request"]["messages"][0]["content"] for e in events if e.get("write_attempt")}
        self.assertEqual(len(creators), 6)
        for case in cases:
            ident = case["case_id"]
            story, number = ident.rsplit("-", 1)
            with self.subTest(turn=ident):
                prompt = requests[ident]
                self.assertIn(case["body"], prompt)
                self.assertNotIn(case["room"], prompt)
                self.assertNotIn(case["sender"], prompt)
                if story == "KEEP20":
                    self.assertIn("【当前时间】01-06 01:36", prompt)
                if case["room"] in creators:
                    self.assertIn("碳基生物爹", systems[ident])
                    self.assertNotIn("硅基", systems[ident])
                    self.assertNotIn(creators[case["room"]], prompt)
                    self.assertIn("当前发言人是 阿岚 本人" if case["sender"] == creators[case["room"]]
                                  else "当前发言人是另一位群友", prompt)
                else:
                    self.assertNotIn("当前发言人是 阿岚 本人", prompt)
                if case["snapshot"]:
                    self.assertIn(case["snapshot"][-1]["text"], prompt)
                if int(number) > 1:
                    previous = answers[f"{story}-{int(number)-1}"]
                    self.assertIn("[机器人发言] " + previous, prompt)
                for other, body in answers.items():
                    if other.rsplit("-", 1)[0] != story:
                        self.assertNotIn(body, prompt)

    def test_restricted_mention_compares_planned_sent_and_received_text(self):
        from eval.group_chat import requests

        pair = [r for r in requests("holdout") if r["case_id"].startswith("GRPH111-")]
        self.assertEqual(len(pair), 2)
        rows = [e for e in self.replay(pair, captured=True) if e["case_id"] == pair[1]["case_id"]]
        self.assertTrue(any(e.get("purpose") == "点名后的文字答复" for e in rows))
        speech, = [e for e in rows if e["kind"] == "speech"]
        received = [e["body"] for e in rows if e["kind"] == "received" and e["purpose"] == "answer"]
        self.assertEqual(speech["planned"], received)
        self.assertEqual(speech["sent"], received)

    def test_followup_quotes_the_delivered_answer_in_its_own_room(self):
        from eval.group_chat import cases, requests, review_context

        case = next(c for c in cases("holdout") if c.get("quote_previous"))
        pair = [r for r in requests("holdout") if r["case_id"].startswith(case["id"] + "-")]
        events = self.replay(pair, captured=True, width=2)
        delivered = [e["body"] for e in events if e["kind"] == "received" and e["verified"]
                     and e["case_id"] == pair[0]["case_id"] and e["purpose"] == "answer"][-1]
        followup = [e["http_request"]["messages"] for e in events if e.get("write_attempt")
                    and e["case_id"] == pair[1]["case_id"]][-1]
        self.assertFalse(any(e.get("stage") == "模拟搜索未返回内容" for e in events))
        self.assertIn("尚未搜索", str(followup))
        self.assertIn("引用 A 姐上一轮", review_context(case)["turns"][1])
        self.assertTrue(any(f"【引用】机器人：{delivered}" in row["content"] for row in followup))

    def test_followup_never_quotes_another_rooms_previous_answer(self):
        from eval.group_chat import requests

        rows = list(requests("holdout"))
        index = next(i for i, r in enumerate(rows) if r.get("reply_to") == "previous_answer")
        first, followup = rows[index - 1:index + 1]
        followup["room"] = rows[0]["room"]
        events = self.replay([first, followup], captured=True,
                             expected={first["case_id"]: "ok", followup["case_id"]: "blocked"})
        self.assertFalse(any(e.get("write_attempt") and e["case_id"] == followup["case_id"] for e in events))
        blocked = next(e for e in events if e["kind"] == "end" and e["case_id"] == followup["case_id"])
        self.assertIn("上一轮没有同一会话的文字答复可供引用", blocked["reasons"])

    def test_search_followup_gets_an_explicit_empty_result_for_its_own_turn(self):
        cases = [c for c in scenarios() if c["case_id"].startswith("KEEP21-")]
        cases[0].update(body="新发布的篮球联赛赛程有消息吗", snapshot=[])
        cases[1].update(body="你去搜一下呗", search_fixture="empty")
        events = self.replay(cases, captured=True)
        self.assertEqual([e["case_id"] for e in events if e.get("stage") == "模拟搜索未返回内容"],
                         [cases[1]["case_id"]])
        final = [e["http_request"]["messages"] for e in events if e.get("write_attempt")][-1]
        self.assertIn("工具没有返回内容", str(final))

    def test_classroom_history_and_wire_are_checked_in_isolation(self):
        case = next(c for c in scenarios() if c["case_id"] == "COMPLETE01-1")
        events = self.replay([case])
        self.assertTrue(any(e["kind"] == "received" and e["body"].startswith("花苗") for e in events))
        self.assertTrue(all("http_request" not in e for e in events))

    def test_second_speaker_sees_actual_confirmed_reply_and_the_frozen_date(self):
        cases = [c for c in scenarios() if c["case_id"].startswith("KEEP15-")]
        events = self.replay(cases, captured=True, width=3)
        first_end = max(e["at_ns"] for e in events if e["kind"] == "received" and e["case_id"] == cases[0]["case_id"])
        next_start = next(e["at_ns"] for e in events if e["kind"] == "ingress" and e["case_id"] == cases[1]["case_id"])
        self.assertLess(first_end, next_start)
        answer = next(e["body"] for e in events if e["kind"] == "received" and e["purpose"] == "answer")
        first, second = [e["http_request"]["messages"][-1]["content"] for e in events if e.get("write_attempt")]
        self.assertIn(answer, second)
        self.assertIn("[机器人发言] " + answer, second)
        self.assertIn("【当前发言者】[P2]", first)
        self.assertIn("【当前发言者】[P1]", second)
        self.assertIn("【日期】2026-01-06", second)
        self.assertIn("【当前时间】01-06 15:22", second)
