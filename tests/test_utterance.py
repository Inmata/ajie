import unittest
from contextlib import contextmanager
from unittest.mock import patch

from wxbot_framework.conversation.utterance import (
    CHAT, DETAIL, QA, InterjectionGate, Interjected, SpeakResult, classify_tier,
    interjection_probe, plan_utterance, speak, split_sentences)


class FakeMembers:
    """按调用次数返回预设的群消息序号和最近行；全部为虚构数据。"""

    def __init__(self, baseline=10, rows_by_call=()):
        self.baseline, self.rows_by_call, self.calls = baseline, list(rows_by_call), 0

    def latest_id(self, room):
        return self.baseline

    def recent_rows(self, room, **options):
        rows = self.rows_by_call[min(self.calls, len(self.rows_by_call) - 1)] if self.rows_by_call else []
        self.calls += 1
        return rows


class TierTests(unittest.TestCase):
    def test_detail_flag_wins(self):
        self.assertEqual(classify_tier("为什么会这样？", detail=True), DETAIL)

    def test_question_signals_are_qa(self):
        for query in ("今天几点开会", "这个怎么弄", "为什么没人说话", "你吃了吗", "是什么东西?", "哪个好"):
            with self.subTest(query=query):
                self.assertEqual(classify_tier(query), QA)

    def test_request_phrases_without_question_words_are_qa(self):
        for query in ("解释一下 TCP", "介绍下这个功能", "讲讲这个梗", "说说你的看法", "告诉我密码规则", "推荐点吃的",
                      "帮我想个名字", "对比一下两个方案", "科普下量子", "分析一下", "总结今天的聊天", "讲一下流程"):
            with self.subTest(query=query):
                self.assertEqual(classify_tier(query), QA)

    def test_banter_is_chat(self):
        for query in ("哈哈哈笑死", "晚安", "今天好累", ""):
            with self.subTest(query=query):
                self.assertEqual(classify_tier(query), CHAT)


class SplitTests(unittest.TestCase):
    def test_chat_plan_keeps_punctuation_and_only_interrupts_between_complete_sentences(self):
        for text, expected, gated in (
                ("行吧。那我先睡了。", ("行吧", "那我先睡了"), True),
                ("哈哈！真的假的？我不信。", ("哈哈！", "真的假的？", "我不信"), True),
                ("好，行。睡了。", ("好，行", "睡了"), True),
                ("行吧，那我先睡了", ("行吧", "那我先睡了"), False),
                ("凯恩要是能拿金球奖，违约金都够买他一只手了", ("凯恩要是能拿金球奖", "违约金都够买他一只手了"), False)):
            with self.subTest(text=text):
                plan = plan_utterance(text, CHAT, byte_budget=1000)
                self.assertEqual(plan.parts, expected)
                self.assertFalse(plan.at_all)
                self.assertEqual(plan.gated, gated)

    def test_chat_plan_keeps_single_or_oversized_utterances_whole(self):
        for text in ("就这样吧", "一。二。三。四。", "一，二，三，四", "甲" * 21 + "。好。",
                     "甲" * 21 + "，好", "甲" * 15 + "。" + "乙" * 15 + "。" + "丙" * 15 + "。"):
            with self.subTest(text=text):
                plan = plan_utterance(text, CHAT, byte_budget=1000)
                self.assertEqual(plan.parts, (text,))
                self.assertFalse(plan.gated)

    def test_punctuation_runs_stay_with_sentence(self):
        self.assertEqual(split_sentences("真的吗？！好吧。"), ["真的吗？！", "好吧。"])

    def test_plan_qa_never_splits_even_with_sentence_ends(self):
        plan = plan_utterance("可以。先点设置。再点开启。", QA, byte_budget=1000)
        self.assertEqual(plan.parts, ("可以。先点设置。再点开启。",))

    def test_plan_detail_segments_by_byte_budget_without_limit_on_count(self):
        text = "\n".join(f"第{index}行" + "字" * 60 for index in range(40))
        plan = plan_utterance(text, DETAIL, byte_budget=300)
        self.assertGreater(len(plan.parts), 3)
        self.assertTrue(all(len(part.encode("utf-8")) <= 300 for part in plan.parts))
        self.assertEqual("".join(plan.parts).replace("\n", ""), text.replace("\n", ""))
        self.assertTrue(plan.at_all)

    def test_keep_each_heading_with_its_body_before_splitting_long_paragraphs(self):
        for newline in ("\n", "\r\n"):
            sections = [f"第{number}节{newline}" + "这是第几站。" * 22 for number in range(1, 9)]
            message = (newline * 2).join(sections)
            parts = plan_utterance(message, DETAIL, byte_budget=1000).parts
            self.assertEqual("".join(parts), message)
            self.assertEqual([p.rstrip().split(newline * 2) for p in parts],
                             [sections[i:i + 2] for i in range(0, 8, 2)])
        oversized = "开头\n\n" + "一段超长文字🌸" * 100 + "\n\n小结\n结束"
        parts = plan_utterance(oversized, QA, byte_budget=40).parts
        self.assertEqual("".join(parts), oversized)
        self.assertTrue(all(len(p.encode()) <= 40 for p in parts))
        self.assertTrue(parts[-1].endswith("小结\n结束"))

    def test_oversized_non_detail_reply_is_segmented_not_truncated(self):
        text = "中" * 1200 + "[TAIL]"
        plan = plan_utterance(text, QA, byte_budget=1000)
        self.assertGreater(len(plan.parts), 1)
        self.assertEqual("".join(plan.parts), text)


