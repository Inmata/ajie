"""按本轮所需的证据决定查询范围、补问和取材。"""
import re
from contextlib import contextmanager, nullcontext
from dataclasses import replace, field

from wxbot_framework import diagnostics as diag
from wxbot_framework.conversation import foreground_trace as trace
from wxbot_framework.conversation.slow_replies import PUBLIC_WAIT, RESEARCH_WAIT
from wxbot_framework.conversation.public_search import (PublicTurn, can_anchor_public, is_open_lookup,
                                                        is_refinement, is_topic_change, mixed_request)
from wxbot_framework.conversation.person_search import requested_history, resolve_request
from wxbot_framework.conversation.preview import history_preview
from wxbot_framework.conversation.dialogue import Dialogue, resolve_reply_quote
from wxbot_framework.conversation.context_tools import ContextToolError
from wxbot_framework.conversation.answer_material import (MaterialIntent, gather_answer_material,
                                                          gather_local_material, interpret_scope,
                                                          material_needs)
from wxbot_framework.conversation.correction_capture import capture_corrections
from wxbot_framework.conversation.correction_lookup import CorrectionMatches, route as route_corrections
from wxbot_framework.conversation.mention_tools import SEARCH_RETRY_SECONDS, is_search_retry
from wxbot_framework.conversation.reply_review import VOICE_CAPABILITY, correction_evidence, repeated_action
from wxbot_framework.conversation.turns import turn_intents, turn_key
from wxbot_framework.integrations.llm import LLMContentBlocked, LLMError
from wxbot_framework.messaging.mentions import local_quote, strip_at_labels
from wxbot_framework.conversation.utterance import QA
from wxbot_framework.conversation.authorship import ACCOUNT, BOT, MEMBER, quote_role

from .research_notice import ResearchNotice
from plugins._shared.availability import enabled
from plugins._shared.songs import SONG_CAPABILITY
from plugins._shared.images import MAX_REFERENCES, SELF_AVATAR_HINT, asks_portrait_list
from .reply_turn import _tool_followup, _remember_tool_followup, deep_lookup, person_status
from .reply_delivery import ReplyDelivery

CATCH_UP = re.compile(r"补个?课|(?:最后|最终|后来).{0,4}(?:定|说好)|(?:刚才|刚刚|昨晚|昨天).{0,8}(?:聊|讨论)")


RESEARCH_ACK_DELAY = 0.1  # 很快就结束的查询不用再调用一次模型写接单。


