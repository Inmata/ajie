"""同一轮联网和查档共用一次进度，后台准备接话不阻塞正文。"""
from contextlib import contextmanager
from threading import Event

from wxbot_framework import diagnostics as diag
from wxbot_framework.conversation import foreground_trace as trace
from wxbot_framework.conversation.members import SnapshotExpired
from wxbot_framework.conversation.reply_wait import ReplyState
from wxbot_framework.conversation.status_replies import recent_wording
from wxbot_framework.integrations.reply_budget import ReplyCancelled
from wxbot_framework.integrations.reply_measure import DELIVERY_PURPOSE, emit
from wxbot_framework.messaging.text_receipts import PendingText


class ResearchNotice:
    def __init__(self, status, message, ctx, snapshot, personality, guard, budget, delay):
        self.status = status
        self.message = message
        self.ctx = ctx
        self.recent = recent_wording(snapshot)
        self.personality = personality
        self.guard = guard
        self.budget = budget
        self.state = getattr(budget, "reply_state", None) or ReplyState()
        self.delay = delay
        self._prepared = None

    @contextmanager
    def prepare_public(self, question):
        """与查询规划同时拟稿，只有实际请求通过检查后才允许发出。"""
        if not self.status or self.state.notice != "none":
            yield
            return
        ready, finished, done = Event(), Event(), Event()

        def draft():
            try:
                yield from self._compose(question, "public", done, ready)
            finally:
                finished.set()

        if self.status.queue.handoff(object(), draft()):
            self._prepared = ready, finished, done
        try:
            yield
        finally:
            self._prepared = None
            done.set()
            ready.set()

    @contextmanager
    def running(self, question, *, public=False):
        if self.budget and self.budget.cancel_research:
            raise ReplyCancelled
        phase = "public" if public else "history"
        self.state.lookups.add(phase)
        if public and self._prepared:
            ready, finished, done = self._prepared
            self._prepared = None
            ready.set()
            # 只给已经写好的短句一个发送窗口，不等慢模型。
            finished.wait(self.delay)
        else:
            done = Event()
            if self.status and self.state.notice == "none":
                self.status.queue.handoff(object(), self._compose(question, phase, done))
        try:
            yield
        finally:
            done.set()

    def _compose(self, question, phase, done, ready=None):
        yield
        if done.wait(0 if ready else self.delay) or self.status.queue.stopped.is_set():
            return

        @contextmanager
        def active():
            with self.guard():
                if done.is_set() or self.state.notice != "none" or (self.budget and (
                        self.budget.sent or self.budget.sending or self.budget.closed or self.budget.cancel_research)):
                    raise SnapshotExpired("该阶段已经结束或发过提醒")
                yield

        if ready:
            facts = {"公开查询进度": "已接下要求，准备查询。只说打算查什么，还没有查询结果。"}
        elif phase == "public":
            facts = {"公开查询进度": "本次公开搜索已经发起，正在等待结果"}
        else:
            facts = {"本群取材受理": "已收到问题，正在翻本群历史记录"}
        text = self.status.compose(self.message, self.ctx, facts, personality=self.personality,
                                   guard=active, question=question, recent=self.recent)
        if ready and text:
            ready.wait()
            if done.is_set() or self.status.queue.stopped.is_set():
                return
        if not text or not self.state.claim_notice.acquire(blocking=False):
            return
        token = DELIVERY_PURPOSE.set("progress")
        try:
            if trace.enabled():
                diag.emit("reply.progress", phase=phase, state="attempt")
            result = self.ctx.reply_at(self.message, text, delivery_guard=active)
            self.state.notice = ("pending" if isinstance(result, PendingText) else
                                 "submitted" if result else "unconfirmed")
            if trace.enabled():
                diag.emit("reply.progress", phase=phase, state=self.state.notice)
            emit("progress", source_id=self.budget.source_id if self.budget else None,
                 phase=phase, status=self.state.notice)
        except (SnapshotExpired, RuntimeError):
            self.ctx.logger.info("取材受理回话已失效")
        finally:
            DELIVERY_PURPOSE.reset(token)
            self.state.claim_notice.release()
