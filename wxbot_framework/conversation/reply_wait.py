"""已受理回复的进度和一次收口；资源归艾特插件。"""
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
import logging
import re
from concurrent.futures import ThreadPoolExecutor
import threading
import time

from ..integrations.llm import LLMContentBlocked, LLMError, LLMFormatError, LLMTimeoutError
from ..integrations.reply_budget import CURRENT, ReplyBudget, ReplyCallLimit, ReplyCancelled, ReplyDraft, ReplyExpired
from ..integrations.reply_measure import emit
from ..messaging.text_receipts import PendingText, TEXT_RECEIPT_SECONDS, TextNotSubmitted
from ..messaging.mentions import local_quote_id
from ..messaging.reply_piece import CURRENT_PIECE, Piece, PreviousPiecePending, piece_scope
from .. import diagnostics as diag
from . import foreground_trace as trace
from .members import SnapshotExpired
from .outbound import native_key
from .slow_replies import PUBLIC_WAIT, RESEARCH_WAIT, RESEARCH_WORKERS
from .turns import CLARIFICATION_SECONDS, FOLLOW_SECONDS, judge_turn, turn_key
from .utterance import Interjected


BLOCKED_NOTICE = "刚才那条触发了内容过滤，我没法回答。"
MODEL_ERROR_NOTICE = "刚才没能写出回复，你这条我还没答上。"


def _targets(message, original):
    if not message.data.get("quote"):
        return True
    target = native_key(local_quote_id(message))
    return bool(target and target == native_key(original.data.get("native_message_id")))


def timeout_reason(stage):
    if stage in ("写回复", "点名后的文字答复"):
        return "刚才写回复超时了，这条我没答上。"
    return "刚才超时了，没拿到能发给你的结果。"


def model_outcome(error):
    if isinstance(error, LLMContentBlocked):
        return "blocked"
    if isinstance(error, LLMTimeoutError):
        return "timeout"
    return "invalid_reply" if isinstance(error, LLMFormatError) else "model_error"


def _failure_notice(budget, reason):
    state = budget.reply_state
    if state.notice != "submitted" and not state.expected:
        return ""
    if state.reason == "blocked":
        return BLOCKED_NOTICE
    if budget.research_started is not None:
        if state.reason == "expired":
            return "翻群里的记录超时了，我还没查完。"
        if state.reason == "call_limit":
            return "群里的记录我还没翻完，这次没查清。"
    if (state.reason in ("call_limit", "invalid_reply", "error")
            or state.reason == "interrupted" and budget.stage != "排队"):
        return "刚才这条我没答上。"
    if state.reason == "no_result":
        if state.public and state.public.state == "topic_missing":
            return state.public.description()
        return "这次没核实清楚。"
    return reason


_RESEND = re.compile(r"(?:我?(?:刚才|刚刚)?(?:那条|上一条|你的回复)?(?:没收到|没看到|没看见))?"
                     r"(?:麻烦你?|请你?)?(?:(?:再|重新|重)(?:给我)?发(?:送)?"
                     r"(?:一下|一次|一遍|一遍给我|给我|上一条|刚才那条)?|补发(?:一下|一次|上一条)?)"
                     r"(?:刚才的回复|刚才那条|上一条|吧|好吗|可以吗)?|重试|再试一次")


_SEARCH_STATUS = re.compile(
    r"(?:你|刚才|刚刚|之前|那次|现在|到底|网上|联网)*(?:搜(?:索)?|查(?:询)?|检索)"
    r"(?:到|到哪一步|出|出来|好|完|成功|得咋样|得怎么样|怎么样|进度|有结果|到结果|出结果|到什么|到啥|了)"
    r"(?:了|没|没有|吗|么|嘛|呢|呀|啊)*")
_WAIT_STATUS = re.compile(r"(?:怎么|咋|怎么要|要|还要|还得|等了)?(?:这么久|这么慢|多久|还没好|还没完)[了啊呀吗呢]*")


