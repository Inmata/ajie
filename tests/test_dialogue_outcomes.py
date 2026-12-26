"""群聊正文、预览、工具进度与终态在真实插件入口的离线回归。"""
import json
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timezone
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

import test_mention_chat as chat
import test_proactive_chat as proactive
import test_web_search_contract as web
from plugins.mention_chat import Plugin
from wxbot_framework.conversation.answer_material import recent_dialogue
from wxbot_framework.conversation.planner import build_speak_context, generate_proactive
from wxbot_framework.conversation.reply_review import repeated_action
from wxbot_framework.conversation.slow_replies import SlowReplies
from wxbot_framework.conversation.turns import recent_exchange
from wxbot_framework.integrations.llm import LLMTimeoutError
from wxbot_framework.integrations.reply_budget import CURRENT, ReplyExpired, remaining


class HistoryPreviewTests(TestCase):
    def test_long_answer_keeps_the_actual_conclusion_when_someone_praises_it(self):
        now = datetime.now(timezone.utc)
        conclusion = "−17.65 ℃，所以要另外加热。"
        long_answer = "代入参数。" + "推导" * 146 + "合计=" + conclusion
        rows = [
            dict(sender_id="a", text="温度是多少？", received_at=now),
            dict(sender_id="bot", text="先看温差。", bot_generated=True, received_at=now),
            dict(sender_id="bot", text=long_answer, bot_generated=True, received_at=now),
            dict(sender_id="b", text="你讲得真好。", received_at=now),
        ]
        context = build_speak_context(rows, now=now)
        history = [{**row, "received_at": now.isoformat()} for row in rows]
        _, exchange = recent_exchange(history, now, verified_only=True)
        recent = recent_dialogue(SimpleNamespace(history=history))
        for view, limit in ((context.lines[2][2], 300), (recent[2]["内容"], 300), (exchange, 220)):
            self.assertIn("代入参数", view)
            self.assertIn("预览", view)
            self.assertTrue(view.endswith(conclusion))
            self.assertLessEqual(len(view), limit)
        writer = Mock()
        writer.complete_json.return_value = {"speak": True, "text": "那就好"}
        self.assertEqual(generate_proactive(writer, context.lines).text, "那就好")
        self.assertIn(conclusion, writer.complete_json.call_args.args[1])
        self.assertEqual(rows[2]["text"], long_answer)

    def test_actual_abrupt_ending_is_not_filled_in(self):
        now = datetime.now(timezone.utc)
        rows = [dict(sender_id="bot", text="式子" * 220 + "合计 =", bot_generated=True, received_at=now)]
        self.assertTrue(build_speak_context(rows, now=now).lines[0][2].endswith("合计 ="))


class CurrentOnlyTests(TestCase):
    def test_disabled_history_uses_current_text_and_inline_quote_alone(self):
        members = chat.FakeMembers()
        members.history_enabled = False
        members.conversation_snapshot = Mock(side_effect=AssertionError("不应读取历史快照"))
        members.recent_rows = Mock(side_effect=AssertionError("不应读取群历史"))
        ctx = chat.FakeCtx(members, "合计六个。")
        ctx.config = {"contextual_routing": True}
        ctx.personality_guard = lambda state: nullcontext()
        ctx.llm = ctx.client
        sent = Event()
        ctx.reply_at = Mock(side_effect=lambda *args, **kw: sent.set() or True)
        plugin = Plugin()
        plugin.on_load(ctx)
        self.addCleanup(plugin.on_unload, ctx)
        message = chat.mention("一共几个？")
        message = replace(message, data={**message.data, "quote": {"name": "甲", "text": "两包，每包三个。", "ref_type": "1"}})
        plugin.on_message(replace(message, chat_id="another_room"), ctx)
        plugin.on_message(replace(message, is_self=True), ctx)
        plugin.on_message(chat.mention("别回复"), ctx)
        plugin.on_message(message, ctx)
        self.assertTrue(sent.wait(2))
        self.assertEqual(ctx.completions, 1)
        self.assertEqual(ctx.reply_at.call_args.args, (message, "合计六个。"))
        self.assertIn("一共几个", ctx.last_user)
        self.assertIn("两包，每包三个", ctx.last_user)
        members.conversation_snapshot.assert_not_called()
        members.recent_rows.assert_not_called()
        ctx.knowledge.search.assert_not_called()


