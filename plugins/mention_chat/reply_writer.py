"""把取材组织成答复，审核后交给发送阶段。"""
import json
import re
from contextlib import nullcontext
from dataclasses import replace

from wxbot_framework import diagnostics as diag
from wxbot_framework.conversation import foreground_trace as trace
from wxbot_framework.conversation.evidence_answer import (CITATION_PROMPT, PROFILE_PROMPT, extract_references,
                                                          source_view)
from wxbot_framework.integrations.reply_budget import ReplyCallLimit, ReplyExpired
from wxbot_framework.integrations.reply_segment import SegmentWrite
from wxbot_framework.conversation.dialogue import SYSTEM, Dialogue
from wxbot_framework.conversation.context_tools import MentionContext, prefetch_mention_context
from wxbot_framework.conversation.answer_material import review_current_answer
from wxbot_framework.conversation.correction_lookup import candidates as correction_candidates
from wxbot_framework.conversation.mention_tools import ToolOutcome, ToolResult, strip_links
from wxbot_framework.conversation.reply_review import ReplyReview, reply_evidence, review_cited_reply, review_reply
from wxbot_framework.conversation.turns import same_topic_reference
from wxbot_framework.conversation.tool_router import ACCEPTED, REJECTED
from wxbot_framework.recent_images import RECENT_IMAGES
from wxbot_framework.integrations.llm import (LLMConnectionError, LLMContentBlocked, LLMError, LLMFormatError,
                                              LLMTimeoutError)
from wxbot_framework.conversation.utterance import DETAIL, QA, classify_tier
from wxbot_framework.conversation.authorship import ACCOUNT

from plugins._shared.availability import enabled
from .features import feature_note
from plugins._shared.voice import FIXED_VOICE_PROMPT, VOICE_PROMPT, voice_reply_format
from .reply_turn import wants_detail, person_status

MEANING_QUESTION = re.compile(r"(?:什么|啥)意思[啊呀呢嘛吧]?[？?！!。]*$")
GROUP_ATTRIBUTION = re.compile(r"(?:群里|刚才|刚刚).{0,5}谁|谁.{0,6}(?:刚才|刚刚|说过|说的|讲过|发过|发的)")
VOICE_ACTION_WORDS = re.compile(r"语音|朗读|念给")


VISION_RESERVE_SECONDS = 50  # 看图最迟在总截止前这么久结束，给写正文、核对和发送留时间


