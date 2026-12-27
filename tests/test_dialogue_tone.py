"""离线核对写手看到的上下文。口吻由独立回放验收。"""
import unittest
from unittest.mock import Mock

import test_members as fixtures
from wxbot_framework.conversation.dialogue import Dialogue
from wxbot_framework.conversation.personality import PersonalityLLM, PersonalityState


class DialogueToneTests(unittest.TestCase):
    setUp = fixtures.MemberTests.setUp
    tearDown = fixtures.MemberTests.tearDown
    create_store = fixtures.MemberTests.create_store
    write_options = fixtures.MemberTests.write_options
    message = fixtures.MemberTests.message

    def test_anonymous_speakers_keep_distinct_tags_without_made_up_names(self):
        for message in (
            self.message("我选蓝色", "wxid_first", 1),
            self.message("我选灰色", "wxid_second", 2),
            self.message("再加一票蓝色", "wxid_third", 3, data={"sender_wechat_name": "云朵"}),
            self.message("我也选灰色", fixtures.SMALL, 4),
            self.message("我没改主意", "wxid_first", 5),
        ):
            self.store.record(message)
        question = self.message("刚才大家都怎么选的？", fixtures.SMALL, 6)
        self.store.record(question)
        snapshot = self.store.conversation_snapshot(question)
        client = Mock()
        client.complete_text.return_value = "两票蓝色，两票灰色。"
        model = PersonalityLLM(client, PersonalityState(fixtures.ROOM), current=lambda: True, for_reply=True)
        Dialogue(model).reply(snapshot, quote={"name": "小羽", "text": "原文里的未绑定成员9"})
        _, body = client.complete_text.call_args.args
        self.assertIn("[P1]：我选蓝色", body)
        self.assertIn("[P2]：我选灰色", body)
        self.assertIn("[P1]：我没改主意", body)
        self.assertIn("[P3] 云朵：再加一票蓝色", body)
        self.assertIn("【当前发言者】[P4] 成员甲", body)
        self.assertIn("小羽", body)
        self.assertIn("原文里的未绑定成员9", body)
        self.assertEqual(body.count("未绑定成员"), 1)
        self.assertNotIn("[P1] [P1]", body)

    def test_speaker_labels_stay_in_context_but_literal_tags_survive(self):
        self.store.record(self.message("还是紫色吧", "wxid_first", 1))
        question = self.message("你说谁选的紫色？", fixtures.SMALL, 2)
        self.store.record(question)
        snapshot = self.store.conversation_snapshot(question)
        client = Mock()
        client.complete_text.side_effect = ["我回 [P1] 那句话呢。", "刚才说还是紫色那位。"]
        self.assertEqual(Dialogue(client).reply(snapshot), "刚才说还是紫色那位。")
        self.assertIn("内部编号", client.complete_text.call_args.args[0])
        for options in (dict(question="原样说 [P1]"), dict(quote={"text": "紧急程度 [P1]"})):
            client.complete_text.side_effect = ["[P1]"]
            self.assertEqual(Dialogue(client).reply(snapshot, **options), "[P1]")

    def test_spoken_number_without_brackets_and_an_unrelated_priority_are_not_names(self):
        self.store.record(self.message("工单优先级 [P1]", "wxid_first", 1))
        self.store.record(self.message("他半夜喊人打铁拳", "wxid_second", 2))
        question = self.message("你们说的谁？", fixtures.SMALL, 3)
        self.store.record(question)
        snapshot = self.store.conversation_snapshot(question)
        for text in ("P1刚说阿灰天天喊看机甲番，P2紧跟着补他半夜摇人打铁拳。",
                     "刚才是 P2 叫我的。", "我回 [P1] 那句话呢。"):
            with self.subTest(text=text):
                client = Mock()
                client.complete_text.side_effect = [text, "刚才说半夜打铁拳的那位。"]
                self.assertEqual(Dialogue(client).reply(snapshot), "刚才说半夜打铁拳的那位。")
        for text in ("工单优先级 [P1]", "先看 CPU 的 AP1 和 P2S。", "编号 P200"):
            client = Mock()
            client.complete_text.side_effect = [text]
            self.assertEqual(Dialogue(client).reply(snapshot), text)

    def test_literal_priority_in_supplied_material_survives_but_a_failed_tool_cannot_authorize_it(self):
        question = self.message("把那行原话发我", fixtures.SMALL, 1)
        self.store.record(question)
        snapshot = self.store.conversation_snapshot(question)
        for options, text in (
                (dict(question="代码里的 P1 怎么读"), "P1"),
                (dict(person_messages=[{"name": "小齐", "text": "工单优先级 [P1]"}]), "工单优先级 [P1]"),
                (dict(tool_results=[{"tool": "vision", "ok": True, "text": "工单 [P1]"}]), "工单 [P1]")):
            with self.subTest(source=list(options)):
                client = Mock()
                client.complete_text.side_effect = [text]
                self.assertEqual(Dialogue(client).reply(snapshot, **options), text)
        for ok, text in ((False, "工单 [P1]"), (True, "字" * 800 + "[P1]")):
            client = Mock()
            client.complete_text.side_effect = ["我回 [P1] 那句。", "图上看不清。"]
            result = Dialogue(client).reply(snapshot, tool_results=[{"tool": "vision", "ok": ok, "text": text}])
            self.assertEqual(result, "图上看不清。")

    def test_priority_can_be_paraphrased_but_cannot_name_the_speaker(self):
        self.store.record(self.message("工单优先级 [P1]，今天先修", "wxid_first", 1))
        question = self.message("刚才工单什么优先级？", fixtures.SMALL, 2)
        self.store.record(question)
        snapshot = self.store.conversation_snapshot(question)
        client = Mock()
        client.complete_text.side_effect = ["优先级是 [P1]。", "我没看到。"]
        with self.subTest("提取优先级"):
            self.assertEqual(Dialogue(client).reply(snapshot), "优先级是 [P1]。")
        for draft in ("是 [P1] 刚提的。", "工单优先级 [P1]，是 [P1] 刚提的。", "我回 P1，今天先修。"):
            with self.subTest(draft=draft):
                client.complete_text.side_effect = [draft, "刚才说今天先修的那位。"]
                answer = Dialogue(client).reply(snapshot, question="这张 P1 工单是谁提的？")
                self.assertEqual(answer, "刚才说今天先修的那位。")

    def test_two_drafts_with_internal_speaker_labels_are_never_delivered(self):
        from wxbot_framework.integrations.llm import LLMError

        question = self.message("咋又来那一套了", fixtures.SMALL, 1)
        self.store.record(question)
        client = Mock()
        client.complete_text.return_value = "回[P1]那句的。"
        with self.assertRaises(LLMError):
            Dialogue(client).reply(self.store.conversation_snapshot(question))
        self.assertEqual(client.complete_text.call_count, 2)

    def test_new_binding_restores_the_real_name_without_renumbering_history(self):
        self.store.record(self.message("我来画草图"))
        question = self.message("谁画的？", fixtures.SMALL, 2)
        self.store.record(question)
        first = self.store.conversation_snapshot(question).history
        self.assertEqual(first[0]["speaker_name"], "[P1]")
        self.assertEqual(self.store.label_speakers(first, fixtures.ROOM)[0]["speaker_name"], "未绑定成员1")

        self.store.bind("成员乙", fixtures.ROOM, fixtures.JING)
        named = self.store.conversation_snapshot(question).history[0]
        self.assertEqual(named["speaker"], first[0]["speaker"])
        self.assertEqual(named["speaker_name"], "成员乙群名")