class SpeakTests(unittest.TestCase):
    def collect(self):
        sent = []
        return sent, (lambda part: sent.append(("at", part)) or True), (lambda part: sent.append(("plain", part)) or True)

    def test_chat_split_first_at_then_plain_without_extra_wait(self):
        sent, send_at, send_plain = self.collect()
        with patch("time.sleep") as sleep:
            result = speak("行吧。那我先睡了。", tier=CHAT, byte_budget=1000, send_at=send_at,
                           send_plain=send_plain, interjected=lambda: False)
        self.assertEqual(sent, [("at", "行吧"), ("plain", "那我先睡了")])
        sleep.assert_not_called()
        self.assertFalse(result.interrupted)

    def test_three_chat_parts_are_sent_without_extra_wait(self):
        sent, send_at, send_plain = self.collect()
        with patch("time.sleep") as sleep:
            speak("哈哈！真的假的？我不信。", tier=CHAT, byte_budget=1000, send_at=send_at,
                  send_plain=send_plain, interjected=lambda: False)
        self.assertEqual(sent, [("at", "哈哈！"), ("plain", "真的假的？"), ("plain", "我不信")])
        sleep.assert_not_called()

    def test_qa_is_a_single_message(self):
        sent, send_at, send_plain = self.collect()
        speak("可以。先点设置。", tier=QA, byte_budget=1000, send_at=send_at, send_plain=send_plain)
        self.assertEqual(sent, [("at", "可以。先点设置。")])

    def test_detail_sends_every_segment_with_at(self):
        sent, send_at, send_plain = self.collect()
        text = "\n".join("行" + "字" * 80 for _ in range(10))
        speak(text, tier=DETAIL, byte_budget=300, send_at=send_at, send_plain=send_plain)
        self.assertGreater(len(sent), 1)
        self.assertTrue(all(kind == "at" for kind, _ in sent))

    def test_interjection_drops_remaining_parts(self):
        sent, send_at, send_plain = self.collect()
        flags = iter([False, True])
        result = speak("哈哈！真的假的？我不信。", tier=CHAT, byte_budget=1000, send_at=send_at,
                       send_plain=send_plain, interjected=lambda: next(flags))
        self.assertEqual([part for _, part in sent], ["哈哈！", "真的假的？"])
        self.assertEqual(result.dropped, 1)
        self.assertTrue(result.interrupted)

    def test_interjection_before_second_part_drops_all_remaining(self):
        sent, send_at, send_plain = self.collect()
        result = speak("哈哈！真的假的？我不信。", tier=CHAT, byte_budget=1000, send_at=send_at,
                       send_plain=send_plain, interjected=lambda: True)
        self.assertEqual([part for _, part in sent], ["哈哈！"])
        self.assertEqual(result.dropped, 2)

    def test_comma_split_sends_every_part_even_when_interrupted(self):
        sent, send_at, send_plain = self.collect()
        with patch("time.sleep") as sleep:
            result = speak("行吧，那我先睡了", tier=CHAT, byte_budget=1000, send_at=send_at,
                           send_plain=send_plain, interjected=lambda: True)
        self.assertEqual([part for _, part in sent], ["行吧", "那我先睡了"])
        self.assertEqual(result.dropped, 0)
        sleep.assert_not_called()

    def test_first_send_failure_stops_and_reports(self):
        calls = []
        result = speak("行吧。那我先睡了。", tier=CHAT, byte_budget=1000,
                       send_at=lambda part: calls.append(part) or False)
        self.assertTrue(result.failed)
        self.assertEqual(calls, ["行吧"])
        self.assertEqual(result.sent, [])

    def test_guard_exception_propagates_and_already_sent_parts_are_not_resent(self):
        sent = []

        def send(part):
            if sent:
                raise RuntimeError("守卫拒绝")
            sent.append(part)
            return True

        with self.assertRaises(RuntimeError):
            speak("行吧。那我先睡了。", tier=CHAT, byte_budget=1000, send_at=send, interjected=lambda: False,)
        self.assertEqual(sent, ["行吧"])

    def test_interjected_guard_inside_send_counts_as_dropped_not_failed(self):
        sent = []

        def send(part):
            if sent:
                raise Interjected
            sent.append(part)
            return True

        result = speak("哈哈！真的假的？我不信。", tier=CHAT, byte_budget=1000, send_at=send, interjected=lambda: False)
        self.assertEqual(sent, ["哈哈！"])
        self.assertEqual(result.dropped, 2)
        self.assertFalse(result.failed)
        self.assertTrue(result.interrupted)

    def test_gate_arms_after_first_part_and_is_checked_again_inside_the_guard(self):
        entered = []

        @contextmanager
        def base_guard():
            entered.append("enter")
            yield

        flag = [False]
        gate = InterjectionGate(lambda: flag[0])
        guard = gate.wrap(base_guard)
        calls = []

        def send(part):
            with guard():
                calls.append(part)
                if len(calls) == 1:
                    flag[0] = True  # 首条发出后才有人说话
                return True

        result = SpeakResult()
        speak("哈哈！真的假的？我不信。", tier=CHAT, byte_budget=1000, send_at=send, interjected=gate,
              result=result)
        # 首条发出后，下一条的预检查就发现了插话，第二条根本没有调用发送函数。
        self.assertEqual(calls, ["哈哈！"])
        self.assertEqual(result.dropped, 2)

    def test_gate_inside_guard_catches_interjection_arriving_after_the_precheck(self):
        gate = InterjectionGate(lambda: True)
        gate.arm()

        @contextmanager
        def base_guard():
            yield

        with self.assertRaises(Interjected):
            with gate.wrap(base_guard)():
                self.fail("守卫内不应继续发送")

    def test_gate_is_inert_until_armed_and_propagates_base_guard_errors(self):
        gate = InterjectionGate(lambda: True)
        self.assertFalse(gate())

        @contextmanager
        def base_guard():
            yield

        with gate.wrap(base_guard)():
            pass  # 未 arm 时首条不受影响

        @contextmanager
        def expired():
            raise RuntimeError("守卫拒绝")
            yield

        gate.arm()
        with self.assertRaises(RuntimeError):
            with gate.wrap(expired)():
                pass

    def test_guard_runs_for_every_segment(self):
        guarded = []
        speak("哈哈！真的假的？我不信。", tier=CHAT, byte_budget=1000,
              send_at=lambda part: guarded.append(part) or True, interjected=lambda: False)
        self.assertEqual(len(guarded), 3)


