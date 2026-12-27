"""一次答复共用的身份、快照、预算和跨轮回调。"""
import re
import time
from datetime import datetime, timedelta, timezone
from contextlib import nullcontext
from collections.abc import Callable
from dataclasses import dataclass, field

from wxbot_framework.integrations.reply_budget import CURRENT, DETAIL_REPLY_SECONDS, REPLY_SECONDS
from wxbot_framework.conversation.members import ConversationSnapshot
from wxbot_framework.conversation.utterance import SpeakResult

# 提问含这些词时视为明确要求详细回答，使用 detail_max_tokens 预算。
DETAIL_HINTS = ("详细", "详解", "细说", "展开", "具体说说", "完整", "全文", "全篇", "原文", "一步一步", "逐步")


TOOL_FOLLOWUP_LIMIT = 64


def _arrival_time(received_at):
    queued = max(0.0, time.monotonic() - received_at)
    return datetime.now(timezone.utc) - timedelta(seconds=queued)


class TurnNeedsReview(Exception):
    """打字节奏等待期间收到补充，退出发送锁后再判断。"""


def wants_detail(query):
    return any(hint in query for hint in DETAIL_HINTS)


_DEPTH = re.compile(
    r"深挖|详查|详解|细查|逐条|展开|细说|系统梳理|翻遍|"
    r"(?:深度|深入|详细|详尽|仔细|全面)(?:地|的|去|\s)*"
    r"(?=查|看|分析|调查|审|核|检|搜|翻|说明|说|讲|解释|答|回|总结|梳理|对比|比较|研究|了解|盘点|复盘|[点些]|$)")
_NEGATED = re.compile(r"(?:不要|不用|无需|不必|(?<!特)别|不需要|没必要|不想)[^，。；,;!?！？\n]{0,7}$")


def deep_lookup(query, route):
    """只有已经走到本群取材入口才判深度；引文和否定要求不扩大等待范围。"""
    surface = re.sub(r'“[^”]*”|「[^」]*」|『[^』]*』|"[^"]*"|`[^`]*`', " ", query)
    hints = list(_DEPTH.finditer(surface))
    if hints:
        return any(not _NEGATED.search(surface[:hit.start()]) for hit in hints)
    return route == "人物详析" and not re.search(r"简单|简短|简答|一句话|只答", surface)


def reply_seconds(query, client=None):
    lookup_hints = ("联网", "核实", "查证", "搜一下", "https://", "http://")
    if wants_detail(query) or any(word in query for word in lookup_hints):
        return getattr(client, "detail_reply_timeout", DETAIL_REPLY_SECONDS)
    return getattr(client, "reply_timeout", REPLY_SECONDS)


def _tool_followup(cache, key, received_at, window):
    saved = cache.get(key)
    return saved[1] if saved and 0 <= received_at - saved[0] <= window else None


def _remember_tool_followup(cache, key, received_at, value):
    cache[key] = (received_at, value)
    cache.move_to_end(key)
    if len(cache) > TOOL_FOLLOWUP_LIMIT:
        cache.popitem(last=False)


@dataclass
class ReplyTurn:
    """这次答复的输入和生命周期。采集和复核可以裁剪快照，发送时仍按同一会话校验。"""
    plugin: object
    message: object
    ctx: object
    question: str
    game: object
    before_send: Callable | None = None
    needs_review: Callable | None = None
    sent: Callable | None = None
    fallback_sent: Callable | None = None
    previous: object = None
    plain: bool = False
    save_scope: Callable | None = None
    save_quote: Callable | None = None
    previous_dialogue: Callable | None = None
    save_dialogue: Callable | None = None
    result: SpeakResult = field(default_factory=SpeakResult, init=False)
    marks: list[str] = field(default_factory=list, init=False)
    snapshot: ConversationSnapshot | None = field(default=None, init=False)

    def __post_init__(self):
        self.personality = self.ctx.personality(self.message)
        self.budget = CURRENT.get()
        self.revision = self.budget.revision if self.budget else None
        self.prepare_until = self.budget.prepare_until if self.budget else None

    def work(self, stage, until, **options):
        return self.budget.work(stage, until, **options) if self.budget else nullcontext()

    def can_prepare(self):
        return self.prepare_until is None or self.budget.clock() < self.prepare_until

    def mark(self, label):
        if self.budget:
            self.marks.append(f"{label}={self.budget.clock() - self.budget.arrived:.1f}")

    def public_limit(self):
        self.no_result({"公开资料核对": "已取得搜索资料，缺少支持本次结论的依据"})

    def no_result(self, facts: dict[str, str]):
        """没有可交付的结论时，沿用原请求的状态回执和追问记录。"""
        if self.before_send is not None:
            self.before_send()
        if self.budget is not None and self.plugin._wait is not None:
            reason = "；".join(facts.values())
            self.plugin._wait.finish(self.budget, reason, outcome="no_result", notice_facts=facts)
        elif self.plugin._status:
            self.plugin._status.submit(
                self.message, self.ctx, facts, question=self.question, personality=self.personality,
                guard=lambda: self.plugin._delivery_guard(self.message, self.ctx.response_guard, self.snapshot, self.personality),
                final=True, source_id=self.snapshot.anchor_id)

    def status(self, facts, *, choices=()):
        if not self.plugin._status or self.budget and self.budget.closed:
            return ""
        return self.plugin._status.compose(
            self.message, self.ctx, facts, question=self.question, personality=self.personality, choices=choices,
            guard=lambda: self.plugin._delivery_guard(self.message, self.ctx.response_guard, self.snapshot, self.personality))


def person_status(items, *, unverified=False):
    if unverified:
        return {"本群资料核对": "查到了相关群内资料，但没能核实出可以回答当前问题的可靠结论"}
    notes = []
    for item in items:
        name, state = item["对象"], item["状态"]
        if state == "需要消歧":
            notes.append(f"「{name}」对应多个不同身份，需要对方 @ 我并引用他自己发过的一条消息，或同时 @ 我和他")
        elif state == "未找到人物":
            subject = f"「{name}」" if name else "对方提到的那个人"
            notes.append(f"还没从本群记录里确认{subject}是哪个账号，需要补微信昵称，或 @ 我并引用他自己发过的一条消息")
        elif state == "没有本人原话":
            notes.append(f"找到了{name}的账号，{item['范围']}里没有查到他的发言")
        elif state == "关键词未命中":
            notes.append(f"{item['范围']}里有{name}的发言，没搜到包含「{'、'.join(item['关键词'])}」的原话")
        else:
            notes.append(f"{name}：{state}" if not item.get("范围") else f"{name}（{item['范围']}）：{state}")
    return {"本群资料查询": "；".join(dict.fromkeys(notes))}
