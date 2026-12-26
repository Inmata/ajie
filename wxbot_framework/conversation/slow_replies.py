"""有界回复队列：不同发言者并行，同一发言者按到达顺序处理。"""
from collections import deque
from contextvars import Context, ContextVar
import queue
import threading

from .. import diagnostics as diag
from . import foreground_trace as trace


_job = ContextVar("slow_reply_ticket")


def _new_context():
    # A fresh business context is deliberate. Copy only the three opaque IDs,
    # never a caller's budget, cancellation token or delivery state.
    context = Context()
    if trace.enabled():
        ticket = (diag.current_root(), diag.current_scope(), diag.new_ref())
        context.run(_job.set, ticket)
    return context


def _record(context, state, *, phase="ready", count=None, limit=None):
    ticket = context.get(_job)
    if ticket:
        root, scope, job = ticket
        diag.emit("slow.job", root=root, scope=scope, subject=job, phase=phase, state=state,
                  count=count, limit=limit)


def _scoped(ticket, call, *args):
    with diag.bound(ticket[0], scope=ticket[1]):
        return call(*args)


PUBLIC_WAIT = object()
RESEARCH_WAIT = object()
RESEARCH_WORKERS = 4


class SlowReplies:
    def __init__(self, logger, capacity=128, *, name="MentionChat"):
        self.logger = logger
        self.capacity = capacity
        self.stopped = threading.Event()
        self._lock = threading.Lock()
        self._ready = queue.Queue()
        self._public = queue.Queue()
        self._public_threads = []
        self._research = queue.Queue()
        self._research_threads = []
        self._name = name
        self._following = {}
        self._count = 0
        self._threads = [threading.Thread(target=self._run, args=(self._ready,),
                                          name=f"{name}.slow.{index + 1}", daemon=True) for index in range(4)]
        for thread in self._threads:
            thread.start()

    def busy(self):
        with self._lock:
            return bool(self._following)

    def queue_if_active(self, key, resume, *, on_full=None):
        """同一人已有慢回复时保留后续任务；其他人仍走插件原来的线程。"""
        with self._lock:
            if self.stopped.is_set():
                if trace.enabled():
                    diag.emit("slow.job", state="stopped", phase="following")
                return True
            if key not in self._following:
                return False
            if self._reserve():
                if trace.enabled():
                    context = _new_context()
                    self._following[key].append((resume, context))
                    _record(context, "queued", phase="following", count=self._count, limit=self.capacity)
                else:
                    self._following[key].append(resume)
                return True
        if trace.enabled():
            diag.emit("slow.job", state="full", phase="following", limit=self.capacity)
        if on_full is not None:
            on_full()
        return True

    def handoff(self, key, turn):
        """接手该发言者的新一轮回复。"""
        with self._lock:
            if not self.stopped.is_set() and self._reserve():
                self._following[key] = deque()
                context = _new_context()
                _record(context, "queued", count=self._count, limit=self.capacity)
                self._ready.put((key, lambda: turn, context))
                return True
        if trace.enabled():
            diag.emit("slow.job", state="stopped" if self.stopped.is_set() else "full",
                      phase="ready", limit=self.capacity)
        return False

    def _reserve(self):
        if self._count >= self.capacity:
            self.logger.warning("慢回复队列已满，跳过本轮")
            return False
        self._count += 1
        return True

    def _handoff_public(self, key, turn, context):
        return self._move(key, turn, context, self._public, self._public_threads, "public", 3)

    def _move(self, key, turn, context, lane, threads, name, count):
        with self._lock:
            if self.stopped.is_set():
                return False
            if not threads:
                for i in range(count):
                    thread = threading.Thread(target=self._run, args=(lane,),
                                              name=f"{self._name}.{name}.{i + 1}", daemon=True)
                    threads.append(thread)
                    thread.start()
            _record(context, "queued", phase=name, count=self._count, limit=self.capacity)
            lane.put((key, lambda: turn, context))
            return True

    def _run(self, ready):
        while (job := ready.get()) is not None:
            key, resume, context = job
            moved = False
            ticket = context.get(_job)
            phase = "ready" if ready is self._ready else "research" if ready is self._research else "public"
            _record(context, "started", phase=phase)
            try:
                turn = context.run(_scoped, ticket, resume) if ticket else context.run(resume)
                while not self.stopped.is_set():
                    try:
                        step = context.run(_scoped, ticket, next, turn) if ticket else context.run(next, turn)
                    except StopIteration:
                        _record(context, "exhausted", phase=phase)
                        break
                    if step is PUBLIC_WAIT and ready is self._ready:
                        moved = self._handoff_public(key, turn, context)
                    elif step is RESEARCH_WAIT and ready is not self._research:
                        moved = self._move(key, turn, context, self._research, self._research_threads,
                                           "research", RESEARCH_WORKERS)
                    if moved:
                        break
                if not moved and self.stopped.is_set():
                    if ticket:
                        context.run(_scoped, ticket, turn.close)
                        _record(context, "stopped", phase=phase)
                    else:
                        context.run(turn.close)
            except Exception as error:
                _record(context, "error", phase=phase)
                self.logger.warning("慢回复处理失败：%s", type(error).__name__)
            finally:
                if not moved:
                    abandoned = ()
                    with self._lock:
                        self._count -= 1
                        following = self._following[key]
                        if following and not self.stopped.is_set():
                            waiting = following.popleft()
                            resume, pending = waiting if isinstance(waiting, tuple) else (waiting, Context())
                            self._ready.put((key, resume, pending))
                        else:
                            self._count -= len(following)
                            del self._following[key]
                            abandoned = following
                    for waiting in abandoned:
                        if isinstance(waiting, tuple):
                            _record(waiting[1], "unconsumed", phase="following")

    def close(self):
        with self._lock:
            if not self.stopped.is_set():
                self.stopped.set()
                for _ in self._threads:
                    self._ready.put(None)
                for _ in self._public_threads:
                    self._public.put(None)
                for _ in self._research_threads:
                    self._research.put(None)
        for thread in (*self._threads, *self._public_threads, *self._research_threads):
            thread.join()