class ReplySources:
    """先确定问题依据，再取证。数据不够时在取材阶段作答或询问缺少的条件。"""

    def __init__(self, turn, recall):
        self.turn = turn
        self.recall = recall
        self.routing = self.personal = self.investigation = self.evidence = None
        self.route = "按需"
        self.fresh = self.learned = False
        self.small_talk = False
        self.public_summary = self.research_notes = ()

    def prepare(self):
        self._snapshot()
        self._route()
        yield from self._gather_history()
        self._resolve_intent()
        delivery = ReplyDelivery(self.turn, self)
        self._match_corrections()
        if not self.matches.ambiguous and not (yield from self._research(delivery)):
            return None
        if self.matches.ambiguous:
            reply = self.turn.status({"话题不明确": "这句话可能指不同话题，需要问清对方问的是哪一个"},
                                     choices=self.matches.ambiguous)
            if reply:
                yield from delivery.respond(reply, QA)
            return None
        self.turn.mark("纠错与取材")
        if (yield from self._resolve_coverage(delivery)):
            return delivery

    def _snapshot(self):
        turn = self.turn
        plugin, message, ctx = turn.plugin, turn.message, turn.ctx
        clean_query, budget = turn.question, turn.budget
        self.images = enabled(ctx, message, "tools.image")
        self.search = enabled(ctx, message, "tools.search")
        self.catch_up = self.recall and CATCH_UP.search(clean_query)
        turn.snapshot = (plugin.members.conversation_snapshot(message, group_limit=100, group_only=True)
                    if self.catch_up else plugin.members.conversation_snapshot(message))
        turn.mark("快照")
        self.raw_quote = message.data.get("quote") or {}
        self.quote_is_local = local_quote(message.chat_id, self.raw_quote)
        self.routing_snapshot = turn.snapshot
        self.origin = (quote_role(plugin.members, message.chat_id, self.raw_quote, turn.snapshot.anchor_id)
                       if self.raw_quote and self.quote_is_local else MEMBER)
        self.quote_is_bot = self.origin == BOT
        if trace.enabled():
            diag.emit("front.snapshot", target_ref=trace.row_ref(turn.snapshot.anchor_id),
                      native_ref=trace.native_ref(self.raw_quote.get("svrid")) if self.quote_is_local else None,
                      revision=turn.revision,
                      version=turn.snapshot.generation, count=len(turn.snapshot.messages),
                      role="bot" if self.quote_is_bot else "account" if self.origin == ACCOUNT else
                      "member" if self.raw_quote else "none",
                      scene=(("当前提问", clean_query), ("引用作者", self.raw_quote.get("name")),
                             ("引用原文", self.raw_quote.get("text")), ("联网", "开启" if self.search else "关闭"),
                             ("图片", "开启" if self.images else "关闭"), ("查记录", "开启" if self.recall else "关闭")))
        self.quote_hint = None
        if self.raw_quote:
            author = self.origin if self.origin != MEMBER else self.raw_quote.get("name") or MEMBER
            self.quote_hint = {"text": self.raw_quote.get("text") or "", "作者": author}
        try:
            self.judge = getattr(ctx, "jev", None)
        except ValueError:
            self.judge = None
        self.inventory = self.images and asks_portrait_list(clean_query)
        self.notices = ResearchNotice(plugin._status, message, ctx, turn.snapshot, turn.personality,
            lambda: plugin._delivery_guard(message, ctx.response_guard, self.routing_snapshot, turn.personality),
            budget, RESEARCH_ACK_DELAY)
        self.notices.state.expected = bool(not turn.plain and clean_query and not turn.revision)
        self.notices.state.reason = "no_answer"

    def _route(self):
        turn = self.turn
        plugin, message, clean_query = turn.plugin, turn.message, turn.question
        budget = turn.budget
        self.search_key = turn_key(message)
        with plugin._followup_lock:
            previous_web = _tool_followup(plugin._last_searches, self.search_key, message.received_at, SEARCH_RETRY_SECONDS)
        recent_own = [(strip_at_labels(str(row.get("text") or "")).strip(), row.get("id"))
                      for row in reversed(turn.snapshot.messages) if not row.get("bot_generated")]
        self.prior_question, prior_id = next(((line, row_id) for line, row_id in recent_own
                                          if line and not is_open_lookup(line)),
                                         (turn.previous.question if turn.previous else "", None))
        saved_subject = previous_web[1] if previous_web else ""
        same_web = bool(saved_subject and self.prior_question and not is_topic_change(self.prior_question)
                        and (self.prior_question in saved_subject or saved_subject in self.prior_question))
        if same_web:
            self.prior_question = saved_subject
        self.refined = bool(same_web and is_refinement(clean_query))
        lookup_only = is_open_lookup(clean_query) or is_search_retry(clean_query)
        follow_public = bool(lookup_only and not is_topic_change(self.prior_question)
                             and (can_anchor_public(self.prior_question) or same_web))
        self.web = PublicTurn(clean_query, prior=self.prior_question if self.refined or follow_public else "",
                         notify=lambda: self.notices.running(self.web.subject or clean_query, public=True))
        if not self.search:
            self.web.allowed = False
        if trace.enabled():
            diag.emit("public.anchor", parent=self.web.trace_ref, target_ref=trace.row_ref(prior_id),
                      selected=bool(self.refined or follow_public), cached=same_web, quoted=bool(self.raw_quote),
                      reason="refine" if self.refined else "follow" if follow_public else "current")
        web_slots = mixed_request(clean_query)
        self.addressed_for_web = bool(plugin._source(message) or message.data.get("_contextual_frame"))
        if budget is not None:
            with budget.lock:
                budget.public_addressed = self.addressed_for_web
        self.both_sources = False
        if not self.inventory:
            with turn.work("理解问题", turn.prepare_until):
                self.routing = material_needs(self.judge, clean_query, turn.snapshot, self.quote_hint, turn.previous)
            if lookup_only and self.search and not self.routing.history:
                # 纯追问交给直接查找路径。只有发起人给出过的公开主题可以外发，缺主题就问清。
                self.routing = MaterialIntent(route="按需")
            self.small_talk = self.routing.small_talk and not (self.raw_quote or self.refined or follow_public or web_slots)
            if self.routing.source_ready:
                web_slots = ()
            elif self.refined and self.web.allowed:
                self.routing = replace(self.routing, public=True, history="", route="按需")
            elif web_slots and self.web.allowed:
                self.routing = replace(self.routing, public=True, history=self.routing.history or "topic", route="定向查找")
            elif not self.web.allowed and self.routing.public:
                self.routing = replace(self.routing, public=False, correcting_public=False)
            if not self.recall:
                self.routing = replace(self.routing, history="", route="按需")
            self.both_sources = bool(self.web.allowed and self.routing.public and self.routing.history)
            if trace.enabled():
                diag.emit("front.route", route=trace.route(self.routing.route), allowed=self.web.allowed,
                          reason="web_blocked" if not self.web.allowed else "refine" if self.refined else
                          "mixed" if web_slots else "intent", selected=self.routing.public,
                          phase=trace.choice(self.routing.history) if self.routing.history else "none",
                          required=self.both_sources, available=self.routing.source_ready)
            turn.mark("取材判断")

    def _gather_history(self):
        turn = self.turn
        plugin, message, ctx = turn.plugin, turn.message, turn.ctx
        clean_query, budget = turn.question, turn.budget
        if self.recall and self.routing and not self.routing.source_ready and (self.routing.history or self.raw_quote.get("ref_type") not in ("3", "47")):
            @contextmanager
            def research_guard():
                plugin._ensure_running()
                with ctx.response_guard(self.routing_snapshot, turn.personality):
                    yield

            self.route = self.routing.route
            self.evidence = self.recall.evidence(turn.snapshot, message, profiles=True,
                                           guard=research_guard, display_timezone=getattr(ctx, "display_timezone", None),
                                           history_request=self.routing.history)
            request = None
            if self.routing.history not in ("topic", "bot") and (self.routing.history or self.route in ("人物详析", "定向查找", "群内取材", "未判定")):
                request = resolve_request(self.evidence, clean_query, turn.previous)
            plan = None
            if self.route == "未判定" and request and not (request.issue and request.issue.get("对象")):
                try:
                    with turn.work("确认取材范围", turn.prepare_until):
                        model = ctx.llm if turn.can_prepare() else None
                        if callable(getattr(model, "complete_json", None)):
                            plan = interpret_scope(model, request.question or clean_query, self.evidence, self.quote_hint, turn.previous)
                except LLMContentBlocked:
                    raise
                except (LLMError, ContextToolError, TimeoutError, ValueError):
                    pass
                self.route = ("人物详析" if plan[-1] == "人物详析" else "群内取材") if plan else "近期点评"
                self.routing = MaterialIntent(route=self.route)
                if not plan:
                    request = None
            ctx.logger.info("艾特取材入口：锚点=%s 范围=%s 原话委托=%s", turn.snapshot.anchor_id, self.route, self.routing.history or "无")
            if (request and (not request.issue or not request.issue.get("对象"))) or (self.routing.history and not request):
                if budget is not None:
                    turn.prepare_until = budget.local_research(
                        deep=not self.routing.public and deep_lookup(clean_query, self.route))
                try:
                    model = ctx.llm if turn.can_prepare() else None
                except ValueError:
                    model = None
                self.evidence.summary_model = model
                if trace.enabled():
                    diag.emit("history.begin", route=trace.route(self.route), target_ref=trace.row_ref(turn.snapshot.anchor_id),
                              selected=bool(budget and budget.deep_research), fixed=turn.prepare_until is not None)
                yield RESEARCH_WAIT if budget and budget.deep_research else None
                question = request.question if request and request.question else clean_query
                with self.notices.running(question), turn.work("查群聊资料", turn.prepare_until, reserve_llm=2, research=True):
                    self.investigation = gather_local_material(model, self.evidence, clean_query, self.quote_hint,
                        request if request and not request.issue else None, previous=turn.previous, route=self.route,
                        guard=research_guard, logger=ctx.logger, plan=plan)
                self.personal = self.investigation.person_queries if self.investigation else ()
                if request and request.question != clean_query:
                    for item in self.personal:
                        item["承接的问题"] = request.question
            elif request:
                self.personal = requested_history(self.evidence, clean_query, request=request)

    def _resolve_intent(self):
        turn = self.turn
        plugin, message, ctx = turn.plugin, turn.message, turn.ctx
        clean_query = turn.question
        audio = "voice.send" in getattr(ctx, "capabilities", ())
        self.voice_supported = audio and enabled(ctx, message, "media.voice")
        self.voice_capability = (VOICE_CAPABILITY if self.voice_supported else "")
        if audio and enabled(ctx, message, "media.song"):
            self.voice_capability += SONG_CAPABILITY
        if not audio:
            self.voice_capability = "当前连接无法发送微信语音条。"
        with turn.work("理解问题", turn.prepare_until):
            self.intents = {"photo_inventory"} if self.inventory else set()
            if not (self.inventory or self.personal or self.small_talk):
                self.intents = turn_intents(self.judge, clean_query, quote=self.quote_hint, previous=turn.previous)
                # 引用本账号需要按回执核实作者，给定条件充足也不能把手发算成自己的话。
                if self.routing and self.routing.source_ready and self.origin == MEMBER:
                    self.intents.discard("correction")
                if not self.images:
                    self.intents.discard("photo_inventory")
        turn.mark("意图判断")
        if "correction" in self.intents and self.origin != MEMBER:
            # 引用本账号也要先过可见范围；不能因作者未确认绕过去读取已清空语音。
            self.quote, self.missing_quote = None, ""
        else:
            self.quote, self.missing_quote = resolve_reply_quote(self.raw_quote, message.chat_id, plugin.members)
        if self.quote and self.raw_quote and self.origin != MEMBER:
            self.quote = {**self.quote,"name":self.origin,"角色":self.origin}
        if not self.raw_quote and self.quote is None and self.routing and self.routing.previous_quote:
            self.quote = self.routing.previous_quote
        self.self_facts = {}
        if "photo_inventory" in self.intents and not self.recall:
            self.self_facts["本群档案照"] = "本群已关闭人物取材，本轮没有查询名单或数量。"
        elif "photo_inventory" in self.intents:
            with ctx.service("tools.image", message.chat_id) as images:
                if images:
                    portraits = images.profiles(turn.snapshot).portraits
                    self.self_facts["本群可用人物档案照"] = [p["name"] for p in portraits.people.values()]
                    self.self_facts["档案照人数"] = len(portraits.people)
                    if self.inventory:
                        self.self_facts["本次动作"] = "按实际名单逐个说出名字，用自己的话简短回答；历史对话里猜的数量与名单无关。"
                    if "group.image.send" in ctx.capabilities:
                        self.self_facts["本群生图能力"] = f"本群可按名单选人画合照，每人一张；参考图最多{MAX_REFERENCES}张，优先点名人物，余位随机抽取。"
                    else:
                        self.self_facts["本群生图能力"] = "当前微信连接无法发图。"
        elif self.images and SELF_AVATAR_HINT.search(clean_query):
            with ctx.service("tools.image", message.chat_id) as images:
                portrait = images.profiles(turn.snapshot).bot_portrait if images else None
            if portrait:
                self.self_facts["本群头像"] = (
                    f"你自己的头像是本群照片档案里「{portrait['name']}」的档案照。"
                    "群友直接对你聊这张头像时按档案照接话。引用和转述中的人称按原话的发言者与对象理解。"
                    "这里只确认照片归属，照片内容、挑选经过和微信头像状态没有记录。")
        if "correction" in self.intents or (turn.previous and turn.previous.voice_action and not clean_query):
            self.self_facts["语音能力"] = self.voice_capability
        if turn.previous and turn.previous.voice_action and not clean_query:
            self.self_facts["同一发言者上一轮的语音结果"] = turn.previous.voice_action
        if "correction" in self.intents and not self.personal:
            repeat = repeated_action(plugin.members, turn.snapshot, self.raw_quote.get("svrid")) if self.quote_is_local else None
            if repeat:
                self.self_facts["本群最近的自动接话"] = repeat
            with turn.work("查群聊资料", turn.prepare_until):
                self.originals = correction_evidence(self.judge if turn.can_prepare() else None, plugin.members, turn.snapshot, message,
                                                clean_query, quote=self.quote_hint if self.origin != MEMBER else None,
                                                quote_id=self.raw_quote.get("svrid", "") if self.origin != MEMBER else "") if self.recall else []
            turn.mark("纠错取证")
            own_lines = [row for row in self.originals if row["角色"] == BOT]
            self.self_facts["原话核对"] = ("本群未启用历史检索，仅依据眼前对话" if not self.recall else
                                   "找到相关聊天原文" if self.originals else "本群最近14天没有找到对应的聊天原话")
            self.self_facts["机器人原话"] = own_lines
            self.self_facts["群友原话"] = [row for row in self.originals if row["角色"] == MEMBER]
            self.self_facts["本账号发言（手发或自动未确认）"] = [row for row in self.originals if row["角色"] == ACCOUNT]
            if self.recall:
                turn.snapshot = replace(turn.snapshot, history=tuple(row for row in turn.snapshot.history
                                   if not (row.get("bot_generated") or row.get("is_self"))))
            if turn.previous and turn.previous.voice_action and (not self.raw_quote or any(r["形式"] == "微信语音" for r in own_lines)):
                self.self_facts["同一发言者上一轮的语音结果"] = turn.previous.voice_action

        self.corrections = getattr(self.recall.knowledge, "corrections", None) if self.recall else None
        self.matches = CorrectionMatches()

    def _find_corrections(self, found, more=()):
        turn = self.turn
        plugin, ctx, clean_query = turn.plugin, turn.ctx, turn.question
        if not found:
            return CorrectionMatches()
        with turn.work("查已核实的纠错", turn.prepare_until):
            return route_corrections(found, clean_query, self.judge if turn.can_prepare() else None,
                                     quote=self.quoted_text, recent=(*self.recent, *more), used=self.used,
                                     now=plugin.members.now(), logger=ctx.logger, anchor_id=turn.snapshot.anchor_id)

    def _match_corrections(self):
        turn = self.turn
        plugin = turn.plugin
        self.quoted_image = self.raw_quote.get("ref_type") in ("3", "47")
        self.facts = self.corrections.list(turn.snapshot.room) if self.corrections is not None and not (
            self.inventory or self.personal or self.routing and self.routing.source_ready) else []
        chain = ()
        self.quoted_text = ""
        self.recent = [{"消息编号": row["id"], "发言人": row.get("speaker_name"), "内容": history_preview(row["text"], 300)}
                  for row in self.routing_snapshot.history[-8:]] if self.facts else []
        self.used = ()

        if self.facts:
            preview = strip_at_labels(self.raw_quote.get("text") or "").strip()
            native_id = self.raw_quote.get("svrid") or ""
            if self.quote_is_local and (native_id or preview):
                chain = plugin.members.reference_chain(self.routing_snapshot, native_id, preview)
            self.quoted_text = "\n".join(history_preview(row["text"], 350) for row in chain) or preview
            self.used = self.corrections.used(turn.snapshot.room, tuple(row["id"] for row in chain))
            if turn.previous and turn.previous.question:
                self.recent.append({"发言人": "同一发言者上一轮", "内容": history_preview(turn.previous.question, 300)})
            if not self.quoted_image:
                self.matches = self._find_corrections(self.facts)

    def _research(self, delivery):
        turn = self.turn
        message, ctx = turn.message, turn.ctx
        clean_query, budget = turn.question, turn.budget
        try:
            planning_model = getattr(ctx, "llm", None)
        except ValueError:
            planning_model = None

        if ((self.personal or self.investigation is not None) and not self.both_sources
                or not callable(getattr(planning_model, "complete_json", None))
                or self.missing_quote or self.quoted_image or self.inventory or not turn.can_prepare()):
            return True
        target_quote = self.quote or self.quote_hint
        if "correction" in self.intents and (self.quote_is_bot or (not target_quote and self.originals)):
            target_quote = {"已核对的聊天原话": self.originals} if self.originals else None
        if self.routing is None or "correction" in self.intents and target_quote and target_quote.get("已核对的聊天原话"):
            with turn.work("理解问题", turn.prepare_until):
                self.routing = material_needs(self.judge, clean_query, turn.snapshot, target_quote, turn.previous)
        self.fresh, self.route, correcting_public = self.routing.public, self.routing.route, self.routing.correcting_public
        if correcting_public and self.web.allowed and not self.web.subject:
            self.web.bind(clean_query, correction=True)
        self.fresh = self.web.allowed and (bool(self.matches.refresh) or (self.fresh and (not self.matches.answers or correcting_public)))
        learning = self.corrections is not None and (correcting_public or "correction" in self.intents or self.matches.refresh)
        has_link = "https://" in message.text or "http://" in message.text

        def verify_correction(sources):
            if budget is not None:
                with budget.lock:
                    budget.llm_limit = 6
            with turn.work("核对纠错来源", turn.prepare_until):
                links, may_read_public = self.web.correction_sources(public_correction=correcting_public)
                ids = capture_corrections(planning_model, self.judge, ctx, message, turn.snapshot, clean_query, target_quote,
                                          sources, self.matches, public_links=links, may_read_public=may_read_public,
                                          guard=lambda: ctx.response_guard(turn.snapshot, turn.personality), store=self.corrections)
            if not ids:
                return False
            self.facts = self.corrections.list(turn.snapshot.room)
            self.matches = self._find_corrections(self.facts)
            return any(row.id in ids for row in self.matches.answers)

        if learning and (has_link or "correction" in self.intents) and turn.can_prepare():
            yield
            self.learned = verify_correction(())
            if self.learned:
                self.fresh = False
        gather_local = (self.recall and self.route in ("人物详析", "定向查找", "群内取材")
                        and not self.intents.intersection({"correction", "photo_inventory"}))
        if not self.learned and turn.can_prepare() and (self.fresh or (gather_local and not self.matches.answers)):
            progress = getattr(getattr(budget, "reply_state", None), "public", None)
            if self.fresh and progress:
                progress.state = "planned"
            if self.fresh and (turn.plugin.tools is None or len(self.web.subject) < 2):
                missing = len(self.web.subject) < 2
                reason = "topic_missing" if missing else "unavailable"
                if progress:
                    progress.state = reason
                if trace.enabled():
                    diag.emit("public.skip", parent=self.web.trace_ref, reason=reason)
                self.research_notes = (("没有启动公开搜索，还不清楚要查哪个公开对象。能给个名称或标题吗？"
                                        if missing else "联网工具不可用，本次没有启动公开搜索"),)
                if self.both_sources and self.investigation and self.investigation.local:
                    self.fresh = False
            else:
                yield from self._gather_sources(planning_model, target_quote)
        if learning and not self.learned and turn.can_prepare():
            sources = self.investigation.sources if self.investigation else ()
            has_search_link = any(row.get("类别") == "公开搜索结果" and "http" in row["内容"] for row in sources)
            history_ids = {row["id"] for row in turn.snapshot.history[-10:]}
            has_new_local = "correction" in self.intents and any(
                item.get("类别") == "群友原话" and item.get("消息编号") not in history_ids for item in sources)
            if has_search_link or has_new_local:
                self.learned = verify_correction(sources)
        if self.fresh and not (self.investigation and self.investigation.public):
            if self.matches.answers and not self.matches.refresh:
                yield from delivery.respond("；".join(row.statement.rstrip("。") for row in self.matches.answers) + "。", QA)
            elif self.investigation and any(row.get("类别") == "公开搜索结果" for row in self.investigation.sources):
                turn.public_limit()
            elif self.addressed_for_web:
                state = self.research_notes or ("本次没有启动公开搜索，无法据此核实",)
                ctx.logger.info("公开查询无正文资料：消息=%s 已调用=%d", turn.snapshot.anchor_id, len(self.web.attempts))
                turn.no_result({"公开查询状态": "；".join(state)})
            return False
        return True

    def _gather_sources(self, planning_model, target_quote):
        turn = self.turn
        plugin, message, ctx = turn.plugin, turn.message, turn.ctx
        clean_query, budget = turn.question, turn.budget
        if budget is not None:
            with budget.lock:
                if not self.fresh:
                    turn.prepare_until = budget.local_research(
                        deep=not self.routing.public and deep_lookup(clean_query, self.route))
                else:
                    budget.llm_limit = max(5, budget.llm_limit)
        lookup = None
        if self.fresh:
            runner = plugin._tools(ctx, message)
            runner.public = self.web
            lookup = runner.search
        local_part = self.investigation if self.both_sources and self.fresh else None
        try:
            if not self.fresh and budget and budget.deep_research:
                yield RESEARCH_WAIT
            else:
                yield PUBLIC_WAIT if self.fresh and lookup is not None else None
            if not self.fresh:
                progress = self.notices.running(clean_query)
            elif lookup and self.web.names_source:
                progress = self.notices.prepare_public(self.web.subject)
            else:
                progress = nullcontext()
            with progress, turn.work("联网查资料" if self.fresh else "查群聊资料", turn.prepare_until,
                      reserve_llm=0 if self.fresh else 2, research=not self.fresh):
                self.investigation = gather_answer_material(
                    planning_model, plugin.members, self.recall.knowledge if self.recall else None, message, turn.snapshot,
                    "\n".join((self.prior_question, clean_query)) if self.refined else clean_query, target_quote,
                    current=self.fresh, search=lookup, guard=lambda: ctx.response_guard(turn.snapshot, turn.personality),
                    logger=ctx.logger, evidence=self.evidence if not self.fresh else None, previous=turn.previous, route=self.route,
                    allocate=self.web.batch if self.fresh else None)
                if self.investigation and self.investigation.person_queries:
                    self.personal = self.investigation.person_queries
        except LLMContentBlocked:
            raise
        except (LLMError, TimeoutError) as error:
            ctx.logger.info("群聊取材未完成：%s", type(error).__name__)
        if self.fresh:
            self.research_notes = self.web.gaps()
            if self.web.attempts:
                with plugin._followup_lock:
                    _remember_tool_followup(plugin._last_searches, self.search_key, message.received_at,
                                           (self.web.subject, self.web.subject))
            if local_part:
                if self.investigation and self.investigation.public:
                    if local_part.local:
                        self.investigation = replace(self.investigation, local=local_part.local + self.investigation.local)
                    else:
                        executed = local_part.coverage and local_part.coverage.get("查询结果")
                        self.public_summary = (("本群旧记录没有找到能支持本次问题的原话" if executed else
                                           "本群记录查询未执行，无法判断群里是否讨论过"),)
                    self.personal = None
                elif local_part.local:
                    self.investigation = local_part
                    self.fresh = False
                    if not self.research_notes:
                        self.research_notes = ("这次没能核实对应的公开资料",)
            if self.fresh and self.both_sources and not local_part:
                self.public_summary = ("本群资料本次未查到可用依据",)
        if self.investigation is not None and self.facts and not self.matches.facts and not self.matches.refresh:
            more = [{"消息编号": item.get("消息编号"), "发言人": item.get("发言人"),
                     "内容": history_preview(item["内容"], 300)} for item in self.investigation.local
                    if item.get("消息编号")]
            if more:
                self.matches = self._find_corrections(self.facts, more)

    def _resolve_coverage(self, delivery):
        turn = self.turn
        plugin, message, ctx = turn.plugin, turn.message, turn.ctx
        clean_query, budget = turn.question, turn.budget
        self.answer_question = clean_query
        self.cited_local = bool(self.investigation and self.investigation.coverage and self.investigation.local and not self.fresh)
        if self.investigation and self.investigation.coverage:
            self.quote = None
            self.facts, self.matches = (), CorrectionMatches()
            for field in ("原话核对", "机器人原话", "群友原话"):
                self.self_facts.pop(field, None)
            self.self_facts["本轮取材范围和判断"] = self.investigation.coverage
            if turn.save_scope and "来源" in self.investigation.coverage:
                turn.save_scope({**{k: self.investigation.coverage[k] for k in ("人物", "来源", "范围")},
                            "原话委托": self.investigation.coverage.get("原话委托", ""), "版本": turn.snapshot.generation})
            turn.snapshot = replace(turn.snapshot, messages=(), group_messages=(), history=(), participants=())
            if not self.investigation.local and self.investigation.coverage.get("需要确认"):
                yield from delivery.respond(self.investigation.coverage["需要确认"], QA)
                return
            if not self.investigation.local and not self.personal:
                note = self.investigation.coverage.get("判断")
                failures = {"取材调用次数已用完": "这次给我的模型调用预算不够用，还没把群里的历史资料查完，不是不想查",
                            "等待取材计划超时": "这次查历史资料的时间预算到了，还没查完，不是不想查",
                            "取材计划无法执行": "确定怎么查群记录时出了问题",
                            "取材模型请求失败": "这次去查群记录时模型请求没连上，还没查到资料"}
                if not self.investigation.coverage.get("查询结果") and (
                        note in failures or self.investigation.coverage.get("来源")):
                    reason = failures.get(note, "没有形成可执行的查询")
                    turn.no_result({"本群资料查询": f"{reason}；本次实际查询未执行，有没有相关记录还不知道"})
                    return
                if note in failures:
                    turn.no_result({"本群资料查询": failures[note] + "；只执行了部分查询，不能断定没有相关记录"})
                    return
                if self.investigation.coverage.get("来源"):
                    labels = {"read_profile": "档案", "search_messages": "原话", "summarize_person": "总结", "read_corrections": "更正"}
                    sources = "、".join(labels[name] for name in self.investigation.coverage["来源"])
                    people = "、".join(self.investigation.coverage.get("人物", ()))
                    state = {"本群资料查询": f"从{people or '本群'}允许查的{sources}里没有找到能回答这个问题的资料"}
                else:
                    state = {"本群资料查询": "还没确认可以查哪些群内资料或哪个时段，需要对方说具体一点"}
                text = turn.status(state)
                if text:
                    yield from delivery.respond(text, QA)
                return
        if self.personal:
            if not any(item["消息"] or item.get("资料") for item in self.personal) and not (self.investigation and self.investigation.local):
                text = turn.status(person_status(self.personal))
                if text:
                    yield from delivery.respond(text, QA)
                return
            earlier = self.personal[0].get("承接的问题")
            if earlier:
                self.answer_question = f"请接着回答此前的问题：{earlier}\n群友补充的身份线索：{clean_query}"
            self.self_facts["本轮本人历史检索"] = [{key: value for key, value in item.items()
                if key in ("工具", "状态", "对象", "范围", "覆盖条数", "关键词", "返回条数", "还有更多", "承接的问题")} for item in self.personal]
            ctx.logger.info("本人历史检索：锚点=%s 状态=%s 原话=%s", turn.snapshot.anchor_id,
                            [item["状态"] for item in self.personal],
                            [[row["消息编号"] for row in item["消息"]] for item in self.personal])
            turn.snapshot = replace(turn.snapshot, messages=(), group_messages=(), history=(), participants=())
            self.quote = None
        if self.catch_up and not self.missing_quote and not self.self_facts and self.investigation is None and not self.matches.facts:
            rows = turn.snapshot.group_messages
            with turn.work("写回复", budget.answer_until if budget else None):
                reply = Dialogue(ctx.llm_for(message, personality=turn.personality, for_reply=True, speaker=message.sender_id),
                                 display_timezone=ctx.display_timezone).catch_up(rows, clean_query, quote=self.quote)
            plugin._ensure_running()
            yield from delivery.respond(reply, QA)
            ctx.logger.info("群聊补课完成：记录=%d", len(rows))
            return
        return True