class InterjectionProbeTests(unittest.TestCase):
    def test_new_member_message_counts(self):
        members = FakeMembers(10, [[{"id": 11, "bot_generated": 0, "is_self": 0}]])
        self.assertTrue(interjection_probe(members, "r@chatroom")())

    def test_old_messages_and_bot_echo_do_not_count(self):
        rows = [{"id": 9, "bot_generated": 0, "is_self": 0}, {"id": 12, "bot_generated": 1, "is_self": 1},
                {"id": 13, "bot_generated": 0, "is_self": 1}]
        self.assertFalse(interjection_probe(FakeMembers(10, [rows]), "r@chatroom")())

    def test_read_errors_mean_no_interjection(self):
        class Broken:
            def latest_id(self, room):
                return 1

            def recent_rows(self, room, **options):
                raise RuntimeError("库不可用")

        self.assertFalse(interjection_probe(Broken(), "r@chatroom")())

    def test_unreadable_baseline_means_no_interjection(self):
        class NoBaseline:
            def latest_id(self, room):
                raise RuntimeError("库不可用")

            def recent_rows(self, room, **options):
                return [{"id": 99, "bot_generated": 0, "is_self": 0}]

        self.assertFalse(interjection_probe(NoBaseline(), "r@chatroom")())

    def test_explicit_baseline_overrides_latest_id(self):
        members = FakeMembers(11, [[{"id": 11, "bot_generated": 0, "is_self": 0}]])
        self.assertFalse(interjection_probe(members, "r@chatroom")())  # 默认水位取 latest_id=11
        members = FakeMembers(11, [[{"id": 11, "bot_generated": 0, "is_self": 0}]])
        self.assertTrue(interjection_probe(members, "r@chatroom", baseline=10)())

    def test_magicmock_members_never_report_interjection(self):
        from unittest.mock import MagicMock
        self.assertFalse(interjection_probe(MagicMock(), "r@chatroom")())


if __name__ == "__main__":
    unittest.main()
