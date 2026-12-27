"""一轮回复的截止时间与调用额度；限时线程显式传递同一上下文。"""
from contextvars import ContextVar
from contextlib import contextmanager
from collections.abc import Callable
from dataclasses import dataclass
import threading
import time
import logging

SEARCH_WALL_SECONDS = 180
REPLY_SECONDS = 100
DETAIL_REPLY_SECONDS = 120
# 常规回合的准备阶段会预留 70 秒给撰写和交付。
REPLY_RANGE = (75, 600)
CURRENT = ContextVar("reply_budget", default=None)
_WORK = ContextVar("reply_work_deadline", default=None)


class ReplyCancelled(Exception):
    """主动终止，不能当作一次模型失败而重试或补写状态。"""


class ReplyExpired(TimeoutError):
    pass


class ReplyCallLimit(ReplyExpired):
    pass


class SearchWindow:
    """首查开始计时，同轮补查和重试都用这个截止时刻。"""
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.deadline = None

    def start(self, seconds):
        if self.deadline is None:
            self.deadline = self.clock() + seconds

    def time_left(self):
        return max(0, self.deadline - self.clock())


def allocate_limits(requests, available):
    """先满足小额需求，余量由仍有需求的项平分。"""
    result = [0] * len(requests)
    for remaining, i in zip(range(len(requests), 0, -1), sorted(range(len(requests)), key=requests.__getitem__)):
        result[i] = min(requests[i], (available + remaining - 1) // remaining)
        available -= result[i]
    return result


class ReadingBudget:
    """整次艾特共用的资料额度。相同原话或档案修订再次出现时复用原额度。"""
    items = 100
    text_bytes = 16000

    def __init__(self):
        self.sources = {}
        self.used_bytes = 0
        self.call_limit = self.items
        self.call_bytes = self.text_bytes

    @property
    def left(self):
        return max(0, self.items - len(self.sources))

    @property
    def available(self):
        return min(self.left, max(0, self.call_limit - len(self.sources)))

    @property
    def available_bytes(self):
        return self.call_bytes - self.used_bytes

    @contextmanager
    def allot(self, additional, *, byte_share=None):
        previous_limit, previous_bytes = self.call_limit, self.call_bytes
        self.call_limit = min(previous_limit, len(self.sources) + additional)
        if byte_share:
            weight, remaining_weight = byte_share
            self.call_bytes = self.used_bytes + self.available_bytes * weight // remaining_weight
        try:
            yield
        finally:
            self.call_limit, self.call_bytes = previous_limit, previous_bytes

    @property
    def exhausted(self):
        return not self.left or self.used_bytes >= self.text_bytes

    def excerpt(self, source, text, offset=0, *, additional_bytes=None):
        fragments = self.sources.get(source)
        if fragments is None and not self.available:
            return ""
        prior = (fragments or {}).get(offset, 0)
        available = self.available_bytes
        if additional_bytes is not None:
            available = min(available, additional_bytes)
        raw = text.encode("utf-8")[:prior + available]
        excerpt = raw.decode("utf-8", errors="ignore")
        if excerpt:
            size = len(excerpt.encode("utf-8"))
            self.sources.setdefault(source, {})[offset] = max(prior, size)
            self.used_bytes += max(0, size - prior)
        return excerpt


@dataclass(frozen=True)
class ReplyDraft:
    revision: int
    text: str
    needs_review: Callable[[], bool] | None
    on_sent: Callable[[str], None] | None = None
    send_seconds: float = 0.0
    plain: bool = False


class ReplyBudget:
    def __init__(self, arrived, seconds=90, *, clock=time.monotonic):
        self._clock = clock
        self.search_window = SearchWindow(clock)
        self._search_started = None
        self._search_elapsed = 0.0
        self.arrived = arrived
        self.research_started = None
        self.deep_research = False
        self.cancel_research = False
        self._requests = set()
        self._seconds = seconds
        self.public_addressed = False
        self.public_queued = False
        self.deadline = arrived + seconds
        self.prepare_until = self.deadline - 70
        self.answer_until = self.deadline - 10
        self.calls = {}
        self.llm_limit = 3
        self.jev_limit = 8
        self.search_limit = 2
        self.reading = ReadingBudget()
        self.source_id = 0
        self.stage = "排队"
        self.closed = False
        self.sending = False
        self.recovery_valid = True
        self.recomputed = False
        self.authorization_current = lambda strict=True: True
        self.recovery_sources = set()
        self.recovery_controls = set()
        self.unmapped_evidence = False
        self.attempted = False
        self.sent = False
        self.revision = 0
        self.reviewing_additions = False
        self.ready = None
        self.composition_ns = None
        self.lock = threading.RLock()

    def clock(self):
        with self.lock:
            now = self._clock()
            if self._search_started is not None:
                now -= min(self._search_pause, max(0, now - self._search_started))
            return now - self._search_elapsed

    def local_research(self, *, deep=False):
        """深查不以墙钟截断；条数、调用次数、撤回与停机仍然生效。"""
        with self.lock:
            if self.research_started is None:
                self.remaining(1)
                self.research_started = self.clock()
                self.deep_research = deep
                # 无穷只用于内部截止时间比较，不传给 HTTP、Timer 或 socket。
                if deep:
                    self.deadline = float("inf")
                else:
                    self.deadline = max(self.deadline, min(self.arrived + 250, self.research_started + 220))
                self.answer_until = self.deadline - 25
                logging.getLogger(__name__).info("本群取材计时：消息=%s 进入前=%.1f秒 深查=%s",
                    self.source_id, self.research_started - self.arrived, self.deep_research)
            self.llm_limit = max(7, self.llm_limit)
            self.jev_limit = max(20, self.jev_limit)
            self.prepare_until = max(self.prepare_until, self.deadline - 105)
            return self.prepare_until

    def close(self):
        with self.lock:
            self.closed = True
            for event in self._requests:
                event.set()

    @contextmanager
    def searching(self):
        with self.lock:
            self.remaining(1)
            self.search_window.start(SEARCH_WALL_SECONDS)
            self._search_pause = self.search_window.time_left()
            self._search_started = self._clock()
            self.stage = "检索资料"
        try:
            yield
        finally:
            with self.lock:
                self._search_elapsed += min(self._search_pause, max(0, self._clock() - self._search_started))
                self._search_started = None

    def revise(self):
        with self.lock:
            if self.closed:
                raise ReplyExpired("本轮回复已结束")
            self.revision += 1
            if self.deep_research:
                # 新条件可能改成闲聊或联网；重新判断，不能继承深查的等待策略。
                self.deep_research = False
                self.research_started = None
                self.deadline = self.clock() + self._seconds
                self.prepare_until = self.deadline - 70
                self.answer_until = self.deadline - 10
            # The author supplied a revised instruction; old remainder tokens are fenced by revision.
            self.recomputed = False
            self.recovery_valid = True
            self.ready = None
            self.composition_ns = None
            self.stage = "理解新条件"

    def draft_is_current(self, draft):
        with self.lock:
            return (draft.revision == self.revision and not self.reviewing_additions
                    and not (draft.needs_review is not None and draft.needs_review()))

    @contextmanager
    def work(self, stage, until, *, reserve_llm=0, research=False):
        from .reply_measure import emit

        started = time.monotonic_ns()
        with self.lock:
            self.stage = stage
        token = _WORK.set((self, until, reserve_llm, research and self.deep_research))
        try:
            yield
            if stage in ("写回复", "点名后的文字答复"):
                self.composition_ns = started, time.monotonic_ns()
        finally:
            _WORK.reset(token)
            emit("stage", source_id=self.source_id, stage=stage, start_ns=started)

    def begin_rewrite(self, revision):
        with self.lock:
            if (self.attempted or self.closed or not self.recovery_valid or not self.authorization_current()
                    or self.revision != revision or self.clock() >= self.answer_until):
                return False
            self.recomputed = True
            return True

    def remaining(self, cap, *, kind=None, until=None, reserve_llm=0):
        with self.lock:
            if kind == "search" and self._search_started is not None:
                until = None
            deadline = self.deadline if until is None else min(self.deadline, until)
            remaining = deadline - self.clock()
            if self.closed and self.deep_research:
                raise ReplyCancelled
            if self.closed or remaining <= 0:
                raise ReplyExpired("本轮回复已到截止时间")
            if kind:
                limit = {"llm": self.llm_limit - reserve_llm, "jev": self.jev_limit, "search": self.search_limit}[kind]
                if self.calls.get(kind, 0) >= limit:
                    raise ReplyCallLimit("本轮调用额度已用完")
                self.calls[kind] = self.calls.get(kind, 0) + 1
                if until is None:
                    self.stage = {"llm": "组织回答", "jev": "核对上下文", "search": "检索资料"}[kind]
            if kind == "search" and self._search_started is not None:
                return min(cap, self.search_window.time_left())
            return min(cap, remaining)

    @contextmanager
    def delivery(self, revision=None):
        with self.lock:
            if (self.closed or self.clock() >= self.deadline or not self.authorization_current(strict=self.recomputed) or
                    (self.recomputed and not self.recovery_valid) or
                    (revision is not None and revision != self.revision)):
                raise ReplyExpired("本轮回复已结束")
            self.sending = True
            self.attempted = True
        try:
            yield
        finally:
            with self.lock:
                self.sending = False

    def submitted(self):
        with self.lock:
            self.sent = True


def unlimited_model_work():
    work = _WORK.get()
    return bool(work and work[0] is CURRENT.get() and work[3])


@contextmanager
def model_request(cap, *, kind):
    """按正常规则记账；深查的每次连接用可主动中止的等待替代固定秒数。"""
    timeout = remaining(cap, kind=kind)
    if not unlimited_model_work():
        yield timeout
        return

    from .deadline_http import HTTP_CANCEL
    budget = CURRENT.get()
    cancel = threading.Event()
    with budget.lock:
        budget.remaining(1)
        budget._requests.add(cancel)
    token = HTTP_CANCEL.set(cancel)
    try:
        yield None
    finally:
        HTTP_CANCEL.reset(token)
        cancel.set()  # 正常返回或抛错也要唤醒连接看门狗
        with budget.lock:
            budget._requests.discard(cancel)
            if budget.closed:
                raise ReplyCancelled from None


def remaining(cap, *, kind=None):
    budget = CURRENT.get()
    if budget is None:
        return cap
    work = _WORK.get()
    if work and work[0] is budget:
        return budget.remaining(cap, kind=kind, until=work[1], reserve_llm=work[2])
    return budget.remaining(cap, kind=kind)