class ReplyWriter:
    """同一份取材可以重写和复核，不重复发起已经完成的联网与群内查询。"""

    def __init__(self, turn, sources, delivery):
        self.turn = turn
        self.sources = sources
        self.delivery = delivery

    def run(self):
        self._context()
        yield from self._tools()
        self._writing_options()
        self._continuation()
        draft = self._draft()
        if draft is None:
            return
        reviewed = self._review(*draft)
        if reviewed is None:
            return
        yield from self._deliver(*reviewed)

    def _context(self):
        turn = self.turn
        sources = self.sources
        delivery = self.delivery
        plugin, message, ctx = turn.plugin, turn.message, turn.ctx
        clean_query, budget = turn.question, turn.budget
        self.form = sources.investigation.coverage.get("答复方式") if sources.cited_local else None
        self.detailed_local = bool(sources.cited_local and budget and budget.deep_research)
        self.detail = self.form == "人物详析" or (self.form != "简答" and (self.detailed_local or wants_detail(clean_query)))
        tools = sources.recall.tools if sources.recall else None
        self.recent_only = sources.route == "近期点评" and sources.investigation is None
        if self.recent_only and not (sources.personal or sources.investigation):
            turn.snapshot = replace(turn.snapshot, messages=(), group_messages=turn.snapshot.history[-8:])
        if not sources.recall or self.recent_only or sources.personal or sources.investigation and sources.investigation.coverage:
            self.context = MentionContext([], None, None, [])
        elif sources.investigation is not None:
            self.context = MentionContext([], tools.call("speaker_style", room=message.chat_id, wxid=message.sender_id),
                tools.call("speaker_profile", room=message.chat_id, wxid=message.sender_id), [])
        else:
            self.context = prefetch_mention_context(tools, message.chat_id, message.sender_id, clean_query)
        turn.mark("上下文")
        self.reviewer = plugin._tools(ctx, message).router.jev if plugin.tools is not None else None
        if sources.self_facts:
            self.reviewer = sources.judge
        linked=message.data.get("_contextual_frame")
        if enabled(ctx, message, "tools.vision") and sources.raw_quote.get("ref_type") == "3" and not (linked and linked.quoted_image):
            RECENT_IMAGES.restore_sent(plugin.members, message.chat_id, quote=sources.raw_quote, source_id=turn.snapshot.anchor_id)
            turn.mark("找回引用图")
        self.options = {"detail": True} if self.detail else {}
        if linked and linked.generation==turn.snapshot.generation and linked.note:
            self.options["turn_context"]=linked.note
        if delivery.text_only:
            self.options["turn_context"] = ("本人持续文字偏好已保存。" +
                ("管理员固定语音仍生效，须说明该冲突，不能承诺本轮只发文字。" if delivery.fixed_voice else "后续默认文字回复。"))
        if self.recent_only:
            self.options["turn_context"] = "\n".join(filter(None, (self.options.get("turn_context"),
                "按照说话顺序读眼前这段对话。用户在接着某人的发言问怎么看，就直接说这人表达了什么、你如何评价，"
                "用对方刚说的具体内容解释理由。只评价这件事，别用‘我不了解他’代替看法。"
                "用户已经点名、但眼前没有这个人的言行时，直接问想点评哪件事，还是想结合以往记录整体评价。"
                "本轮没有查档或查历史，不声称此人没有记录、没有绑定或不在群里。只有分不清指谁时才问名字。")))
        self.source_ready = sources.routing and sources.routing.source_ready and not sources.intents.intersection({"correction", "photo_inventory"})
        if self.source_ready:
            self.options["turn_context"] = "\n".join(filter(None, (self.options.get("turn_context"),
                "本轮依据限于眼前给定的内容。按给定前提分析时，保留条件，直接说能推出什么；没有做外部查证。")))

    def _tools(self):
        turn = self.turn
        sources = self.sources
        delivery = self.delivery
        plugin, message, ctx = turn.plugin, turn.message, turn.ctx
        clean_query, budget = turn.question, turn.budget
        if (sources.inventory or sources.personal or sources.investigation and sources.investigation.coverage
                or (self.recent_only or self.source_ready or sources.small_talk)
                and not (sources.fresh or sources.missing_quote or sources.quoted_image)):
            self.outcome = ToolOutcome()
        elif sources.fresh and sources.investigation is not None:
            self.outcome = ToolOutcome(results=[ToolResult("search", True, text=item["内容"])
                                           for item in sources.investigation.public])
        elif sources.missing_quote:
            self.outcome = ToolOutcome(ask=sources.missing_quote)
        elif sources.matches.answers and not sources.quoted_image:
            self.outcome = ToolOutcome()
        else:
            vision_until = None
            if budget is not None:
                vision_until = budget.deadline - VISION_RESERVE_SECONDS
                if sources.quoted_image:
                    with budget.lock:
                        budget.stage = "看图"
            turn.mark("工具前")
            ctx.logger.info("艾特准备计时：消息=%s %s", turn.snapshot.anchor_id, " ".join(turn.marks))
            self.outcome = yield from plugin._run_tools(message, ctx, clean_query, turn.snapshot, resolved_quote=sources.quote, follow=turn.plain,
                                                 group_context=self.context.search_scope(turn.snapshot.history),
                                                 stop_at=turn.prepare_until, vision_until=vision_until, public=sources.web)
        delivery.pending_choices = self.outcome.image_choices
        self.material = [{"id": row["消息编号"], "name": item["对象"], "time": row["时间"], "text": row["内容"]}
                    for item in sources.personal or () for row in item["消息"]]
        if sources.investigation and sources.investigation.coverage:
            self.material = [{"来源编号":r["来源编号"], "id": r["消息编号"], "name": r["发言人"], "time": r["时间"], "text": r["内容"],
                         "类别": r["类别"], "起点": r.get("起点", 0),
                         **({"回复目标消息编号": r["回复目标消息编号"]} if "回复目标消息编号" in r else {})}
                        for r in sources.investigation.local if "消息编号" in r]
        if sources.voice_supported and turn.can_prepare():
            with turn.work("判断语音偏好", turn.prepare_until):
                with ctx.service("media.voice", message.chat_id) as voice:
                    if voice:
                        delivery.turn_voice = voice.update_preference(message, ctx, clean_query, self.reviewer)
                        delivery.text_only = voice.text_only(message, plugin.room_state)
        self.context = replace(self.context, person_messages=self.material)
        plugin._ensure_running()
        if turn.before_send is not None:
            turn.before_send()

    def _writing_options(self):
        turn = self.turn
        sources = self.sources
        delivery = self.delivery
        plugin, message, ctx = turn.plugin, turn.message, turn.ctx
        clean_query = turn.question
        if self.outcome.used:
            self.options["tool_results"] = self.outcome.payload()
        if sources.learned:
            self.options["turn_context"] = "\n".join(filter(None, (self.options.get("turn_context"),
                "本轮已核实纠正。适用时简洁交代更正和出处，不清楚的动机或后续省略。")))
        if self.outcome.context or self.outcome.ask:
            self.options["turn_context"] = "\n".join(filter(None, (self.options.get("turn_context"), self.outcome.context, self.outcome.ask)))
        local = tuple(row for row in sources.investigation.local if not (sources.personal or sources.investigation.coverage) or "消息编号" not in row) if sources.investigation else ()
        if local and (sources.personal or sources.investigation.coverage):
            self.options["person_sources"] = [source_view(row) for row in local] if sources.cited_local else local
        elif local:
            self.options["turn_context"] = "\n".join(filter(None, (self.options.get("turn_context"),
                "本轮已找到的群聊资料（档案保留类别；聊天总结是归纳，直接引语须采用本人原话）：" +
                json.dumps(local, ensure_ascii=False))))
        if (sources.recall and not (sources.self_facts or self.outcome.used or self.outcome.context or self.outcome.ask) and MEANING_QUESTION.search(clean_query)
                and (sources.quote or turn.can_prepare())):
            with turn.work("理解这句在接什么", turn.prepare_until):
                reference = plugin._meaning_reference(message, ctx, clean_query, turn.snapshot, sources.quote, quote_is_bot=sources.quote_is_bot)
            if reference:
                explanation = (f"本轮要解释的是所引用的本账号原话：{reference}。直接解释这句话的意思，别声称是你说的或猜测手发者是谁。"
                               if sources.raw_quote and sources.origin == ACCOUNT else
                    f"本轮要解释的原话由你自己说出：{reference}\n"
                    "直接用一句口语解释这段话想表达的意思。只谈你的本意，省去背景复述和对其他发言者言行、动机的归因。"
                )
                self.options["turn_context"] = "\n".join(filter(None, (self.options.get("turn_context"), explanation)))
        if sources.research_notes or sources.public_summary:
            self.options["turn_context"] = "\n".join(filter(None, (self.options.get("turn_context"),
                "【本轮各来源实际结果】" + "；".join((*sources.research_notes, *sources.public_summary)))))
        self.can_voice = delivery.fixed_voice or (not self.detail and not self.outcome.used and sources.voice_supported)
        if self.can_voice:
            self.options["system"] = SYSTEM + VOICE_PROMPT
            if delivery.fixed_voice:
                self.options["system"] += FIXED_VOICE_PROMPT
        self.options["system"] = "\n".join(filter(None, (self.options.get("system", SYSTEM), sources.voice_capability,
                                                       feature_note(ctx, message))))
        if sources.fresh:
            self.options["system"] = self.options.get("system", SYSTEM) + (
                "\n本轮核实的是近期可能变动的公开状态。以本轮可核对的公开资料为准，"
                "只答有依据的部分，按这次的问题点明还缺哪一项证据。已核实的事写出处和事件时间。"
                "群友转述或自己之前的话不能用作公开事实的证据。")
        self.correction_material = [{**fact.material(), "用途": use}
                               for use, rows in (("直接答案", sources.matches.answers), ("承接前提", sources.matches.premises))
                               for fact in rows]
        self.claims = None
        if sources.cited_local:
            self.options["system"] = self.options.get("system", SYSTEM) + CITATION_PROMPT
            if self.form == "人物详析":
                self.options["system"] += PROFILE_PROMPT
            if sources.investigation.coverage.get("逐人覆盖"):
                self.options["system"] += (
                    "\n按逐人覆盖的真实人数、原话条数和样本厚度说明比较范围。只就实际读到的片段举例、比较并给出看法。"
                    "未覆盖所有发言者时明确缺口，不得说全群第一；每人只有一两句也不等于了解了人，更不能把统计总数说成逐句读完。")

    def _continuation(self):
        turn = self.turn
        sources = self.sources
        delivery = self.delivery
        plugin, message, ctx = turn.plugin, turn.message, turn.ctx
        clean_query, budget = turn.question, turn.budget
        self.dialogue_scope = (
            turn.snapshot.generation, turn.personality, tuple(sorted(getattr(ctx, "capabilities", ()))), feature_note(ctx, message),
            plugin.members.is_admin(message.sender_id), sources.route, self.detail, delivery.turn_voice,
            delivery.text_only,
            self.context.knowledge, self.context.speaker_profile, self.context.people,
            (sources.raw_quote.get("svrid"), sources.raw_quote.get("fromusr"), sources.raw_quote.get("chatusr")) if sources.raw_quote else None,
        ) if turn.save_dialogue and not (sources.missing_quote or self.outcome.ask or sources.personal or sources.investigation or sources.cited_local or
                                    sources.self_facts or self.correction_material or self.outcome.used or sources.fresh or delivery.fixed_voice or
                                    turn.game or sources.quoted_image or message.data.get("retry_question") or
                                    (sources.raw_quote and not sources.raw_quote.get("svrid"))) else None
        saved = turn.previous_dialogue() if self.dialogue_scope is not None else None
        reconnect = saved and saved[0] == self.dialogue_scope and turn.previous and not turn.previous.voice_action and (
            turn.plain or same_topic_reference(clean_query, turn.previous.question, turn.previous.text))
        self.write = SegmentWrite(
            (lambda: saved[1] if turn.previous_dialogue() is saved else None) if reconnect else None
        ) if turn.save_dialogue else None
        from wxbot_framework.conversation.reply_dependencies import bind_sources
        bind_sources(budget, plugin.members, turn.snapshot, sources.evidence,
                     (*getattr(sources.investigation, "local", ()), *self.material))

    def generate(self, *, guidance="", revision=None):
        turn = self.turn
        sources = self.sources
        delivery = self.delivery
        plugin, message, ctx = turn.plugin, turn.message, turn.ctx
        budget = turn.budget
        delivery.written_reply = None
        if trace.enabled():
            previous_ref, delivery.draft_ref = delivery.draft_ref, diag.new_ref()
            diag.emit("writer.attempt", subject=delivery.draft_ref, parent=previous_ref,
                      reason="rewrite" if revision else "retry" if previous_ref else "initial")
        plugin._ensure_running()
        if sources.cited_local and not (guidance or revision or self.correction_material or delivery.fixed_voice):
            number = sources.investigation.requested_number(sources.answer_question)
            if number:
                with ctx.response_guard(turn.snapshot, turn.personality):
                    text, self.claims = number
                    if delivery.draft_ref:
                        diag.emit("writer.numeric", parent=delivery.draft_ref, chars=len(text))
                    return text, None
        prompt_options = self.options if not guidance else {
            **self.options, "system": self.options.get("system", SYSTEM) + "\n" + guidance,
        }
        write_until = budget.answer_until if budget else None
        with turn.work("写回复", write_until, research=self.detailed_local), (self.write.capture() if self.write else nullcontext()):
            model = ctx.llm_for(message, personality=turn.personality, for_reply=True, speaker=message.sender_id)
            if delivery.draft_ref:
                inputs = self.context.person_messages or ()
                others = prompt_options.get("person_sources") or ()
                diag.emit("writer.begin", subject=delivery.draft_ref, count=len(inputs), total=len(others),
                          quoted=bool(sources.quote), selected=bool(sources.cited_local), available=bool(sources.fresh),
                          version=turn.snapshot.generation,
                          scene=(("提问", sources.answer_question), ("当前人格", turn.personality.name),
                                 ("音色", turn.personality.voice), ("群人格补充", turn.personality.supplement),
                                 ("详细答复", "开启" if self.detail else "关闭"), ("允许语音", "开启" if self.can_voice else "关闭"),
                                 ("表达习惯", self.context.style)) if diag.capturing() else None)
                trace.sources("writer.message", delivery.draft_ref, inputs)
                trace.sources("writer.source", delivery.draft_ref, others)
            action = trace.ACTION.set(delivery.draft_ref) if delivery.draft_ref else None
            try:
                text = Dialogue(model).reply(
                    turn.snapshot, knowledge=self.context.knowledge, style=self.context.style,
                    speaker_profile=self.context.speaker_profile, people=self.context.people, person_messages=self.context.person_messages,
                    room_game=plugin.game_context(turn.game) if turn.game else None, quote=sources.quote,
                    question=sources.answer_question, revision=revision, self_facts=sources.self_facts,
                    corrections=self.correction_material, **prompt_options)
            except Exception as error:
                if delivery.draft_ref:
                    diag.emit("writer.failed", parent=delivery.draft_ref,
                              reason="timeout" if isinstance(error, (LLMTimeoutError, TimeoutError)) else
                              "connection" if isinstance(error, LLMConnectionError) else
                              "format" if isinstance(error, LLMFormatError) else
                              "blocked" if isinstance(error, LLMContentBlocked) else
                              "deadline" if isinstance(error, ReplyExpired) else "error")
                raise
            finally:
                if action is not None:
                    trace.ACTION.reset(action)
            if sources.cited_local:
                text, self.claims = extract_references(text)
            text = text.strip()
        text, preference = voice_reply_format(text) if self.can_voice else (text, None)
        if not text:
            raise LLMFormatError("大模型对话结果格式不正确")
        delivery.written_reply = text
        if delivery.draft_ref:
            diag.emit("writer.draft", subject=delivery.draft_ref, chars=len(text), scene=(("候选答复", text),),
                      count=len(self.claims) if sources.cited_local and self.claims is not None else None)
        return text, preference

    def _draft(self):
        turn = self.turn
        sources = self.sources
        plugin, ctx, budget = turn.plugin, turn.ctx, turn.budget
        try:
            try:
                reply, voice_preference = self.generate()
            except (LLMConnectionError, LLMFormatError):
                # Frozen evidence / same question; do not redo routing, tool calls, or sends.
                if budget is None:
                    raise
                with budget.lock:
                    if (budget.attempted or budget.closed or not budget.recovery_valid
                            or not budget.authorization_current() or budget.revision != turn.revision
                            or budget.clock() >= budget.answer_until):
                        raise
                budget.recomputed = True
                if turn.before_send is not None:
                    turn.before_send()
                with ctx.response_guard(turn.snapshot, turn.personality):
                    plugin._ensure_running()
                reply, voice_preference = self.generate()
        except LLMContentBlocked:
            raise
        except LLMConnectionError:
            if sources.personal or sources.cited_local:
                turn.no_result(person_status(sources.personal, unverified=True) if sources.personal and not sources.cited_local else {
                    "本群资料核对": "查到了部分群内资料，但生成回复时连接失败，没能给出核实结论"})
                return
            raise
        except (LLMError, ReplyExpired) as error:
            if not (sources.personal or sources.cited_local):
                raise
            if isinstance(error, ReplyCallLimit):
                state = {"本群资料查询": "这次给我的模型调用预算不够用，历史资料还没查完或回复没来得及写完，不是不想查"}
            elif isinstance(error, ReplyExpired):
                state = {"本群资料查询": "这次查历史资料的时间预算到了，还没查完，不是不想查"}
            else:
                state = person_status(sources.personal, unverified=True) if sources.personal and not sources.cited_local else {
                    "本群资料核对": "查到了部分群内资料，但没能完成核实回复"}
            turn.no_result(state)
            return
        return reply, voice_preference

    def _check_evidence(self, reply, review_facts, verified):
        turn, sources, delivery = self.turn, self.sources, self.delivery
        plugin, ctx, clean_query, budget = turn.plugin, turn.ctx, turn.question, turn.budget
        review_until = budget.deadline - ctx.reply_send_seconds(reply, delivery.display) if budget else None
        with turn.work("核对回复", review_until, research=self.detailed_local):
            if sources.fresh:
                public_review = review_current_answer(sources.judge, clean_query, reply, sources.investigation.public_text,
                                                      now=plugin.members.now(),
                                                      **({"local": sources.investigation.local} if sources.investigation.local else {}))
                decision = ReplyReview(public_review)
                accepted = public_review == ACCEPTED
                ctx.logger.info("公开答复核验：消息=%s 判定=%s 公开组=%d 群内组=%d", turn.snapshot.anchor_id,
                                public_review, len(sources.investigation.public), len(sources.investigation.local))
            elif sources.cited_local:
                token = trace.ACTION.set(delivery.draft_ref) if delivery.draft_ref else None
                try:
                    decision, checked_text, batches, checked, cited = review_cited_reply(
                        sources.judge, sources.answer_question, reply, self.claims, sources.investigation)
                finally:
                    if token is not None:
                        trace.ACTION.reset(token)
                if delivery.draft_ref:
                    diag.emit("writer.checked", parent=delivery.draft_ref, batch=batches,
                              count=checked, kept=cited, selected=decision.status == ACCEPTED)
                accepted = decision.status == ACCEPTED
                if accepted:
                    reply = checked_text
                ctx.logger.info("取材答复核对：锚点=%s 状态=%s 复核批次=%d 送核来源=%d 定稿引用=%d 原因=%s",
                                turn.snapshot.anchor_id, decision.status, batches, checked, cited, decision.error)
            else:
                evidence = reply_evidence(turn.snapshot, self.context, quote=sources.quote, quote_is_bot=sources.quote_is_bot,
                    tools=self.outcome.payload(), room_game=plugin.game_context(turn.game) if turn.game else None,
                    turn_context=self.options.get("turn_context", self.outcome.context), self_facts=review_facts,
                    person_sources=self.options.get("person_sources", ()))
                if verified:
                    evidence["已核实纠错"] = list(verified.values())[:9]
                    evidence["本轮日期"] = plugin.members.now().date().isoformat()
                reviewer = sources.judge if review_facts or verified else self.reviewer
                decision = review_reply(reviewer, sources.answer_question, reply, evidence)
                accepted = decision.status == ACCEPTED if sources.personal else decision.status != REJECTED
                if sources.inventory and sources.recall:
                    accepted = accepted and all(
                        name.casefold() in reply.casefold() for name in sources.self_facts["本群可用人物档案照"])
                ctx.logger.info("回复依据核对：status=%s local=%s public=%s own=%s correction=%s ids=%s error=%s",
                                decision.status, decision.local, decision.public, decision.own,
                                decision.correction, list(verified), decision.error)
        return decision, accepted, reply

    def _review_fallback(self, decision):
        turn, sources = self.turn, self.sources
        if sources.inventory:
            return
        if sources.cited_local:
            fact = ("这次给我的模型调用预算不够用，查到的资料还没来得及核实完，不是不想查"
                    if decision.error == "ReplyCallLimit" else
                    "查到了部分群内资料，但没能核实出可以回答当前问题的可靠结论")
            turn.no_result({"本群资料核对": fact})
            return
        elif sources.personal:
            turn.no_result(person_status(sources.personal, unverified=True))
            return
        elif (decision.correction or 0) >= 0.7 and sources.matches.answers:
            reply = "；".join(row.statement.rstrip("。") for row in sources.matches.answers) + "。"
        elif sources.fresh:
            if sources.investigation.local and sources.addressed_for_web:
                reply = turn.status({
                    "公开查询核对": "这次没有核实出可靠公开结论",
                    "本群找到的独立原话": [row["内容"][:180] for row in sources.investigation.local[:3]],
                })
            elif decision.status == REJECTED:
                turn.public_limit()
                return
            elif sources.addressed_for_web:
                turn.no_result({"公开查询核对": "本次找到公开资料，但没能完成核对，不能确认结论"})
                return
            else:
                return
        else:
            return
        return reply

    def _review(self, reply, voice_preference):
        turn = self.turn
        sources = self.sources
        delivery = self.delivery
        plugin, clean_query = turn.plugin, turn.question
        budget = turn.budget
        plugin._ensure_running()
        review_facts = sources.self_facts
        if not review_facts and VOICE_ACTION_WORDS.search(reply):
            review_facts = {"语音能力": sources.voice_capability}
        checked_search = any(item.tool == "search" and item.ok for item in self.outcome.results)
        group_attribution = bool(GROUP_ATTRIBUTION.search(clean_query))
        for attempt in range(2):
            verified = {row["编号"]: row for row in self.correction_material}
            if sources.facts and not sources.quoted_image and not sources.fresh:
                for group in correction_candidates(sources.facts, reply):
                    if group["name"] or group["exact"]:
                        fact = next((row for row in group["records"] if row.status == "active"), None)
                        if fact is not None:
                            verified.setdefault(fact.id, fact.material())
            if not (sources.fresh or review_facts or checked_search or group_attribution or verified):
                break
            decision, accepted, reply = self._check_evidence(reply, review_facts, verified)
            if delivery.draft_ref:
                status = decision.status
                diag.emit("writer.review", parent=delivery.draft_ref, attempt=attempt, selected=accepted,
                          phase="public" if sources.fresh else "cited" if sources.cited_local else "ordinary",
                          state="approved" if status == ACCEPTED else "rejected" if status == REJECTED else "unavailable")
            if accepted:
                break
            can_revise = sources.fresh or decision.status == REJECTED or not (sources.personal or sources.cited_local)
            if attempt == 0 and can_revise and (budget is None or budget.clock() + 8 < budget.answer_until):
                try:
                    reply, voice_preference = self.generate(revision=reply, guidance=(
                        "按逐人覆盖的实际数字交代抽样范围，区分统计和读过的原话。比较不同人的例子，未覆盖的部分不作判断，逐项引用。"
                        if sources.cited_local and decision.error == "逐人取样范围不符" else
                        "重写为完整的人物分析，选择不同场合的具体事例，说明能看出什么、哪些只是可能的心理解释，逐项引用。"
                        if sources.cited_local and decision.error == "人物分析需要展开" else
                        "上稿有段落缺少所引资料支持。去掉无依据的判断，重新组织一篇首尾完整、过渡自然、逐项引用的答复，不要留下残缺开头或断层。"
                        if sources.cited_local and decision.error == "段落缺依据需重写" else
                        "按已有资料答当前问题，删掉没有依据的细节。每个独立判断分别给出实际所需的依据编号和相关反例。"
                        if sources.cited_local else "按已有资料答当前问题，删掉没有依据的细节。纠错时区分群友和机器人各自说过的话，"
                        "公开资料只支持其中一部分时，只写那部分的出处和时间，并具体指出余下哪个说法缺依据。"
                        + ("用已核实纠错对齐同一对象、关系和时间，删改明确冲突的断言。" if verified else "")))
                    continue
                except LLMContentBlocked:
                    raise
                except (LLMError, ReplyExpired):
                    if sources.fresh:
                        raise
            reply = self._review_fallback(decision)
            return (reply, False) if reply else None
        return reply, voice_preference

    def _deliver(self, reply, voice_preference):
        turn = self.turn
        sources = self.sources
        delivery = self.delivery
        message, ctx, clean_query = turn.message, turn.ctx, turn.question
        # 用了工具的回复按问答单条发出；带网址的消息容易触发微信风控，模型照抄了网址也在这里去掉。
        before = reply
        clean_links = self.outcome.used or self.correction_material
        by_question = False
        if clean_links:
            reply = strip_links(reply) or reply
        if self.form == "人物详析":
            tier = DETAIL
        elif sources.self_facts:
            tier = QA
        elif self.outcome.used or self.outcome.ask or self.material or sources.investigation:
            tier = DETAIL if self.detail else QA
        else:
            by_question = True
            tier = classify_tier(clean_query, detail=self.detail)
        if diag.capturing():
            delivery.plan_ref = diag.emit("writer.delivery_plan", parent=delivery.draft_ref,
                      scene=(("清理链接", "开启" if clean_links else "关闭"), ("按提问分档", "开启" if by_question else "关闭"),
                             ("清理前内容", before)))
        yield from delivery.respond(reply, tier, preference=voice_preference if self.can_voice else False)
        if self.dialogue_scope is not None and delivery.text_original and self.write.segment is not None and reply == delivery.written_reply:
            turn.save_dialogue((self.dialogue_scope, self.write.segment))
        if (turn.save_quote and sources.quote and sources.quote.get("text") and sources.raw_quote
                and sources.raw_quote.get("ref_type") in (None, "", "1")
                and turn.result.sent and not (turn.result.failed or turn.result.interrupted or self.outcome.ask)):
            turn.save_quote(sources.quote, turn.snapshot.generation)
        ctx.logger.info("艾特对话完成：room=%s persona=%s context=%d", message.chat_id,
                        turn.personality.name, len(turn.snapshot.messages))
