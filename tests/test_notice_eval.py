"""合成会话通过真实消息入口，检验程序的接话、答复与回显边界。"""
from contextlib import ExitStack
from dataclasses import replace
import json
import unittest

from tools.notice_eval import BOT, CASES, EDIT, HISTORY, PUBLIC, ROOM, USER, WORKED, Replay
from wxbot_framework.integrations.magpie_tools import MagpieToolsToolError


def select(out, kind, **match):
    return [event for event in out["events"] if event["kind"] == kind
            and all(event.get(key) == value for key, value in match.items())]


class NoticeEvalTests(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        self.session = Replay(resources)

    def run_case(self, name):
        return [self.session.run(turn) for turn in CASES[name]]

    def test_requested_lookup_acknowledges_before_outbound_without_reporting_a_result(self):
        turn = replace(PUBLIC, question="星沙馆周五几点开啊 帮忙上网查一下开门时间")
        output = self.session.run(turn)
        stages = [e["kind"] for e in output["events"] if e["kind"] in ("progress", "tool", "answer")]
        self.assertEqual(stages, ["progress", "tool", "tool", "answer"])
        prompt, = (value for stage, _, value in self.session.model.prompts if stage == "progress")
        state = json.JSONDecoder().raw_decode(prompt)[0]["实际状态"]["公开查询进度"]
        self.assertIn("准备", state)
        self.assertNotIn("已发起", state)

    def test_requested_lookup_outpaces_slow_acknowledgement(self):
        turn = replace(PUBLIC, question="联网搜一下星沙馆周五几点开", fault="late")
        output = self.session.run(turn)
        self.assertEqual([e["text"] for e in select(output, "answer")], [turn.answer])
        self.assertEqual(select(output, "progress"), [])
        self.assertEqual(select(output, "failure"), [])
        self.assertEqual(len(select(output, "model", stage="progress")), 1)

    def test_prepared_notice_stays_private_when_planner_makes_no_tool_request(self):
        def skip_search(*args, **kwargs):
            self.assertTrue(self.session.model.notice_started.wait(2))
            return {"依据": []}

        self.session.model.complete_json = skip_search
        output = self.session.run(replace(PUBLIC, question="上网看看这周五星沙馆开不开"))
        self.assertEqual(len(select(output, "model", stage="progress")), 1)
        self.assertFalse(select(output, "progress"))
        self.assertFalse(select(output, "tool"))
        self.assertFalse(select(output, "failure"))

    def test_three_tools_address_current_request_and_never_count_progress_as_answer(self):
        deliveries = []
        for turn, subject in zip(CASES["different-tools"], ("星沙馆", "集合点", "窗帘"), strict=True):
            with self.subTest(source=turn.source):
                out = self.session.run(turn)
                self.assertEqual(out["delivery"]["progress_count"], 1)
                self.assertEqual(out["delivery"]["answer_parts"], 1)
                self.assertFalse(out["delivery"]["progress_after_answer"])
                events = out["events"]
                progress, = select(out, "progress")
                answer, = select(out, "answer")
                self.assertLess(events.index(progress), events.index(answer))
                self.assertIn(subject, progress["text"])
                deliveries.append(progress["text"])
                draft = [u for tag, _, u in self.session.model.prompts if tag == "progress"][-1]
                self.assertIn(subject, draft)
                self.assertTrue(all(USER not in body for _, body in self.session.sent))
                echoes = select(out, "receipt", verified=True)
                self.assertEqual(len(echoes), len(self.session.sent))
                if turn.source == "edit":
                    self.assertEqual(answer["medium"], "image")
                    self.assertEqual(len(select(out, "tool", stage="image", status="referenced")), 1)
                else:
                    self.assertEqual(answer["text"], turn.answer)
                    self.assertTrue(select(out, status="found", kind="tool" if turn == HISTORY else "state"))
        self.assertEqual(len(set(deliveries)), 3)

    def test_duplicate_notice_is_reworded_before_review_and_image_sent_once(self):
        _, out = self.run_case("changed-task")
        self.assertEqual(len(select(out, "model", stage="progress")), 2)
        self.assertEqual(len(select(out, "judge", stage="noul")), 1)
        self.assertEqual([e["text"] for e in select(out, "progress")], [EDIT.notice])
        self.assertEqual(len(select(out, "tool", stage="image")), 1)
        self.assertEqual(len(select(out, "answer", medium="image")), 1)

    def test_history_and_web_avoid_the_previous_phrase_too(self):
        self.session.run(PUBLIC)
        for before, after in ((PUBLIC, HISTORY), (HISTORY, PUBLIC)):
            out = self.session.run(replace(after, first_candidate=before.notice))
            self.assertEqual(len(select(out, "model", stage="progress")), 2)
            self.assertEqual([e["text"] for e in select(out, "progress")], [after.notice])
            self.assertEqual([e["text"] for e in select(out, "answer")], [after.answer])

    def test_done_tool_does_not_trigger_a_new_notice_or_review_an_expired_draft(self):
        for name, drafts in (("fast-tool", 0), ("late-notice", 1)):
            with self.subTest(scenario=name):
                out, = self.run_case(name)
                self.assertFalse(select(out, "failure"))
                self.assertEqual(len(select(out, "model", stage="progress")), drafts)
                self.assertFalse(select(out, "progress"))
                answer, = select(out, "answer")
                self.assertEqual(answer["text"], PUBLIC.answer)
                cutoff = out["events"].index(answer)
                self.assertFalse([e for e in out["events"][cutoff + 1:] if e["kind"] in ("judge", "tool")])

    def test_search_failure_closes_with_status_and_no_first_answer(self):
        def unavailable(query, **options):
            self.session.model.wait_for_notice()
            raise MagpieToolsToolError("搜索服务报错")

        self.session.model.search = unavailable
        turn = replace(PUBLIC, question="帮我查下图书馆今天几点关门。", lookup="图书馆 今日 闭馆",
                       notice="我看看图书馆今天的公告。", answer="搜索报错了，闭馆时间没查到。")
        out = self.session.run(turn)
        self.assertEqual(out["delivery"]["progress_count"], 1)
        self.assertEqual(out["delivery"]["status_count"], 1)
        self.assertEqual(out["delivery"]["answer_parts"], 0)
        self.assertIsNone(out["delivery"]["first_answer_ms"])
        self.assertEqual(len(select(out, "receipt", verified=True)), 2)
        self.assertEqual(len(select(out, "end", status="no_result")), 1)
        self.assertEqual(len(select(out, "trace", stage="final_notice", purpose="status", status="submitted")), 1)
        status, = select(out, "status")
        self.assertEqual(status["text"], turn.answer)
        facts, = [json.loads(u)["实际状态"] for tag, _, u in self.session.model.prompts if tag == "status"]
        self.assertIn("搜索失败", facts["公开查询状态"])
        followup = self.session.run(replace(CASES["writer-timeout"][1], answer="查了，搜索报错，没核实到。"))
        self.assertFalse(select(followup, "tool"))
        self.assertEqual(followup["delivery"]["status_count"], 1)
        latest = json.loads(self.session.model.prompts[-1][2])["实际状态"]
        self.assertEqual(latest["结果"], facts["公开查询状态"])
        self.assertIn("已结束", latest["联网"])

    def test_history_writer_failure_reports_status_without_counting_an_answer(self):
        turn = replace(HISTORY, fault="writer", answer="我翻到记录了，整理时没连上。")
        out = self.session.run(turn)
        self.assertEqual(len(select(out, "failure", stage="writer", status="timeout")), 2)
        self.assertEqual(len(select(out, "end", status="no_result")), 1)
        self.assertEqual(out["delivery"]["progress_count"], 1)
        self.assertEqual(out["delivery"]["status_count"], 1)
        self.assertEqual(out["delivery"]["answer_parts"], 0)
        self.assertIsNone(out["delivery"]["first_answer_ms"])
        status, = select(out, "status")
        self.assertEqual(status["text"], turn.answer)
        self.assertEqual(len(select(out, "receipt", verified=True)), 2)

    def test_slow_writer_leaves_time_for_one_real_retry_without_counting_status_as_an_answer(self):
        from io import BytesIO
        from unittest.mock import patch

        from ajie.fields import FIELDS
        from wxbot_framework.integrations.llm import LLMClient
        from wxbot_framework.integrations.reply_budget import CURRENT

        turn = CASES["short-chat"][0]
        client = LLMClient({"api_key": "fixture", "base_url": "http://127.0.0.1",
                            "chat_timeout_seconds": FIELDS["llm.chat_timeout_seconds"]["default"]})
        self.session.model.complete_text = client.complete_text
        waits = []

        def respond(request, timeout):
            budget = CURRENT.get()
            waits.append(timeout)
            # 推进这条艾特的时钟，首轮耗尽单次上限，下一轮需要 11 秒。
            before = budget._clock
            needed = timeout if len(waits) == 1 else 11
            budget._clock = lambda: before() + min(needed, timeout)
            if needed >= timeout:
                raise TimeoutError
            return BytesIO(json.dumps({"choices": [{"message": {"content": turn.answer}}]}).encode())

        with patch("wxbot_framework.integrations.llm.urlopen", respond):
            out = self.session.run(turn)
        self.assertEqual(len(waits), 2)
        self.assertEqual(waits[0], 75)
        self.assertGreater(waits[1], 11)
        self.assertLessEqual(waits[1], 15)
        self.assertEqual([event["text"] for event in select(out, "answer")], [turn.answer])
        self.assertEqual(out["delivery"]["status_count"], 0)
        self.assertEqual(len(select(out, "receipt", verified=True)), 1)

    def test_writer_timeout_and_followup_report_one_known_outcome_without_searching_again(self):
        failed, followup = self.run_case("writer-timeout")
        self.assertEqual(len(select(failed, "failure", stage="writer", status="timeout")), 2)
        self.assertEqual(len(select(failed, "end", status="timeout")), 1)
        self.assertEqual(len(select(failed, "trace", stage="final_notice", purpose="status", status="submitted")), 1)
        self.assertEqual(failed["delivery"]["progress_count"], 1)
        self.assertEqual(failed["delivery"]["answer_parts"], 0)
        self.assertEqual(failed["delivery"]["status_count"], 1)
        self.assertIsNone(failed["delivery"]["first_answer_ms"])
        self.assertFalse(select(followup, "tool"))
        self.assertEqual([e["stage"] for e in select(followup, "model")], ["status"])
        self.assertEqual(followup["delivery"]["status_count"], 1)
        self.assertEqual(len(select(followup, "trace", stage="notice", purpose="status", status="submitted")), 1)
        facts = [json.loads(u)["实际状态"] for tag, _, u in self.session.model.prompts if tag == "status"]
        self.assertEqual(facts[0], facts[1])
        self.assertIn("超时", facts[0]["结果"])
        self.assertIn("已发起", facts[0]["联网"])
        self.assertIn("已结束", facts[0]["联网"])

    def test_edit_timeout_closes_after_receipt_without_fabricating_an_image(self):
        out, = self.run_case("image-timeout")
        self.assertEqual(out["delivery"]["progress_count"], 1)
        self.assertEqual([e["medium"] for e in select(out, "status")], ["text"])
        self.assertFalse(select(out, "answer"))
        self.assertEqual(len(select(out, "failure", stage="image")), 1)
        self.assertEqual(len(select(out, "trace", stage="final_notice", purpose="status", status="submitted")), 1)
        status = json.loads(self.session.model.prompts[-1][2])["实际状态"]
        self.assertIn("超时", status["结果"])

    def test_voice_unavailable_sends_original_as_text_once(self):
        out, = self.run_case("voice-fallback")
        self.assertEqual(len(select(out, "tool", stage="voice", status="failed")), 1)
        self.assertEqual([e["text"] for e in select(out, "answer", medium="text")],
                         [CASES["voice-fallback"][0].answer])
        self.assertEqual(len(select(out, "receipt", verified=True)), 1)
        self.assertFalse(select(out, "model"))

    def test_acknowledged_failure_closes_even_if_explaining_model_is_unavailable(self):
        for turn in CASES["no-status-model"]:
            with self.subTest(source=turn.source):
                out = self.session.run(turn)
                self.assertEqual(len(select(out, "failure", stage="status")), 1)
                self.assertEqual(len(select(out, "progress")), 1)
                status = json.loads(self.session.model.prompts[-1][2])["实际状态"]
                self.assertEqual([e["text"] for e in select(out, "status")], [status["结果"]])
                self.assertFalse(select(out, "answer"))
                self.assertIsNone(out["delivery"]["first_answer_ms"])
                self.assertNotRegex(status["结果"], "最后阶段|正文|LLM")
                self.assertIn("超时", status["结果"])
                self.assertEqual(len(select(out, "receipt", verified=True)), 2)

    def test_unannounced_failure_does_not_send_a_machine_status(self):
        turn = replace(CASES["no-status-model"][0], notice="")
        out = self.session.run(turn)
        self.assertFalse(select(out, "progress"))
        self.assertFalse(select(out, "answer"))
        result, = select(out, "status")
        self.assertIn("超时", result["text"])
        self.assertNotRegex(result["text"], "最后阶段|正文|LLM|模型")
        self.assertEqual(len(select(out, "receipt", verified=True)), 1)
        self.assertEqual(len(select(out, "trace", stage="final_notice", purpose="status", status="submitted")), 1)
        self.assertIsNone(out["delivery"]["first_answer_ms"])

    def test_image_submission_uncertainty_is_preserved_with_no_resend(self):
        out, = self.run_case("image-unconfirmed")
        self.assertEqual(len(select(out, "submission", medium="image", status="unconfirmed")), 1)
        self.assertEqual(len(select(out, "progress")), 1)
        result, = select(out, "status")
        self.assertFalse(select(out, "answer"))
        self.assertEqual(result["medium"], "text")
        self.assertIn("已生成", result["text"])
        self.assertIn("未确认", result["text"])
        self.assertNotIn("失败", result["text"])

    def test_submission_without_echo_does_not_become_confirmed_context(self):
        out, = self.run_case("no-echo")
        self.assertEqual(len(select(out, "answer", status="submitted")), 1)
        self.assertFalse(select(out, "receipt"))
        number, _ = self.session.sent[0]
        self.assertFalse(self.session.members.context_text(ROOM, number))

    def test_confirmed_long_reply_retains_last_step_and_praise_needs_no_authorship_warning(self):
        solved, praise = self.run_case("confirmed-praise")
        parts = [e["text"] for e in select(solved, "answer")]
        self.assertGreater(len(parts), 1)
        self.assertEqual("\n".join(parts), WORKED)
        self.assertEqual(len(select(solved, "receipt", verified=True)), len(parts))
        _, system, body = self.session.model.prompts[-1]
        self.assertIn('"role": "assistant"', body)
        self.assertIn(parts[-1], body)
        self.assertNotIn("具体作者未知", system)
        self.assertNotIn("手发", system)
        self.assertIn("被夸", system)
        self.assertEqual([e["stage"] for e in select(praise, "model")], ["writer"])
        self.assertFalse(select(praise, "judge", stage="noul"))

    def test_unattributed_self_message_keeps_its_unknown_origin(self):
        self.session.input("明天带书来。", BOT, dispatch_to_plugins=False)
        self.session.run(CASES["confirmed-praise"][1])
        _, system, body = self.session.model.prompts[-1]
        self.assertIn("具体作者未知", body)
        self.assertNotIn("具体作者未知", system)
        self.assertIn("明天带书来。", body)
        self.assertNotIn('"role": "assistant"', body)

    def test_short_conversation_and_given_premise_use_one_writer_without_external_tools(self):
        for turn in CASES["short-chat"] + CASES["given"]:
            with self.subTest(question=turn.question):
                out = self.session.run(turn)
                self.assertEqual([e["stage"] for e in select(out, "model")], ["writer"])
                self.assertFalse(select(out, "progress"))
                self.assertFalse(select(out, "tool"))
                self.assertEqual([e["text"] for e in select(out, "answer")], [turn.answer])
                self.assertIn("动手建议", self.session.model.prompts[-1][1])
                if turn.source == "chat-only":
                    self.assertFalse(select(out, "judge", stage="noul"))
        self.assertIn("按给定前提分析", self.session.model.prompts[-1][2])

    def test_uncertain_continuation_keeps_correction_and_search_review(self):
        self.session.run(PUBLIC)
        reply = replace(CASES["short-chat"][1], source="chat", question="你之前说的那个时间对吗？")
        out = self.session.run(reply)
        self.assertGreaterEqual(len(select(out, "judge", stage="noul")), 2)

    def test_mixed_votes_do_not_override_web_or_history_requirements(self):
        ordinary = self.session.model.choices

        def disagree(state, questions, **options):
            votes = ordinary(state, questions, **options)
            if "available_source" in votes:
                votes["available_source"] = {"ambient": 1.0}
            return votes

        self.session.model.choices = disagree
        for turn in (PUBLIC, HISTORY):
            out = self.session.run(turn)
            self.assertEqual(len(select(out, "progress")), 1)
            self.assertTrue(select(out, "tool"))
            self.assertEqual([e["text"] for e in select(out, "answer")], [turn.answer])