@dataclass
class SearchProgress:
    """仅保留一次直接提问的标识和查询进度，追问不需要原文、搜索词或搜索结果。"""
    arrived: float
    source: int
    generation: int
    epoch: int
    native: str
    state: str = ""
    ended: bool = False
    submitted: bool = False

    def description(self):
        if self.state == "running":
            return "已经发起搜索，还在等结果。" if not self.ended else "搜索已结束，没拿到能核实的结果。"
        if self.state == "result":
            if self.submitted:
                return "搜索已完成，找到了资料，正文也已提交。"
            return "搜索已结束，拿到了资料，但没有确认正文已提交。" if self.ended else "已经拿到搜索资料，还在处理答复。"
        return {
            "topic_missing": "没有启动搜索，我还没弄清你要查哪个公开对象。能给个名字或标题吗？",
            "unavailable": "联网工具不可用，这次没能发起搜索。",
            "failed": "这次搜索失败了，没拿到可用的资料。",
            "timeout": "这次搜索超时了，结果还没核实。",
            "empty": "查过了，搜索没有返回内容。",
            "planned": "这次已经结束，没能发起搜索。" if self.ended else "还没发起搜索，正在准备查询。",
        }[self.state]


@dataclass
class ReplyState:
    """随原请求保留事实，同一次重写或多次取材共用。"""
    lookups: set = field(default_factory=set)
    notice: str = "none"
    claim_notice: object = field(default_factory=threading.Lock)
    expected: bool = False
    reason: str = "unknown"
    successor: int = 0
    cancellable: bool = True
    public: SearchProgress | None = None

    def facts(self, reason):
        facts = {"结果": reason}
        if "public" in self.lookups:
            facts["联网"] = "本机能检索公开资料。这轮已发起检索，现已结束，没有可交付的核实结论。"
        if "history" in self.lookups:
            facts["群内取材"] = "这轮开始过本群取材，现已结束。"
        return facts


@dataclass
class SavedText:
    message: object
    budget: ReplyBudget
    revision: int
    guard: object
    parts: tuple
    submission: object
    expires: float
    ctx: object
    piece: Piece
    eligible: float
    used: bool = False
    checking: bool = False
    interjected: bool = False



def _release_trace(budget, reason, *, draft=False):
    # The budget holder is finished, not necessarily the delivery. A saved tail,
    # a deadline draft and a late receipt have separate evidence.
    ticket = getattr(budget, "_trace", None)
    if ticket and diag.active():
        root, scope, ref = ticket
        diag.emit("reply.closed", root=root, scope=scope, subject=ref, reason=reason, ready=draft,
                  revision=budget.revision, submitted=budget.sent, selected=budget.attempted,
                  queued=budget.public_queued, attached=budget.sending)