class ActionEvidenceTests(TestCase):
    def test_repeat_needs_a_matching_submission_in_the_same_visible_room(self):
        h = proactive.PlusOneTests()
        h.setUp()
        self.addCleanup(h.doCleanups)
        self.addCleanup(h.tearDown)
        h.enqueue("周末见")
        h.enqueue("周末见", proactive.daily.OTHER)
        self.assertEqual(h.consider_due(), [True])
        question = h.message("为什么跟着发了？", sequence=3)
        h.store.record(question)
        snapshot = h.store.conversation_snapshot(question)
        action = repeated_action(h.store, snapshot)
        self.assertEqual(action["已提交的文字"], "周末见")
        self.assertIn("两位不同群友", action["触发情况"])
        self.assertIsNone(repeated_action(h.store, snapshot, "another_quote"))
        self.assertIsNone(repeated_action(h.store, replace(snapshot, generation=snapshot.generation+1)))
        self.assertIsNone(repeated_action(h.store, replace(snapshot, room=proactive.daily.OTHER_ROOM)))
        self.assertIsNone(repeated_action(h.store, replace(snapshot, history=())))


class TaskControlTests(TestCase):
    def setUp(self):
        self.plugin = Plugin()
        self.ctx = chat.FakeCtx(chat.FakeMembers(), "正文")
        self.ctx.config, self.ctx.llm = {}, self.ctx.client
        self.ctx.feature_enabled = lambda name, *, room: False
        self.plugin.on_load(self.ctx)
        self.addCleanup(self.plugin.on_unload, self.ctx)

    def accept(self, ref, sender):
        msg = replace(chat.mention("问题"), trace_ref=ref, sender_id=sender)
        return self.plugin._wait.accept(msg, self.ctx, 60)

    def test_cancel_closes_the_selected_round_and_leaves_others_sendable(self):
        p = self.plugin
        first = self.accept("one", "alpha")
        second = self.accept("two", "beta")
        self.assertEqual(p.cancellable_tasks(), {"one", "two"})
        self.assertFalse(p.cancel_task(""))
        self.assertTrue(p.cancel_task("one"))
        with self.assertRaises(ReplyExpired), first.delivery():
            self.fail("取消后的旧正文进入发送")
        self.assertEqual(first.reply_state.reason, "operator_cancelled")
        third = self.accept("three", "alpha")
        self.assertFalse(p.cancel_task("one"))
        with second.delivery():
            self.assertFalse(p.cancel_task("two"))
        self.assertFalse(p.cancel_task("two"))
        self.assertEqual(p.cancellable_tasks(), {"three"})
        with third.delivery():
            third.submitted()
        self.assertFalse(p.cancel_task("three"))
        self.assertEqual(p.cancellable_tasks(), set())

    def test_disabled_during_media_route_or_supersession_and_removed_on_finish(self):
        p = self.plugin
        old = self.accept("past", "alpha")
        old.reply_state.successor = 35
        media = self.accept("media", "beta")
        media.reply_state.cancellable = False
        self.accept(None, "gamma")
        completed = self.accept("done", "delta")
        list(p._wait.wrap((v for v in ()), completed))
        self.assertFalse(p.cancellable_tasks())
        for ref in ("past", "media", "done"):
            self.assertFalse(p.cancel_task(ref))

    def test_cancellation_at_the_plugin_entry_drops_an_already_written_draft(self):
        p, ctx = self.plugin, self.ctx
        seen = []
        done = Event()

        def cancel_before_guard(_):
            seen.append(p.cancel_task("draft"))
            done.set()

        ctx.before_guard = cancel_before_guard
        p.on_message(replace(chat.mention("在忙吗？"), trace_ref="draft"), ctx)
        self.assertTrue(done.wait(3))
        self.assertEqual(seen, [True])
        self.assertEqual(ctx.sent, [])
        self.assertFalse(p.cancellable_tasks())

    def test_a_successor_or_withdrawal_suppresses_the_old_status_even_after_progress(self):
        wait = self.plugin._wait
        wait.status.submit = Mock()
        for reason in ("superseded", "withdrawn"):
            budget = self.accept(reason, "alpha")
            budget.reply_state.lookups.add("public")
            budget.reply_state.notice = "submitted"
            if reason == "superseded":
                budget.recovery_valid = False
                budget.reply_state.successor = 36
            else:
                budget.authorization_current = lambda strict: False
            wait.finish(budget, "查询中断", quiet=True)
            self.assertEqual(budget.reply_state.reason, reason)
        wait.status.submit.assert_not_called()


