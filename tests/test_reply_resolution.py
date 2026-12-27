"""直接艾特等待截止时，验证文字入口、延迟队列与最终回执。全部使用临时成员库。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
import json
from pathlib import Path

from support.media import bind_media
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from plugins.mention_chat import Plugin
from plugins.mention_chat.direct_address import restricted_answer
from plugins.mention_chat.reply_delivery import ReplyDelivery
from plugins.mention_chat.reply_turn import ReplyTurn
from support.empty_database import empty_database
from tempfile import TemporaryDirectory
from support import wait_for
from wxbot_framework.conversation.members import MemberStore
from wxbot_framework.conversation.reply_wait import ReplyWait
from wxbot_framework.conversation.slow_replies import SlowReplies
from wxbot_framework.conversation.status_replies import StatusReplies
from wxbot_framework.conversation.turns import turn_key
from wxbot_framework.conversation.utterance import QA
from wxbot_framework.integrations.llm import LLMContentBlocked, LLMTimeoutError
from wxbot_framework.integrations.reply_budget import CURRENT, ReplyDraft
from wxbot_framework.integrations.reply_measure import DELIVERY_PURPOSE
from wxbot_framework.messaging.text_receipts import PendingText
from wxbot_framework.sdk import Message, PluginContext, ServiceFacade


class DeliveryFixture(TestCase):
    history_enabled = True

    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        room = "112@chatroom"
        (root / "members.db").write_bytes(empty_database())
        config = root / "members.json"
        config.write_text(json.dumps({"database_file": "members.db", "history_enabled": self.history_enabled,
                                      "daily_clear": False, "groups": {room: []}}), encoding="utf-8")
        self.members = MemberStore(config, "wxid_bot")
        self.members.initialize()
        self.addCleanup(self.members.close)
        self.calls = []
        self.targets = []
        self.backend = SimpleNamespace(session_id="offline", send_at_text=self.send, stop=lambda: None,
                                       send_text=lambda room, text: self.send(room, text, ()))
        service = ServiceFacade(text_delay={"enabled": False})
        service.bind(self.backend)
        self.addCleanup(service.close)
        self.ctx = PluginContext("chat", {}, service, {"group.text.mention"}, member_store=self.members)
        self.service = service
        self.plugin = Plugin()
        self.message = Message("@机器人 请核对时间", room, sender_id="wxid_one", sequence=1, is_group=True,
                               session_id="offline", data={"at_members": ["wxid_bot"], "native_message_id": "3121"})
        self.members.record(self.message)

    def send(self, room, text, mentions):
        self.calls.append((DELIVERY_PURPOSE.get(), text.split("\n", 1)[-1]))
        self.targets.append((room, tuple(mentions)))
        return True

    @staticmethod
    def timeout(*args, **kwargs):
        raise LLMTimeoutError("仅测试，禁止向群内展示")


class CurrentMessageTests(DeliveryFixture):
    history_enabled = False

    def setUp(self):
        super().setUp()
        self.message = replace(self.message, text="@机器人\u2005请核对时间",
                               data={**self.message.data, "is_at_self": True})
        self.ctx._llm = SimpleNamespace(complete_text=self.timeout)
        self.plugin.on_load(self.ctx)
        self.addCleanup(self.plugin.on_unload, self.ctx)

    def deliver(self, message):
        self.plugin.on_message(message, self.ctx)
        wait_for(lambda: not self.plugin.has_pending_callbacks())

    def test_live_name_reaches_typed_and_spoken_calls_alongside_aliases(self):
        requests = []

        def write(system, user, **options):
            requests.append((system, user))
            return "明天见。"

        self.ctx._llm.complete_text = write
        self.plugin.aliases = ("值班员",)
        self.members.persona = {"name": "小汐"}
        for sequence, text in enumerate(("@小汐 明天见", "小汐，明天见", "@值班员 明天见"), 1):
            self.deliver(replace(self.message, text=text, sequence=sequence, data={"native_message_id": str(sequence)}))
        self.assertEqual(self.calls, [("answer", "明天见。")] * 3)
        for system, user in requests:
            self.assertIn("自称「小汐」", system)
            self.assertIn("明天见", user)
            self.assertNotIn("小汐", user)
        self.members.persona = {"name": "阿宁"}
        self.deliver(replace(self.message, text="@小汐 在吗", data={}))
        self.deliver(replace(self.message, text="@阿宁 在吗", data={"at_members": ["wxid_two"]}))
        self.assertEqual(len(self.calls), 3)
        self.deliver(self.message)
        self.assertEqual(len(self.calls), 4)
        self.assertIn("自称「阿宁」", requests[-1][0])

    def test_creator_and_friend_stay_distinct_without_group_history(self):
        from wxbot_framework.authorization import LOCAL_EDITOR
        from wxbot_framework.memory.knowledge import KnowledgeStore
        knowledge = KnowledgeStore(self.members)
        room, author = self.message.chat_id, self.message.sender_id
        self.members.set_creator(room, knowledge.link(room, author, "甲作者", LOCAL_EDITOR, create_if_missing=True))
        self.members.set_close_friend(room, knowledge.link(room, "wxid_two", "乙好友", LOCAL_EDITOR, create_if_missing=True))
        prompts = []

        def write(system, user, **options):
            prompts.append((system, user))
            return "周六上午。"

        self.ctx._llm.complete_text = write
        for i, sender in enumerate((author, "wxid_two", "wxid_three"), 1):
            self.deliver(replace(self.message, sender_id=sender, sequence=i,
                                 data={**self.message.data, "native_message_id": str(3200 + i)}))
        self.assertEqual(len(prompts), 3)
        self.assertIn("当前发言人是 甲作者 本人", prompts[0][1])
        self.assertIn("当前发言人是另一位群友", prompts[1][1])
        self.assertIn("当前发言人是另一位群友", prompts[2][1])
        self.assertEqual(["当前对话关系" in system for system, _ in prompts], [False, True, False])
        self.assertEqual(len(self.calls), 3)
        self.assertIsNone(self.members.connection().execute("SELECT 1 FROM messages LIMIT 1").fetchone())

    def test_new_turn_suppresses_only_own_late_failure_notice(self):
        self.ctx._jev = SimpleNamespace(noul=lambda *args, **kw: [.99, .01])
        for i, sender in enumerate((self.message.sender_id, "wxid_two")):
            self.calls.clear()
            begun, release = Event(), Event()
            requests = []

            def write(system, user, **options):
                requests.append(user)
                if len(requests) <= 2:
                    self.timeout()
                if len(requests) == 3:
                    begun.set()
                    release.wait(5)
                    return "刚才那条等超时了。"
                return "周六上午。"

            self.ctx._llm.complete_text = write
            first = replace(self.message, sequence=2*i+1, data={**self.message.data, "native_message_id": str(3300+2*i)})
            second = replace(self.message, sequence=2*i+2, sender_id=sender, text="@机器人\u2005那周末呢",
                             data={**self.message.data, "native_message_id": str(3301+2*i)})
            self.plugin.on_message(first, self.ctx)
            try:
                self.assertTrue(begun.wait(3))
                self.plugin.on_message(second, self.ctx)
                wait_for(lambda: bool(self.calls))
                self.assertEqual(self.calls, [("answer", "周六上午。")])
                self.assertEqual(len(requests), 4)
                self.assertIn("那周末呢", requests[-1])
            finally:
                release.set()
            wait_for(lambda: not self.plugin.has_pending_callbacks())
            self.assertEqual([role for role, _ in self.calls], ["answer"] if not i else ["answer", "status"])

    def test_writer_and_status_timeout_close_once_without_storing_text(self):
        self.deliver(self.message)
        self.deliver(replace(self.message, sequence=2))
        self.assertEqual([role for role, _ in self.calls], ["status"])
        self.assertIn("超时", self.calls[0][1])
        self.assertNotIn("仅测试", self.calls[0][1])
        self.ctx._llm.complete_text = lambda *args, **kw: "周六上午。"
        self.deliver(replace(self.message, sequence=3, data={**self.message.data, "native_message_id": "3122"}))
        self.assertEqual(self.calls[1:], [("answer", "周六上午。")])
        self.assertEqual(self.targets, [(self.message.chat_id, (self.message.sender_id,))] * 2)
        for table in ("messages", "reply_receipts", "outbound_attempts"):
            self.assertIsNone(self.members.connection().execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone())

    def test_blocked_question_is_not_repeated_to_status_writer(self):
        requests = []

        def write(system, user, **options):
            requests.append(user)
            if len(requests) == 1:
                raise LLMContentBlocked("仅测试")
            return "刚才那句被过滤了。"

        self.ctx._llm.complete_text = write
        self.ctx._jev = SimpleNamespace(noul=lambda *args, **kw: [.99, .01])
        self.deliver(self.message)
        self.assertEqual(len(requests), 2)
        self.assertIn("核对时间", requests[0])
        self.assertNotIn("核对时间", requests[1])
        self.assertEqual(self.calls, [("status", "刚才那句被过滤了。")])

    def test_withdrawal_during_writing_stops_answer_and_timeout_notice(self):
        writes = []
        for number, timeout in (("3121", False), ("3122", True), ("3123", False)):
            def write(*args, **kwargs):
                writes.append(number)
                self.members.turns.invalidate_dialogues(self.message.chat_id, revoked_number=number)
                if timeout:
                    self.timeout()
                return "你这是瞎编的。" if number == "3123" else "周六上午。"

            self.ctx._llm.complete_text = write
            self.deliver(replace(self.message, data={**self.message.data, "native_message_id": number}))
            self.assertEqual(self.calls, [])
        self.assertEqual(writes, ["3121", "3122", "3123"])

    def test_typing_does_not_consume_the_retried_answers_deadline(self):
        from test_text_pacing import RecordingCancel
        from wxbot_framework.messaging.pacing import TextSendDelay
        self.service.text_delay = TextSendDelay.from_config({"min_seconds": 1, "max_seconds": 1})
        self.service._cancel = timer = RecordingCancel()
        requests = []

        def write(*args, **kwargs):
            budget = CURRENT.get()
            requests.append(budget)
            if len(requests) == 1:
                budget._clock = lambda: budget.arrived + 75
                self.timeout()
            budget._clock = lambda: budget.arrived + 80 + sum(timer.waits)
            return "长" * 300

        self.ctx._llm.complete_text = write
        self.deliver(self.message)
        self.assertEqual(len(requests), 2)
        self.assertEqual(self.calls, [("answer", "长" * 300)])
        self.assertLess(requests[-1].clock(), requests[-1].deadline)

    def test_expiry_in_send_queue_drops_unsent_answer_but_does_not_deny_sent_pieces(self):
        for count in (0, 1):
            self.calls.clear()
            def expire(text):
                if len(self.calls) == count and DELIVERY_PURPOSE.get() == "answer":
                    budget = CURRENT.get()
                    budget.deadline = budget.clock() - 1
                return 0
            self.service.text_delay = SimpleNamespace(seconds_for=expire, maximum_for=lambda text: 0)
            self.ctx._jev = SimpleNamespace(noul=lambda *args, **kw: [.99, .01])
            self.ctx._llm.complete_text = lambda system, user, **kw: (
                "刚才等太久了，没发出去。" if "实际状态" in user else "甲" * 500)
            self.deliver(replace(self.message, sequence=count + 1, data={**self.message.data,
                                  "native_message_id": str(3550 + count)}))
            self.assertEqual([role for role, _ in self.calls], ["answer"] if count else ["status"])

    def test_delayed_confirmation_keeps_the_piece_in_memory_only(self):
        pending = PendingText(self.message.chat_id, "周六上午。", (self.message.sender_id,), self.message.received_at)
        self.backend.send_at_text = lambda *args: pending
        self.assertIs(self.ctx.reply_at(self.message, pending.content), pending)
        self.assertIsNotNone(pending.piece)
        pending.confirm()
        self.assertTrue(pending.confirmed)
        self.assertIsNone(self.members.connection().execute("SELECT 1 FROM reply_receipts LIMIT 1").fetchone())


class ResolutionTests(DeliveryFixture):
    def setUp(self):
        super().setUp()
        self.ctx.llm_for = lambda *args, **kwargs: SimpleNamespace(complete_text=self.timeout)
        self.status = StatusReplies(self.ctx.logger)
        self.addCleanup(self.status.close)
        self.plugin.members = self.members
        self.plugin.room_state = None
        self.wait = self.plugin._wait = ReplyWait(self.status, delivery_guard=self.plugin._delivery_guard)
        self.addCleanup(self.wait.close)

    def accept(self, *, expected=True):
        return self.wait.accept(self.message, self.ctx, 90, expected=expected)

    def draft(self):
        budget = self.accept()
        budget.stage = "准备发送文字"
        budget.ready = ReplyDraft(0, "在周六上午。", None)
        return budget

    def test_expiry_during_backend_send_never_submits_a_second_copy(self):
        pending = PendingText(self.message.chat_id, "在周六上午。", (self.message.sender_id,), self.message.received_at)
        for result in (True, False, pending):
            with self.subTest(receipt=result), ThreadPoolExecutor(1) as pool:
                budget = self.draft()
                self.calls.clear()
                closing = []

                def sending(*args):
                    self.send(*args)
                    if not closing:
                        closing.append(pool.submit(self.wait.finish, budget, "超时", quiet=True, expired=True))
                        wait_for(lambda: budget.closed)
                    return result

                self.backend.send_at_text = sending
                token = CURRENT.set(budget)
                try:
                    self.ctx.reply_at(self.message, budget.ready.text, delivery_guard=budget.delivery)
                finally:
                    CURRENT.reset(token)
                closing[0].result(timeout=2)
                self.assertEqual(self.calls, [("answer", "在周六上午。")])
                self.assertEqual(budget.sent, bool(result))
                self.assertTrue(budget.attempted)
        pending.confirm()
        self.wait.finish(budget, "尾部回执晚到")
        self.assertEqual(len(self.calls), 1)
        row = self.members.connection().execute(
            "SELECT status,source_id FROM reply_receipts ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(tuple(row), ("submitted", budget.source_id))

    def test_deadline_can_deliver_a_current_unsent_draft_once(self):
        budget = self.draft()
        self.wait.finish(budget, "准备发送时截止", quiet=True, expired=True)
        self.wait.finish(budget, "原来的写回复线程也退出", quiet=True)
        self.assertEqual(self.calls, [("answer", "在周六上午。")])
        self.assertTrue(budget.sent and budget.attempted)
        self.assertEqual(budget.reply_state.reason, "draft_submitted")

    def test_backend_io_error_while_sending_draft_does_not_escape_deadline_worker(self):
        def disconnected(*args):
            self.send(*args)
            raise OSError("连接已断开")

        self.backend.send_at_text = disconnected
        budget = self.draft()
        self.wait.finish(budget, "到期", quiet=True, expired=True)
        self.assertTrue(budget.attempted)
        self.assertEqual(budget.reply_state.reason, "draft_unconfirmed")
        self.assertEqual(self.calls, [("answer", "在周六上午。")])

    def test_queued_direct_question_times_out_once_and_never_runs_late(self):
        queue = SlowReplies(self.ctx.logger)
        self.addCleanup(queue.close)
        release, started = Event(), Event()

        def occupied():
            started.set()
            release.wait(5)
            yield

        ran = Event()

        def answer():
            ran.set()
            yield

        key = turn_key(self.message)
        self.assertTrue(queue.handoff(key, occupied()))
        try:
            self.assertTrue(started.wait(2))
            budget = self.accept()
            self.assertTrue(queue.queue_if_active(key, lambda: self.wait.wrap(answer(), budget)))
            budget.deadline = budget.clock() - 1
            wait_for(lambda: budget.closed and not self.status.busy())
        finally:
            release.set()
        wait_for(lambda: not queue.busy() and not self.status.busy())
        self.assertFalse(ran.is_set())
        self.assertEqual(budget.reply_state.reason, "queue_expired")
        self.assertEqual([role for role, _ in self.calls], ["status"])
        self.assertFalse(budget.sent)
        self.assertIn("排队", self.calls[0][1])

    def test_writer_timeout_followed_by_status_timeout_still_resolves_direct_request(self):
        from tools.acceptance.backend import convert
        from tools.acceptance.report import analyze_case
        from wxbot_framework.integrations.reply_measure import emit

        with self.assertLogs("wxbot_framework.integrations.reply_measure", "INFO") as logs:
            budget = self.accept()
            budget.stage = "写回复"
            self.wait.finish(budget, "写回复超时，未取得正文", quiet=True, outcome="timeout")
            wait_for(lambda: not self.status.busy())
            emit("model_start")
        self.assertEqual([kind for kind, _ in self.calls], ["status"])
        self.assertFalse(budget.sent)
        self.assertIn("超时", self.calls[0][1])
        self.assertNotRegex(self.calls[0][1], "仅测试|正文|最后阶段|模型")
        lines = (f"INFO [{record.name}] {record.getMessage()}" for record in logs.records)
        manifest = dict(schema=1, cases=[dict(source_id=budget.source_id, case_id="H01", cohort="history")])
        records = list(convert(lines, manifest))
        self.assertEqual([e["purpose"] for e in records if e["kind"] == "submitted"], ["status"])
        report = analyze_case(records, {})
        self.assertEqual(report["state"], "failed")
        self.assertIsNone(report["first_backend_answer_ms"])
        self.assertIsNone(report["first_answer_ms"])

    def test_progress_and_status_do_not_replace_final_outcome(self):
        for sequence, roles in enumerate((("progress",), ("status",), ("progress", "status")), 2):
            with self.subTest(roles=roles):
                self.message = replace(self.message, sequence=sequence, data={"native_message_id": str(3300+sequence)})
                self.members.record(self.message)
                budget = self.accept()
                token = CURRENT.set(budget)
                try:
                    for role in roles:
                        purpose = DELIVERY_PURPOSE.set(role)
                        try:
                            self.assertTrue(self.ctx.reply_at(self.message, "我还在翻通知。"))
                        finally:
                            DELIVERY_PURPOSE.reset(purpose)
                finally:
                    CURRENT.reset(token)
                self.assertFalse(budget.sent)
                budget.reply_state.lookups.add("history")
                if "progress" in roles:
                    budget.reply_state.notice = "submitted"
                budget.stage = "写回复"
                self.wait.finish(budget, "写回复超时", quiet=True, outcome="timeout")
                wait_for(lambda: not self.status.busy())
                rows = self.members.connection().execute(
                    """SELECT c.purpose FROM reply_receipts r JOIN reply_receipt_context c ON c.receipt_id=r.id
                       WHERE r.source_id=? AND r.status='submitted' ORDER BY r.id""", (budget.source_id,))
                self.assertEqual([r[0] for r in rows], [*roles, "status"])
                self.assertFalse(budget.sent)
                self.assertIn("超时", self.calls[-1][1])

    def test_status_writer_failure_never_exports_internal_reasons(self):
        for sequence, (outcome, clue) in enumerate((
                ("blocked", "过滤"), ("call_limit", "没翻完"), ("expired", "超时"),
                ("invalid_reply", "没答上"), ("error", "没答上"), ("no_result", "核实")), 11):
            with self.subTest(outcome=outcome):
                self.message = replace(self.message, sequence=sequence, data={"native_message_id": str(3500+sequence)})
                self.members.record(self.message)
                budget = self.accept()
                budget.stage = "查群聊资料"
                budget.local_research()
                budget.reply_state.lookups.add("history")
                budget.reply_state.notice = "submitted"
                self.calls.clear()
                self.wait.finish(budget, "仅测试，模型调用预算不够，内部正文丢失", quiet=True,
                                 blocked=outcome == "blocked", expired=outcome == "expired", outcome=outcome)
                wait_for(lambda: not self.status.busy())
                (role, body), = self.calls
                self.assertEqual(role, "status")
                self.assertIn(clue, body)
                self.assertNotRegex(body, "仅测试|正文|预算|模型|内部")
                self.assertEqual(budget.reply_state.reason, outcome)
                self.assertFalse(budget.sent)

    def test_unaddressed_or_no_longer_current_never_gets_a_late_answer(self):
        quiet = self.accept(expected=False)
        self.wait.finish(quiet, "排队超时", quiet=True, expired=True)
        withdrawn = self.draft()
        withdrawn.authorization_current = lambda strict=True: False
        self.wait.finish(withdrawn, "撤回后超时", quiet=True, expired=True)
        replaced = self.draft()
        replaced.reply_state.successor = 32
        self.wait.new_question(replace(self.message, received_at=self.message.received_at + 1))
        self.wait.finish(replaced, "已被替代", quiet=True, expired=True)
        cancelled = self.draft()
        self.wait.cancel(cancelled)
        self.wait.finish(cancelled, "取消后超时", quiet=True, expired=True)
        wait_for(lambda: not self.status.busy())
        self.assertEqual(self.calls, [])

    def expire_before_guard(self, budget):
        def seconds_for(text):
            budget.deadline = budget.clock() - 1
            return 0

        self.service.text_delay = SimpleNamespace(seconds_for=seconds_for, maximum_for=lambda _: 0)

    def delivery(self, message, *, plain=False, needs_review=None, voice=False):
        turn = ReplyTurn(self.plugin, message, self.ctx, "问题", None, plain=plain, needs_review=needs_review)
        turn.snapshot = self.members.conversation_snapshot(message)
        sources = SimpleNamespace(voice_supported=voice, corrections=None)
        return ReplyDelivery(turn, sources)

    def test_only_addressed_direct_answer_survives_expiry_between_write_and_guard(self):
        budget = self.accept()
        self.expire_before_guard(budget)

        def reply():
            restricted_answer(self.plugin, self.message, self.ctx, "请核对时间",
                              self.members.conversation_snapshot(self.message), None, "offline")
            yield

        with patch("plugins.mention_chat.direct_address.Dialogue.reply", return_value="在周六上午。"):
            list(self.wait.wrap(reply(), budget))
        wait_for(lambda: not self.status.busy())
        self.assertEqual(self.calls, [("answer", "在周六上午。")])
        self.assertEqual(self.targets, [(self.message.chat_id, (self.message.sender_id,))])

    def test_plain_followup_stays_plain_at_deadline_and_keeps_anchor(self):
        budget = self.accept(expected=False)
        self.expire_before_guard(budget)

        def reply():
            yield from self.delivery(self.message, plain=True).respond("在周六上午。", QA)

        list(self.wait.wrap(reply(), budget))
        self.assertEqual(self.calls, [("answer", "在周六上午。")])
        self.assertEqual(self.targets, [(self.message.chat_id, ())])
        rows = self.members.connection().execute("SELECT source_id, status FROM reply_receipts")
        self.assertEqual([tuple(r) for r in rows], [(self.members.message_id(self.message), "submitted")])

    def test_pending_addition_or_foreign_message_cannot_become_the_deadline_answer(self):
        other = replace(self.message, sender_id="wxid_other", sequence=2, data={"native_message_id": "3221"})
        self.members.record(other)
        for message in (self.message, other):
            budget = self.accept(expected=False)
            self.expire_before_guard(budget)

            def reply():
                delivery = self.delivery(message, needs_review=lambda: message is self.message)
                yield from delivery.respond("旧提问的草稿", QA)

            list(self.wait.wrap(reply(), budget))
        self.assertEqual(self.calls, [])

    def test_voice_delivery_does_not_also_publish_a_text_draft(self):
        budget = self.accept()
        voice = SimpleNamespace(fixed=lambda *_: True, text_only=lambda *_: False)

        def deliver(*args, **kw):
            yield
            return None

        voice.deliver = deliver
        self.ctx.service = lambda *_: nullcontext(voice)

        def reply():
            yield from self.delivery(self.message, voice=True).respond("朗读内容", QA)

        wrapped = self.wait.wrap(reply(), budget)
        next(wrapped)
        self.assertIsNone(budget.ready)
        list(wrapped)
        self.assertEqual(self.calls, [])

    def test_cold_processing_before_deadline_blocks_draft_and_final_notice(self):
        self.plugin._context = self.ctx
        bind_media(self.ctx, cold=SimpleNamespace(active=lambda message: True))
        self.wait.finish(self.draft(), "准备交付时已冷处理", quiet=True, expired=True)
        self.wait.finish(self.accept(), "等待中已冷处理", quiet=True, expired=True)
        wait_for(lambda: not self.status.busy())
        self.assertEqual(self.calls, [])
