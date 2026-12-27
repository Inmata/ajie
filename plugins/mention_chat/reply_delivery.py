"""复核通过后的分段、语音和提交状态。"""
import time
from contextlib import contextmanager

from wxbot_framework import diagnostics as diag
from wxbot_framework.conversation import foreground_trace as trace
from wxbot_framework.conversation.turns import turn_key
from wxbot_framework.conversation.members import SnapshotExpired
from wxbot_framework.conversation.utterance import (CHAT, Interjected, InterjectionGate, interjection_probe,
                                                    speak)

from .reply_turn import TurnNeedsReview, _remember_tool_followup


class ReplyDelivery:
    """只在实际发送守卫内允许提交。失败补发和成功记录使用同一份交付状态。"""

    def __init__(self, turn, sources):
        self.turn = turn
        self.sources = sources
        msg, plugin = turn.message, turn.plugin
        self.display = plugin.members.at_display_name(msg.sender_id, msg.chat_id) or turn.snapshot.speaker_name
        self.byte_budget = 1023 - len(("@" + self.display + "\u2005\n").encode("utf-8"))
        self.fixed_voice = self.text_only = False
        if sources.voice_supported:
            with turn.ctx.service("media.voice", msg.chat_id) as voice:
                if voice:
                    self.fixed_voice = voice.fixed(msg, plugin.room_state)
                    self.text_only = voice.text_only(msg, plugin.room_state)
                else:
                    sources.voice_supported = False
        self.turn_voice = False
        self.voice_action = ""
        self.pending_choices = ()
        self.draft_ref = self.selected_ref = self.written_reply = self.plan_ref = None
        self.text_original = False

    def dispatch(self, send):
        turn = self.turn
        while True:
            if turn.before_send is not None:
                turn.before_send()
            try:
                return send()
            except TurnNeedsReview:
                continue

    @contextmanager
    def write_guard(self):
        turn = self.turn
        with turn.plugin._delivery_guard(turn.message, turn.ctx.response_guard, turn.snapshot, turn.personality):
            if turn.budget is not None and not turn.budget.authorization_current(strict=False):
                raise SnapshotExpired("提问或引用已撤回")
            yield

    @contextmanager
    def guard(self):
        turn = self.turn
        plugin, message, ctx = turn.plugin, turn.message, turn.ctx
        budget = turn.budget
        with plugin._delivery_guard(message, ctx.response_guard, turn.snapshot, turn.personality):
            if budget is not None:
                budget.remaining(1)
            if turn.needs_review is not None and turn.needs_review():
                raise TurnNeedsReview
            if budget is None:
                yield
            else:
                with budget.delivery(turn.revision):
                    yield

    def remember_choices(self):
        turn = self.turn
        plugin, message = turn.plugin, turn.message
        if self.pending_choices:
            with plugin._followup_lock:
                _remember_tool_followup(plugin._image_choices, turn_key(message), time.monotonic(), self.pending_choices)
            self.pending_choices = ()

    def draft_sent(self, part):
        turn = self.turn
        self.remember_choices()
        if turn.fallback_sent is not None:
            turn.fallback_sent(part)

    def remember_fact_use(self):
        turn = self.turn
        sources = self.sources
        self.remember_choices()
        if sources.corrections is not None and sources.matches.facts:
            sources.corrections.record_use(turn.snapshot.room, turn.snapshot.anchor_id, sources.matches.facts)

    def send_part(self, part, send_guard, *, use_at=False):
        turn = self.turn
        message, ctx, budget = turn.message, turn.ctx, turn.budget
        part_ref = diag.new_ref() if trace.enabled() else None
        if part_ref:
            diag.emit("writer.part", subject=part_ref, parent=self.selected_ref, chars=len(part),
                      revision=turn.revision, mentioned=use_at and not turn.plain, ordinal=len(turn.result.sent),
                      scene=(("本段文字", part),))
        started = time.monotonic()
        action = trace.ACTION.set(part_ref) if part_ref else None
        try:
            if use_at and not turn.plain:
                delivered = self.dispatch(lambda: ctx.reply_at(message, part, display_name=self.display, delivery_guard=send_guard))
            else:
                delivered = self.dispatch(lambda: ctx.reply(message, part, delivery_guard=send_guard))
        finally:
            if action is not None:
                trace.ACTION.reset(action)
        ctx.logger.info("艾特文字提交：消息=%s 进入发送到返回=%.2f秒", turn.snapshot.anchor_id, time.monotonic() - started)
        if part_ref:
            diag.emit("writer.submission", parent=part_ref, submitted=bool(delivered))
        if delivered and turn.sent is not None:
            turn.sent(part, voice_action=self.voice_action)
        if delivered and budget is not None:
            budget.submitted()
        if delivered:
            self.remember_fact_use()
        return delivered

    def respond(self, reply, tier, *, preference=False):
        turn = self.turn
        sources = self.sources
        plugin, message, ctx = turn.plugin, turn.message, turn.ctx
        budget = turn.budget
        if trace.enabled():
            self.selected_ref = diag.new_ref()
            diag.emit("writer.selected", subject=self.selected_ref, parent=self.draft_ref if self.written_reply is reply else None,
                      revision=turn.revision, chars=len(reply), link_ref=self.plan_ref,
                      reason="same_draft" if self.written_reply is reply else "other_or_modified",
                      scene=(("选用答复", reply), ("分段档位", tier), ("正文字节预算", str(self.byte_budget)),
                             ("艾特", "关闭" if turn.plain else "开启")))
        use_voice = False
        if sources.voice_supported:
            with ctx.service("media.voice", message.chat_id) as voice:
                if voice and voice.text_only(message, plugin.room_state) and not self.turn_voice:
                    preference = False
                use_voice = voice is not None and (
                    self.fixed_voice or voice.reserve(message, reply, preference, automatic=tier == CHAT))
                if use_voice:
                    if budget is not None:
                        with budget.lock:
                            budget.stage = "合成语音"
                    def record_voice(part):
                        turn.result.sent.append(part)
                        self.remember_fact_use()
                        if budget is not None:
                            budget.submitted()
                        if turn.sent is not None:
                            turn.sent(part, voice_action="已提交朗读语音")
                    def record_outcome(outcome):
                        if outcome == "unknown":
                            turn.result.failed = True
                            if turn.sent is not None:
                                turn.sent("", voice_action="朗读语音提交结果未确认，已停止补发")
                        else:
                            self.voice_action = ("语音合成失败，已改发文字" if outcome == "failed"
                                            else "固定语音间隔内，已改发文字")
                            if turn.result.sent:
                                self.voice_action = "部分朗读已提交，剩余内容因合成失败改发文字"
                    remaining = yield from voice.deliver(
                        message, ctx, reply, voice=turn.personality.voice, guard=self.guard, split=self.fixed_voice,
                        dispatch=self.dispatch, on_sent=record_voice, on_outcome=record_outcome, fixed=self.fixed_voice,
                        automatic=not (self.fixed_voice or self.turn_voice or preference))
                    if remaining is None:
                        return
                    reply = remaining
                    if diag.capturing():
                        diag.emit("writer.remaining", parent=self.selected_ref, chars=len(reply),
                                  ordinal=len(turn.result.sent), scene=(("剩余文字", reply),))
        if budget is not None:
            if plugin._wait is not None:
                plugin._wait.remember_draft(budget, turn.revision, message, turn.snapshot, reply, self.display,
                                            needs_review=turn.needs_review, on_sent=self.draft_sent, plain=turn.plain)
            with budget.lock:
                budget.stage = "准备发送文字"
        gate = InterjectionGate(interjection_probe(plugin.members, message.chat_id)) if tier == CHAT else None
        send_guard = gate.wrap(self.guard) if gate is not None else self.guard
        def keep_text(submission, parts):
            if budget is not None and plugin._wait is not None:
                @contextmanager
                def recovery_guard():
                    with plugin._delivery_guard(message, ctx.response_guard, turn.snapshot, turn.personality):
                        if turn.needs_review is not None and turn.needs_review():
                            raise SnapshotExpired("原回复已有新要求")
                        if gate is not None and gate.during_recovery(budget.recovery_controls):
                            raise Interjected
                        yield
                plugin._wait.keep_text(message, budget, turn.revision, recovery_guard,
                    tuple((body, use_at and not turn.plain) for body, use_at in parts), submission)

        speak(reply, tier=tier, byte_budget=self.byte_budget, result=turn.result,
              send_at=lambda part: self.send_part(part, send_guard, use_at=True),
              send_plain=lambda part: self.send_part(part, send_guard), interjected=gate, on_unconfirmed=keep_text)
        self.text_original = not use_voice and bool(turn.result.sent) and not (turn.result.failed or turn.result.interrupted)
        if turn.result.failed:
            if plugin._wait is not None and budget is not None:
                plugin._wait.finish(budget, "微信文字发送未确认", quiet=True)
            raise RuntimeError("原生艾特发送未成功")
        if turn.result.interrupted:
            ctx.logger.info("闲聊拆分发送中有人插话，丢弃剩余 %d 条：room=%s", turn.result.dropped, message.chat_id)
