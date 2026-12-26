"""开发题用原题输入通过真实消息入口，模型和媒体服务使用离线替身。"""
from contextlib import ExitStack
from dataclasses import replace
import unittest

from eval.run import catalog
from tools.notice_eval import EDIT, HISTORY, PUBLIC, Replay, Turn, USER


def records(output, kind, **match):
    return [row for row in output["events"] if row["kind"] == kind
            and all(row.get(key) == value for key, value in match.items())]


class DevelopmentReplayTests(unittest.TestCase):
    def setUp(self):
        self.cases = {row["id"]: row for row in catalog() if row["split"] == "development"}
        self.session = Replay(self.enterContext(ExitStack()))

    def test_ack10_original_edit_does_not_send_late_notice(self):
        question, = self.cases["ACK10"]["turns"]
        output = self.session.run(replace(EDIT, question=question, fault="late"))
        self.assertEqual(len(records(output, "tool", stage="image", status="referenced")), 1)
        self.assertEqual(len(records(output, "answer", medium="image", status="submitted")), 1)
        self.assertEqual(records(output, "progress"), [])

    def test_ack18_original_lookup_acknowledges_before_request_and_closes_on_error(self):
        from wxbot_framework.integrations.magpie_tools import MagpieToolsNoText

        def no_result(query, **options):
            self.session.record("tool", stage="web", status="started")
            raise MagpieToolsNoText("工具没有返回内容")

        self.session.model.search = no_result
        question, = self.cases["ACK18"]["turns"]
        output = self.session.run(replace(PUBLIC, question=question, lookup="脆月齿轮 乐队",
                                          notice="我连着乐队出处一块儿找。", answer="没查到能核实的出处。"))
        wire = [row["kind"] for row in output["events"] if row["kind"] in ("progress", "tool", "status", "answer")]
        self.assertEqual(wire, ["progress", "tool", "status"])
        self.assertIsNone(output["delivery"]["first_answer_ms"])

    def test_ack13_original_mixed_requests_separate_progress_from_answers(self):
        turns = self.cases["ACK13"]["turns"]
        fixtures = (
            replace(PUBLIC, notice="我核下这台相机的报价。"),
            replace(HISTORY, notice="我翻下之前定的集合地点。"),
            replace(EDIT, notice="只把刚才那张提亮，颜色照旧。"),
        )
        subjects = []
        for text, fixture in zip(turns, fixtures, strict=True):
            output = self.session.run(replace(fixture, question=text))
            progress, = records(output, "progress")
            answer, = records(output, "answer")
            self.assertEqual(answer["medium"], "image" if fixture.source == "edit" else "text")
            self.assertLess(output["events"].index(progress), output["events"].index(answer))
            self.assertTrue(records(output, "receipt", verified=True))
            subjects.append(progress["text"])
        self.assertEqual(len(set(subjects)), len(turns))

    def test_gap05_original_repeat_has_an_independent_answer_and_no_echo(self):
        first, second = self.cases["GAP05"]["turns"]
        earlier = self.session.run(Turn(first, "", fault="writer", status_outage=True, echo=False))
        later = self.session.run(Turn(second, "把幕布交给值班员登记。", echo=False))
        self.assertEqual(len(records(earlier, "status", status="submitted")), 1)
        self.assertFalse(records(earlier, "answer"))
        self.assertEqual(len(records(later, "answer", status="submitted")), 1)
        self.assertFalse(records(earlier, "receipt") + records(later, "receipt"))
        self.assertFalse(records(later, "tool"))

    def test_keep07_original_followup_preserves_verified_practical_context(self):
        first, second = self.cases["KEEP07"]["turns"]
        self.session.input("我用两盏台灯拍纸模型，阴影有点重。", USER, dispatch_to_plugins=False)
        self.session.input("我另问一句，怎么导出表格？", "wxid_fixture_other", dispatch_to_plugins=False)
        suggestion = "拿张白纸放在背光面，先当反光板试一下。"
        advice = self.session.run(Turn(first, suggestion))
        followup = self.session.run(Turn(second, "先拿手边现成的试，这招不花钱。", source="chat-only"))
        self.assertEqual([row["text"] for row in records(advice, "answer")], [suggestion])
        self.assertEqual(len(records(advice, "receipt", verified=True)), 1)
        self.assertEqual(len(records(followup, "answer")), 1)
        user_packet = [user for stage, _, user in self.session.model.prompts if stage == "writer"][-1]
        self.assertIn(suggestion, user_packet)
        self.assertFalse(records(advice, "tool") + records(followup, "tool"))