class ToolClosureTests(TestCase):
    def setUp(self):
        h = self.h = web.SearchContracts()
        h.setUp()
        self.addCleanup(h.doCleanups)
        slow = h.f.plugin._slow = SlowReplies(h.f.ctx.logger)
        self.addCleanup(slow.close)

    def test_given_premise_overrides_ambient_public_topic_but_explicit_verification_still_searches(self):
        h = self.h
        h.public_turn("南馆 开放日 公告", web.OPEN)
        h.model.topics = ((web.OPEN, web.OPEN),)
        select = h.model.choices
        requests = []

        def judge(state, questions, **options):
            choices = select(state, questions, **options)
            if "available_source" in questions:
                requests.append(questions["available_source"][1])
                choices["available_source"] = {"given": .99, "lookup": .01}
            return choices

        h.model.choices = judge
        h.say("假定南馆今天闭馆，按这个前提安排下午参观顺序。")
        self.assertFalse(h.web.queries)
        self.assertIn("假设", requests[0]["given"])
        self.assertTrue(any("保留条件" in prompt for prompt in h.model.write_inputs))
        h.model.choices = select
        h.say("查一下南馆本周五开放的官方公告。")
        self.assertTrue(h.web.queries)

    def test_other_topic_invalidates_resending_but_does_not_silence_a_promised_search(self):
        h = self.h
        notified, released = Event(), Event()
        h.on_send = lambda _: notified.set() if h.purpose.get() == "progress" else None
        h.public_turn("北园 本周五公告", lambda query: web.OPEN if released.wait(4) else "")
        h.model.topics = ((web.OPEN, web.OPEN),)
        write = h.model.complete_text

        def timeout(system, payload, **options):
            if web.OPEN in payload:
                raise LLMTimeoutError("离线模拟")
            return write(system, payload, **options)

        h.model.complete_text = timeout
        message = h.say("查一下北园周五开不开。", wait=False)
        try:
            self.assertTrue(notified.wait(3))
            h.f.plugin._wait.new_question(replace(message, text="晚饭吃什么？", received_at=monotonic()))
        finally:
            released.set()
        h.flush()
        self.assertEqual([kind for *_, kind in h.sent], ["progress", "status"])
        self.assertFalse(h.answers())
        self.assertIn("超时", h.sent[-1][2])
        self.assertNotIn(web.OPEN, h.sent[-1][2])

    def test_started_search_then_two_writer_timeouts_closes_and_answers_followup_from_evidence(self):
        h = self.h
        notified = Event()
        h.on_send = lambda _: notified.set() if h.purpose.get() == "progress" else None
        h.public_turn("北园 本周五开放时间", lambda q: web.OPEN if notified.wait(3) else "")
        h.model.topics = ((web.OPEN, web.OPEN),)
        notices, final, writes = [], [], []
        judge = h.model.noul

        def assess(state, questions, **options):
            if "机器人刚才的答复" in state and "新的发言" in state:
                return [.99]
            return judge(state, questions, **options)

        def write(system, payload, **options):
            if payload.startswith('{"群友原话"'):
                data = json.JSONDecoder().raw_decode(payload)[0]
                facts = data["实际状态"]
                if "公开查询进度" in facts:
                    notices.append(data["群友原话"])
                    return "我核对下北园周五的开放时间。"
                final.append(facts)
                return "刚才检索发出去了，写答复超时了。" if len(final) == 1 else "能查，刚才那次已经结束了。"
            budget = CURRENT.get()
            writes.append((remaining(120), budget.deadline-budget.clock()))
            raise LLMTimeoutError("离线模拟")

        h.model.complete_text = write
        h.model.noul = assess
        with self.assertLogs("wxbot_framework.integrations.reply_measure", level="INFO") as captured:
            h.say("帮我查北园本周五开放时间。")
        self.assertTrue(notified.is_set())
        self.assertEqual(len(writes), 2)
        self.assertTrue(all(wall-left > 9 for left, wall in writes))
        self.assertEqual([kind for *_, kind in h.sent], ["progress", "status"])
        self.assertFalse(h.answers())
        self.assertIn("北园", notices[0])
        self.assertIn("超时", final[0]["结果"])
        self.assertIn("已发起", final[0]["联网"])
        records = [json.loads(entry.getMessage().split(" ", 1)[1]) for entry in captured.records]
        closed = [r for r in records if r["kind"] == "turn_closed"]
        self.assertEqual([(r["reason"], r["progress"]) for r in closed], [("timeout", "submitted")])
        self.assertEqual([(r["role"], r["status"], r["source_id"], r["final"]) for r in records
                          if r["kind"] == "turn_notice"], [("status", "submitted", closed[0]["source_id"], True)])
        self.assertEqual(sum(r["kind"] == "stage" and r["stage"] == "写回复" for r in records), 2)
        queries = list(h.web.queries)
        h.say("所以你根本没有检索能力吗？")
        self.assertEqual(h.web.queries, queries)
        self.assertEqual(final, [final[0], final[0]])
        self.assertIn("结束", h.sent[-1][2])