class ReplyWait:
    def __init__(self, status, *, delivery_guard=None):
        self.status = status
        self.delivery_guard = delivery_guard
        self.stopped = threading.Event()
        self.lock = threading.RLock()
        self.recovery = ThreadPoolExecutor(2, thread_name_prefix="MentionChat.remainder")
        self.slots = threading.BoundedSemaphore(2)
        self.research_slots = threading.BoundedSemaphore(RESEARCH_WORKERS)
        self.jobs = {}
        self.outcomes = OrderedDict()
        self.searches = OrderedDict()
        self.saved_texts = OrderedDict()
        self.thread = threading.Thread(target=self._run, name="MentionChat.wait", daemon=True)
        self.thread.start()

    def accept(self, message, ctx, seconds, *, expected=False):
        budget = ReplyBudget(message.received_at, seconds)
        started = budget.clock()
        personality = ctx.personality(message)
        snapshot = ctx.members.conversation_snapshot(message)
        budget.source_id = snapshot.anchor_id
        budget.reply_state = ReplyState(expected=expected)
        budget.origin = (ctx,snapshot,personality)
        turns = getattr(ctx.members, "turns", None)
        epoch = getattr(turns, "recovery_epoch", None)
        initial = epoch(message.chat_id) if callable(epoch) else None
        current = getattr(turns, "recovery_current", None)
        budget.recovery_sources.update(filter(None,(native_key(message.data.get("native_message_id")),
            native_key(local_quote_id(message)))))
        budget.authorization_current = lambda strict=True: (not callable(current) or
            current(message.chat_id,initial,budget.recovery_sources,strict=strict,
                    incomplete=budget.unmapped_evidence))

        emit("ingress", source_id=budget.source_id, start_ns=int(message.received_at * 1_000_000_000),
             dispatch_sequence=message.dispatch_sequence)
        logging.getLogger(__name__).info("艾特受理：消息=%s 到受理入口=%.1f秒 受理耗时=%.1f秒",
                                        budget.source_id, started - message.received_at, budget.clock() - started)
        if trace.enabled():
            ref = diag.new_ref()
            budget._trace = (diag.current_root(), diag.current_scope(), ref)
            diag.emit("reply.accept", subject=ref, target_ref=trace.row_ref(snapshot.anchor_id),
                      version=snapshot.generation, revision=budget.revision, timeout_ms=seconds * 1000)
        with self.lock:
            self.jobs[id(budget)] = (budget, message, ctx, snapshot, personality)
            key = turn_key(message)
            progress = SearchProgress(message.received_at, snapshot.anchor_id, snapshot.generation, initial,
                                      native_key(message.data.get("native_message_id")))
            budget.reply_state.public = progress
            self.searches[key] = progress
            self.searches.move_to_end(key)
            if len(self.searches) > 64:
                self.searches.popitem(last=False)
        return budget

    def remember_draft(self, budget, revision, message, snapshot, text, display, *, needs_review=None,
                       on_sent=None, plain=False):
        """只保留本轮最终选定的文字。合并新条件时也要核对原会话和发言人。"""
        with self.lock:
            job = self.jobs.get(id(budget))
        if not job or turn_key(message) != turn_key(job[1]):
            return
        with budget.lock:
            if (budget.closed or budget.attempted or budget.sent or budget.revision != revision
                    or snapshot.anchor_id not in (budget.source_id, budget.reply_state.successor)):
                return
            seconds = job[2].reply_send_seconds(text, display)
            budget.ready = ReplyDraft(revision, text, needs_review, on_sent, seconds, plain)

    def keep_text(self, message, budget, revision, guard, parts, submission):
        key = turn_key(message)
        with self.lock:
            if (not parts or self.stopped.is_set() or budget.revision != revision or
                    not budget.recovery_valid or not hasattr(budget, "origin")):
                return
            piece = CURRENT_PIECE.get() or (submission.piece if isinstance(submission, PendingText) else None) or Piece.first()
            now = time.monotonic()
            self.saved_texts[key] = SavedText(message, budget, revision, guard, parts, submission,
                                              now + TEXT_RECEIPT_SECONDS, budget.origin[0], piece, now + 0.75)
            if trace.enabled():
                diag.emit("reply.saved", revision=revision, ordinal=piece.ordinal, count=len(parts),
                          state="pending" if isinstance(submission, PendingText) else
                          "not_submitted" if isinstance(submission, TextNotSubmitted) else "unknown")
            self.saved_texts.move_to_end(key)
            if len(self.saved_texts) > 64:
                self.saved_texts.popitem(last=False)

    @staticmethod
    def is_recovery_request(question):
        return bool(_RESEND.fullmatch(re.sub(r"[\s，,。！!？?、]", "", question)))

    def note_incoming(self,message,clean_query):
        if not self.is_recovery_request(clean_query):
            self.new_question(message)

    def new_question(self, message):
        key = turn_key(message)
        with self.lock:
            for b, m, *_ in self.jobs.values():
                if turn_key(m) == key and message.received_at > m.received_at:
                    b.recovery_valid = False
            saved = self.saved_texts.get(key)
            if saved and message.received_at > saved.message.received_at:
                saved.budget.recovery_valid = False
                self.saved_texts.pop(key)

    def _valid(self, key, saved):
        return (self.saved_texts.get(key) is saved and not self.stopped.is_set() and
                saved.budget.recovery_valid and saved.revision == saved.budget.revision and
                saved.budget.authorization_current() and time.monotonic() < saved.expires)

    def _resume(self, key, saved):
        if not diag.active():
            return self._resume_saved(key, saved)
        controller = diag.current_root()
        with trace.message_scope(saved.message):
            if trace.enabled():
                diag.emit("reply.recovery", parent=controller, automatic=controller is None,
                          revision=saved.revision, count=len(saved.parts), ordinal=saved.piece.ordinal)
            state = self._resume_saved(key, saved)
            if trace.enabled():
                diag.emit("reply.recovered", parent=controller, state=state, revision=saved.revision)
            return state

    def _resume_saved(self, key, saved):
        # The same arbiter handles automatic and user-initiated checks.
        proof = saved.submission
        if isinstance(proof, PendingText):
            proof.check_report()
        with self.lock:
            if not self._valid(key,saved) or saved.submission is not proof:
                return "unavailable"
            if saved.used:
                return "no_new_copy"
            if isinstance(proof, PendingText) and hasattr(proof,"_piece") and proof.piece != saved.piece:
                return "unavailable"  # malformed/reused receipt handle cannot release this operation's tail
            if isinstance(proof, PendingText) and proof.confirmed:
                start = 1  # already submitted; never send this piece, only untouched tail
            elif isinstance(proof, TextNotSubmitted) and not saved.piece.retry:
                start = 0
            else:
                return "pending"  # a timeout, False, missing report, or user saying “not seen” proves nothing
            saved.used = True
            saved.interjected = False
            controls = len(saved.budget.recovery_controls)
        if trace.enabled():
            diag.emit("reply.tail", revision=saved.revision, ordinal=saved.piece.ordinal, offset=start,
                      total=len(saved.parts), confirmed=start == 1, count=len(saved.parts)-start)
        for i, (part, at) in enumerate(saved.parts[start:], start):
            @contextmanager
            def guard():
                with saved.guard():
                    with self.lock:
                        if not self._valid(key,saved):
                            raise SnapshotExpired("旧回复已失效")
                        yield
            piece = Piece(saved.piece.operation, saved.piece.ordinal+i, retry=(i == 0), recovery=True)
            try:
                send = saved.ctx.reply_at if at else saved.ctx.reply
                token = CURRENT.set(saved.budget)
                try:
                    with piece_scope(piece):
                        result = send(saved.message, part, delivery_guard=guard)
                finally:
                    CURRENT.reset(token)
            except PreviousPiecePending:
                # Our ledger rejected BEFORE any backend call. The caller's confirmation
                # callback may still be committing; recheck only this untouched first tail.
                with self.lock:
                    if i == start and self._valid(key,saved):
                        saved.used = False
                return "pending"
            except Interjected:
                with self.lock:
                    if i == start and self._valid(key,saved):
                        saved.used = False
                        saved.interjected = len(saved.budget.recovery_controls) == controls
                return "pending"
            except (SnapshotExpired,RuntimeError,OSError):
                return "pending"  # thrown after crossing the gate may be unknown: no re-entry
            if not result:
                with self.lock:
                    if self._valid(key,saved):
                        saved.parts = saved.parts[i:]
                        saved.piece, saved.submission = piece, result
                        saved.used = piece.retry and isinstance(result, TextNotSubmitted)
                        saved.eligible = time.monotonic() + 0.75
                return "pending"
            saved.budget.submitted()
        # A late positive receipt can finish the original last piece without a new send.
        return "resumed" if saved.parts[start:] else "no_new_copy"

    def _recoverable(self, key, saved):
        return (not saved.used and not saved.interjected
                and isinstance(saved.submission, (PendingText, TextNotSubmitted)) and self._valid(key, saved))

    def busy(self):
        with self.lock:
            return any(saved.checking or self._recoverable(key, saved)
                       for key, saved in self.saved_texts.items())

    def _schedule(self, saved):
        key = turn_key(saved.message)
        with self.lock:
            if (saved.checking or time.monotonic() < saved.eligible or not self._recoverable(key, saved)
                    or not self.slots.acquire(blocking=False)):
                return
            saved.checking = True
            saved.eligible = time.monotonic()+1
        def run():
            try:
                self._resume(key,saved)
            except Exception:
                logging.getLogger(__name__).exception("检查分段回复失败；不盲目重投")
            finally:
                with self.lock:
                    saved.checking = False
                self.slots.release()
        self.recovery.submit(run)

    def has_saved(self,message):
        with self.lock:
            saved = self.saved_texts.get(turn_key(message))
            return bool(saved and not saved.used and time.monotonic()<saved.expires)

    def pending_state(self,message):
        """Pure status: never consume an outstanding retry capability just to answer a question."""
        with self.lock:
            saved=self.saved_texts.get(turn_key(message))
            if not saved or time.monotonic()>=saved.expires:
                return None, 0
            if not _targets(message, saved.message):
                return "wrong_target", 0
            return ("no_new_copy" if saved.used else "pending"), saved.budget.source_id

    def resend(self, message, ctx, question, *, recognized=False):
        if not recognized and not _RESEND.fullmatch(re.sub(r"[\s，,。！!？?、]", "", question)):
            return False
        return self.resend_result(message,ctx) != "unavailable"

    def resend_result(self,message,ctx):
        """Tell a *new* explicit caller what happened, separately from claiming an old control message."""
        key = turn_key(message)
        with self.lock:
            saved = self.saved_texts.get(key)
            if not saved or time.monotonic() >= saved.expires or message.received_at <= saved.message.received_at:
                return "unavailable"
            if not _targets(message, saved.message):
                return "wrong_target"
        identifier = ctx.members.message_id(message)
        if identifier:
            with self.lock:
                saved.budget.recovery_controls.add(identifier)
        return self._resume(key,saved)

    def _closed(self, budget, *, interrupted=False, blocked=False):
        state = budget.reply_state
        if state.public:
            state.public.submitted = budget.sent
            state.public.ended = True
        emit("turn_closed", source_id=budget.source_id, submitted=budget.sent, stage=budget.stage,
             interrupted=interrupted, blocked=blocked, reason=state.reason, progress=state.notice,
             successor=state.successor or None, attempted=budget.attempted, revision=budget.revision)

    @staticmethod
    def _can_cancel(budget):
        return (budget.reply_state.cancellable and not budget.reply_state.successor
                and budget.recovery_valid and not budget.closed and not budget.sent
                and not budget.attempted and not budget.sending and budget.clock() < budget.deadline)

    def cancellable_tasks(self) -> set[str]:
        refs = set()
        with self.lock:
            for budget, message, *_ in self.jobs.values():
                with budget.lock:
                    if message.trace_ref and self._can_cancel(budget):
                        refs.add(message.trace_ref)
        return refs

    def cancel_task(self, trace_ref: str) -> bool:
        if not trace_ref:
            return False
        with self.lock:
            for budget, message, *_ in self.jobs.values():
                if message.trace_ref != trace_ref:
                    continue
                # 与 delivery() 共用一把锁，提交前最后一次核对。
                with budget.lock:
                    if not self._can_cancel(budget):
                        return False
                    budget.cancel_research = True
                    self.cancel(budget, "operator_cancelled")
                    return True
        return False

    def cancel(self, budget, reason="cancelled"):
        with self.lock:
            if self.jobs.pop(id(budget), None) is not None:
                budget.close()
                budget.reply_state.reason = reason
                _release_trace(budget, reason)
                self._closed(budget, interrupted=True)

    def cancel_research(self, message):
        """仅同一会话、同一人的停止请求；带引用时只取消指向原问题的那一轮。"""
        matched = False
        with self.lock:
            for budget, prior, *_ in tuple(self.jobs.values()):
                if turn_key(prior) != turn_key(message) or message.received_at <= prior.received_at:
                    continue
                if not _targets(message, prior):
                    continue
                with budget.lock:
                    matched = True
                    if trace.enabled():
                        diag.emit("reply.cancel", link_ref=getattr(prior, "trace_ref", None),
                                  quoted=bool(message.data.get("quote")), selected=budget.deep_research)
                    budget.cancel_research = True
                    if budget.deep_research or budget.reply_state.lookups:
                        self.cancel(budget)
        return matched

    def wrap(self, turn, budget):
        emit("begin", source_id=budget.source_id, stage="插件开始执行")
        logging.getLogger(__name__).info("艾特开始执行：消息=%s 收到后=%.1f秒", budget.source_id, budget.clock() - budget.arrived)
        reserved = False
        try:
            while True:
                token = CURRENT.set(budget)
                try:
                    with budget.lock:
                        budget.remaining(1)
                        budget.public_queued = False
                    step = next(turn)
                    if step is RESEARCH_WAIT:
                        if budget.cancel_research:
                            self.cancel(budget)
                            return
                        if not reserved:
                            reserved = self.research_slots.acquire(blocking=False)
                            if trace.enabled():
                                diag.emit("reply.research", accepted=reserved, limit=RESEARCH_WORKERS)
                            if not reserved:
                                self.finish(budget, "本群深查并发已满，这次还没有开始查询群聊资料")
                                return
                    if step is PUBLIC_WAIT:
                        with budget.lock:
                            budget.public_queued = True
                except StopIteration:
                    state = budget.reply_state
                    if state.lookups and not (budget.sent or budget.attempted or budget.closed):
                        self.finish(budget, "这轮取材已经结束，未能给出核实过的答复", outcome="no_result")
                    return
                finally:
                    CURRENT.reset(token)
                yield step
        except LLMError as error:
            logging.getLogger(__name__).warning("点名回复未完成：%s", type(error).__name__)
            self.finish_model_error(budget, model_outcome(error))
        except ReplyCallLimit:
            if trace.enabled():
                diag.emit("reply.interrupt", reason="call_budget")
            if budget.research_started is not None:
                self.finish(budget, "这次给我的模型调用预算不够用，历史资料还没查完", outcome="call_limit")
            else:
                self.finish(budget, "这轮可用的模型调用次数已用完，未取得可发送的答复", quiet=True, outcome="call_limit")
        except ReplyExpired:
            if trace.enabled():
                diag.emit("reply.interrupt", reason="expired")
            if budget.research_started is not None:
                self.finish(budget, "这次查历史资料的时间预算到了，还没查完", expired=True)
            else:
                self.finish(budget, timeout_reason(budget.stage), quiet=True, expired=True)
        except (SnapshotExpired, ReplyCancelled) as exc:
            budget.reply_state.reason = "snapshot_expired" if isinstance(exc, SnapshotExpired) else "cancelled"
            if trace.enabled():
                diag.emit("reply.interrupt", reason="snapshot" if isinstance(exc, SnapshotExpired) else "cancelled")
            return
        except Exception as error:
            with self.lock:
                job = self.jobs.get(id(budget))
            if job is not None:
                job[2].logger.exception("回复任务失败：%s", type(error).__name__)
            self.finish(budget, "处理这条消息时出错，未取得正文", quiet=True, outcome="error")
            raise
        finally:
            if reserved:
                self.research_slots.release()
            turn.close()
            with self.lock:
                job = self.jobs.pop(id(budget), None)
                with budget.lock:
                    budget.close()
                    if job is not None and budget.sent:
                        self.outcomes.pop(turn_key(job[1]), None)
            if job is not None:
                if budget.sent:
                    budget.reply_state.reason = "submitted"
                elif budget.attempted:
                    budget.reply_state.reason = "unconfirmed"
                _release_trace(budget, budget.reply_state.reason)
                self._closed(budget)

    def finish_model_error(self, budget, outcome):
        blocked = outcome == "blocked"
        reason = ("本轮请求被模型的内容安全过滤拦截，回答未完成" if blocked else
                  "模型返回内容缺少可用正文" if outcome == "invalid_reply" else MODEL_ERROR_NOTICE)
        self.finish(budget, reason, blocked=blocked, quiet=not blocked, outcome=outcome)

    def finish(self, budget, reason, *, blocked=False, quiet=False, expired=False, outcome="interrupted", notice_facts=None):
        with self.lock:
            job = self.jobs.pop(id(budget), None)
            if job is None:
                return
            _, message, ctx, _, personality = job
            key = turn_key(message)
            state = budget.reply_state
            with budget.lock:
                budget.close()
                state.reason = "blocked" if blocked else "expired" if expired else outcome
                public_queue_expired = expired and budget.public_queued and budget.public_addressed
                if public_queue_expired:
                    reason = "等待公开搜索的时间已超时，本轮没轮到启动这次搜索，没有查证结果"
                    state.reason = "queue_expired"
                elif expired and state.expected and budget.stage == "排队":
                    reason = "刚才排队超时了，你这条我还没来得及处理。"
                    state.reason = "queue_expired"
                elif outcome == "timeout":
                    reason = timeout_reason(budget.stage)
                elif outcome == "model_error":
                    reason = MODEL_ERROR_NOTICE
                draft = budget.ready
                # 发送入口可能正在等待后端回执，截止时不能再交付一次同稿。
                if (blocked or budget.attempted or budget.sending or budget.sent
                        or (draft is not None and not budget.draft_is_current(draft))):
                    draft = None
                if budget.sent or budget.sending or draft is not None:
                    self.outcomes.pop(key, None)
                if budget.attempted and not budget.sending:
                    saved = self.saved_texts.get(key)
                    if saved and saved.budget is budget:
                        rejected = isinstance(saved.submission, TextNotSubmitted)
                        state.reason = "not_submitted" if rejected else "unconfirmed"
                        reason = ("微信文字入口未接收这段文字" if rejected else "回复发送结果未确认")
                    elif budget.sent:
                        state.reason = "submitted"
                    else:
                        state.reason = "unconfirmed"
                        reason = "回复发送结果未确认"
                if budget.sending:
                    state.reason = "sending"
                elif budget.sent and not budget.attempted:
                    state.reason = "submitted"
                # 同一人另起话题会作废旧稿补发。已接下的查询仍需交代结果，除非已撤回、取消或合并。
                owes_update = (state.notice in ("submitted", "pending") and not state.successor
                               and not budget.cancel_research)
                if not budget.sent and not budget.attempted and not budget.recovery_valid:
                    draft = None
                    if not owes_update:
                        state.reason = "superseded" if state.successor else "new_input"
                if not budget.sent and not budget.attempted and not budget.authorization_current(strict=False):
                    state.reason = "withdrawn"
                    draft = None
            cancelled = state.reason in ("withdrawn", "superseded", "new_input")
            # 普通闲聊已连续拿到空答时，不再让同一接口接着写两次状态。
            notify = (not cancelled and not budget.sent and not budget.attempted and not budget.sending and
                      (not quiet or blocked or public_queue_expired or state.lookups
                       or state.expected and outcome != "invalid_reply"))
            if draft is None and not cancelled and not budget.sending and state.reason != "submitted":
                facts = state.facts(reason) if not budget.attempted else {"结果": reason}
                self.outcomes[key] = (job, facts, time.monotonic(), blocked)
                self.outcomes.move_to_end(key)
                if len(self.outcomes) > 64:
                    self.outcomes.popitem(last=False)
            _release_trace(budget, state.reason, draft=draft is not None)
        if draft is not None:
            with trace.message_scope(message):
                if trace.enabled():
                    diag.emit("reply.fallback", revision=draft.revision, chars=len(draft.text))
                self._send(job, draft)
                state.reason = "draft_submitted" if budget.sent else "draft_unconfirmed"
        elif notify:
            @contextmanager
            def current_request():
                with self._guard(job)():
                    if not (budget.recovery_valid or owes_update) or not budget.authorization_current(strict=False):
                        raise SnapshotExpired("原问题已被替换或撤回")
                    yield
            with trace.message_scope(message):
                # 首次回执沿用对应取材阶段的核对规则，后续追问仍读完整结果。
                self.status.submit(message, ctx, notice_facts or facts, personality=personality, guard=current_request,
                                   question="" if blocked else message.text, final=True, source_id=budget.source_id,
                                   failure_notice=_failure_notice(budget, reason))
        self._closed(budget, interrupted=True, blocked=blocked)

    def search_followup(self, message, ctx, question, *, retry_at=None):
        words = re.sub(r"\s+", "", question).strip("！？。?!~～")
        progress = _SEARCH_STATUS.fullmatch(words)
        if retry_at is None and not progress and not _WAIT_STATUS.fullmatch(words):
            return False
        from .mention_tools import SEARCH_RETRY_SECONDS
        key = turn_key(message)
        with self.lock:
            task = self.searches.get(key)
        snapshot = ctx.members.conversation_snapshot(message)
        turns = ctx.members.turns

        def current():
            return (task and task.state and task.generation == snapshot.generation
                    and 0 < message.received_at - task.arrived <= SEARCH_RETRY_SECONDS
                    and (not message.data.get("quote") or task.native and native_key(local_quote_id(message)) == task.native)
                    and turns.recovery_current(message.chat_id, task.epoch, {task.native}, strict=False))

        if not current():
            if not progress and retry_at is None:
                return False
            task = None
        if retry_at is not None and task and task.ended and task.arrived == retry_at:
            if trace.enabled():
                diag.emit("public.followup", target_ref=trace.row_ref(task.source), state=task.state, reason="retry")
            return False
        personality = ctx.personality(message)

        @contextmanager
        def guard():
            with self._guard((None, message, ctx, snapshot, personality))():
                if task is not None and (self.searches.get(key) is not task or not current()):
                    raise SnapshotExpired("查询已撤回或切换")
                yield

        def facts():
            return {"公开查询状态": task.description() if task else "我没找到你这条追问对应的搜索，你指的是哪一件？"}

        if trace.enabled():
            diag.emit("public.followup", target_ref=trace.row_ref(task.source) if task else None,
                      state=task.state if task else "missing", complete=bool(task and task.ended),
                      submitted=bool(task and task.submitted),
                      reason="retry" if retry_at is not None else "search_status" if progress else "wait_status")
        if message.dispatch_sequence:
            turns.claim(message)
        self.status.submit(message, ctx, facts, personality=personality, guard=guard, question=question,
                           final=True, source_id=snapshot.anchor_id, failure_notice=lambda: facts()["公开查询状态"])
        return True

    def followup(self, message, ctx, question, *, addressed):
        key = turn_key(message)
        with self.lock:
            outcome = self.outcomes.get(key)
            saved = self.saved_texts.get(key)
        if outcome is None:
            return False
        job, facts, ended, blocked = outcome
        if (saved and saved.budget is job[0] and isinstance(saved.submission, PendingText)
                and saved.submission.confirmed):
            facts = {"结果": "微信随后确认接收了之前回执未知的那段文字"}
        elapsed = message.received_at - job[1].received_at
        if elapsed <= 0:
            return False
        retry = addressed and question in ("重试", "再试一次")
        blocked_retry = retry and blocked and elapsed <= 300
        if retry and not blocked_retry:
            return False
        window = CLARIFICATION_SECONDS if addressed else FOLLOW_SECONDS
        if not blocked_retry and (message.received_at - ended > window or not question):
            return False

        @contextmanager
        def guard():
            with self._guard(job)():
                with self.lock:
                    if self.outcomes.get(key) is not outcome:
                        raise SnapshotExpired("上一轮处理结果已变化")
                yield

        try:
            with guard():
                pass
            anchor = "上一轮请求处理结果" if blocked else job[1].text
            if not blocked_retry and not judge_turn(ctx.jev, "status", anchor,
                                                    previous=facts["结果"], new=question):
                return False
        except (SnapshotExpired, ValueError):
            return False
        if blocked_retry:
            facts = {**facts, "本次操作": "没有重新提交已拦截的请求"}
        self.status.submit(message, ctx, facts, personality=job[4], guard=guard, question=question, at=addressed,
                           source_id=ctx.members.message_id(message))
        return True

    def _guard(self, job):
        _, message, ctx, snapshot, personality = job
        @contextmanager
        def guard():
            current = (self.delivery_guard(message, ctx.response_guard, snapshot, personality)
                       if self.delivery_guard else ctx.response_guard(snapshot, personality))
            with current:
                if self.stopped.is_set():
                    raise SnapshotExpired("插件已停止")
                yield
        return guard

    def _send(self, job, draft):
        budget, message, ctx, _, _ = job

        @contextmanager
        def guard():
            with self._guard(job)():
                if not budget.recovery_valid or not budget.authorization_current() or not budget.draft_is_current(draft):
                    raise SnapshotExpired("已有新条件，原草稿已失效")
                with budget.lock:
                    budget.attempted = True
                yield

        try:
            from .utterance import QA, speak
            display = ctx.members.at_display_name(message.sender_id, message.chat_id) or "群友"
            def send_part(part):
                token = CURRENT.set(budget)
                try:
                    submitted = (ctx.reply(message, part, delivery_guard=guard) if draft.plain else
                                 ctx.reply_at(message, part, display_name=display, delivery_guard=guard))
                finally:
                    CURRENT.reset(token)
                if submitted:
                    budget.submitted()
                    ctx.logger.info("到期草稿已提交：锚点=%s 是否逾期=%s", budget.source_id, budget.clock() > budget.deadline)
                    if draft.on_sent is not None:
                        with self._guard(job)():
                            draft.on_sent(part)
                return submitted
            speak(draft.text, tier=QA, byte_budget=1023 - len(("@" + display + "\u2005\n").encode("utf-8")),
                  send_at=send_part, on_unconfirmed=lambda submission, parts: self.keep_text(
                      message, budget, draft.revision, self._guard(job),
                      tuple((body, at and not draft.plain) for body, at in parts), submission))
        except (SnapshotExpired, RuntimeError, OSError):
            ctx.logger.info("回复状态未提交")

    def _run(self):
        while not self.stopped.wait(0.25):
            with self.lock:
                jobs = tuple(self.jobs.values())
                while self.saved_texts and next(iter(self.saved_texts.values())).expires <= time.monotonic():
                    self.saved_texts.popitem(last=False)
                saved = tuple(self.saved_texts.values())
            for item in saved:
                self._schedule(item)
            for job in jobs:
                budget = job[0]
                with budget.lock:
                    now = budget.clock()
                    expired = now >= budget.deadline
                    stage = budget.stage
                    draft = budget.ready
                    due = (draft is not None and draft.send_seconds > 0 and not budget.attempted and
                           now + draft.send_seconds + 0.5 >= budget.deadline)
                if budget.deep_research and not budget.authorization_current(strict=False):
                    self.cancel(budget, "withdrawn")
                    continue
                if expired or due:
                    self.finish(budget, timeout_reason(stage), quiet=True, expired=expired)

    def close(self):
        self.stopped.set()
        with self.lock:
            for job in self.jobs.values():
                job[0].close()
                job[0].reply_state.reason = "shutdown"
                _release_trace(job[0], "shutdown")
                self._closed(job[0], interrupted=True)
            self.jobs.clear()
            self.outcomes.clear()
            self.searches.clear()
            self.saved_texts.clear()
        self.thread.join()
        self.recovery.shutdown(wait=True, cancel_futures=True)
