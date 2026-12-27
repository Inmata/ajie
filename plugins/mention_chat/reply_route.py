"""单条群消息的分流。只在借用图片服务期间判断，等待交付前交还服务。"""
import re
from dataclasses import replace

from wxbot_framework import diagnostics as diag
from wxbot_framework.commands import IMAGE_COMMAND, command_text, is_control
from wxbot_framework.conversation import foreground_trace as trace
from wxbot_framework.conversation.mention_tools import ALL_IMAGES, IMAGE_WINDOW_SECONDS, is_search_retry
from wxbot_framework.conversation.reply_voice import reply_in_voice
from wxbot_framework.conversation.status_replies import STATUS_SECONDS
from wxbot_framework.conversation.turns import exchange_intent, recent_exchange, turn_key
from wxbot_framework.integrations.reply_budget import CURRENT
from wxbot_framework.integrations.reply_measure import emit
from wxbot_framework.messaging.mentions import addressed_elsewhere, strip_at_labels
from wxbot_framework.recent_images import RECENT_IMAGES
from plugins._shared.availability import enabled
from plugins._shared.images import EDIT_HINT, PROGRESS_WORDS, asks_portrait_list

from .brief import cached as decide_frame
from .conversation_frame import Plan, build_scene, has_anchor, native_reply
from .direct_address import asks_for_silence, restricted_answer
from .features import allowed_action
from .reply_turn import _arrival_time, _tool_followup


class ReplyRoute:
    def __init__(self, plugin, message, ctx, turns, address, query, drawing):
        self.plugin, self.members = plugin, plugin.members
        self.message, self.ctx, self.turns = message, ctx, turns
        self.address, self.query = address, query
        self.drawing = drawing
        self.images = drawing is not None
        self.songs = enabled(ctx, message, "media.song")
        self.vision = enabled(ctx, message, "tools.vision")

    def dispatch(self, song_request):
        message, ctx, turns = self.message, self.ctx, self.turns
        address, clean_query, drawing = self.address, self.query, self.drawing
        source = address.source
        images, songs = self.images, self.songs
        active_budget = CURRENT.get()
        if address.direct and not address.shared and is_search_retry(clean_query):
            return self.plugin._resume_chat(message, ctx, turns, clean_query, None, source, 0)
        checked_status = (address.direct and not address.shared and not message.data.get("quote")
                          and self.plugin._wait is not None and (not images or drawing.recent_task(message) is None))
        if checked_status and self.plugin._wait.followup(message, ctx, clean_query, addressed=True):
            if turns is not None:
                turns.claim(message)
            if active_budget is not None:
                active_budget.reply_state.reason = "status"
            return
        previous_song = turns.continuation(message) if songs and turns is not None else None
        song_command = None
        if song_request is not None:
            with ctx.service("media.song", message.chat_id) as player:
                if not player:
                    return
                song_command = player.command_song(song_request)
        elif (previous_song and previous_song.voice_action == "点歌"
                and not previous_song.other_recipient and not message.is_self and not message.data.get("quote")
                and (source or not addressed_elsewhere(message)) and not turns.active(message)):
            with ctx.service("media.song", message.chat_id) as player:
                if player:
                    song_command = player.follow_song(clean_query, previous_song.text)
        if song_command:
            if not songs:
                return
            if turns is not None:
                turns.claim(message)
            snapshot = self.members.conversation_snapshot(message)
            return self.plugin._deliver_song(message, ctx, clean_query, song_command, snapshot, ctx.personality(message), turns, 0)
        self.game = self.plugin.room_game(message.chat_id, ctx, message=message)
        self.reference = native_reply(message)
        if self.game and not self.reference and self.plugin.is_move(clean_query, self.game):
            return
        if self._should_interpret():
            return self._contextual(previous_song, checked_status)
        return self._ordinary(source, previous_song, checked_status)

    def _contextual(self, previous_song, checked_status):
        message, ctx, turns = self.message, self.ctx, self.turns
        source, clean_query = self.address.source, self.query
        snapshot = self.members.conversation_snapshot(message)
        scene, image_input = self._prepare_scene(snapshot)
        if message.data.get("quote") and (scene is None or scene.quote_missing and not self.reference):
            # 没验明引用的来源时，明确点名的消息仍可作答，不能据此执行操作。
            if source not in ("structural", "typed", "nickname"):
                return
            # 未定位的图片或表情仍是指定素材，去掉整个引用会让看图工具回退到本群最近文件。
            kind = message.data["quote"].get("ref_type")
            if kind != "47":  # 表情由看图工具按来源群及编号或指纹定位。
                missing = {"ref_type": kind} if kind == "3" else {}
                message = replace(message, data={**message.data, "quote": missing})
            if not turns.claimed(message):
                turns.claim(message)
            return self.plugin._resume_chat(message, ctx, turns, clean_query, self.game, source, 0)
        if not scene:
            if source:
                return self._ordinary(source, previous_song, checked_status, image_input)
            return
        plan, current_song = self._plan_frame(scene, image_input)
        if not self._adopt_frame(snapshot, scene, plan, image_input):
            return
        if plan.mode == "legacy":
            if self.reference:
                source = source or "quoted_request"
            return self._ordinary(source, previous_song, checked_status, image_input)

        source = source or ("quoted_request" if self.reference else "contextual")
        message = replace(message, data={**message.data, "_contextual_frame": plan})
        if plan.mode == "paused":
            self.plugin._decision_pause(message, ctx, snapshot)
            return
        if plan.mode == "delivery_status":
            from .direct_address import explain_recovery
            parts = self.members.outbound.text_parts(message, snapshot, plan.ref)
            return explain_recovery(self.plugin, message, ctx, snapshot, plan.mode, parts=parts)
        if plan.mode == "image_input":
            return self._answer_image_input(message, snapshot, plan, image_input)
        if plan.mode in ("text_input", "field_input"):
            self.plugin._answer_input(message, ctx, clean_query, plan, snapshot, turns)
            return
        if plan.mode in ("song", "song_any", "song_list"):
            with ctx.service("media.song", message.chat_id) as player:
                if not player:
                    return
                action = player.contextual_song(clean_query, plan, scene, current_song, previous_song)
            return self.plugin._deliver_song(message, ctx, clean_query, action, snapshot, ctx.personality(message), turns, 0)
        if plan.mode in ("edit", "create", "clarify"):
            return self._draw_or_clarify(message, snapshot, plan, scene, image_input, source)
        return self.plugin._resume_chat(message, ctx, turns, clean_query, self.game, source, 0)

    def _ordinary(self, source, previous_song, checked_status, image_input=None):
        message, ctx, turns = self.message, self.ctx, self.turns
        images, songs, vision = self.images, self.songs, self.vision
        drawing, game, clean_query = self.drawing, self.game, self.query
        answer = None if not images or image_input else drawing.format_answer(message, ctx, clean_query, source)
        if answer:
            message, original, mode = answer
            if mode == "create":
                if turns is not None:
                    turns.claim(message)
                drawing.request(message, ctx, original, mode=mode)
                return
            clean_query = original + "\n请写成文字。"
            source = "format"
        directed = source is not None
        eligible = not message.is_self and (directed or not addressed_elsewhere(message))
        if eligible and self.plugin._wait is not None and self.plugin._wait.resend(message, ctx, clean_query):
            if turns is not None:
                turns.claim(message)
            return
        inventory = images and asks_portrait_list(clean_query)
        chat_answer = bool(answer or inventory)
        depth = 0
        if images and not chat_answer and not message.is_self and image_input is None:
            if ((eligible and drawing.archive_followup(message, ctx, clean_query))
                    or drawing.followup(message, ctx, clean_query, addressed=directed)):
                if turns is not None:
                    turns.claim(message)
                return
        if eligible and not chat_answer and not message.data.get("quote"):
            if vision and ALL_IMAGES.fullmatch(clean_query):
                with self.plugin._followup_lock:
                    chat_answer = bool(_tool_followup(self.plugin._image_choices, turn_key(message),
                                                       message.received_at, IMAGE_WINDOW_SECONDS))
                if chat_answer and not source:
                    source = "choices"
            elif directed and 0 < len(clean_query) <= 24 and not EDIT_HINT.search(clean_query):
                snapshot = self.members.conversation_snapshot(message)
                anchor, reference = recent_exchange(snapshot.history, _arrival_time(message.received_at))
                chat_answer = (bool(anchor) and exchange_intent(clean_query, reference) == "clarify"
                               and self.plugin._turn_judge(ctx, "clarify", anchor, previous=reference, new=clean_query))
        recent_job = drawing.recent_task(message) if images and eligible and not chat_answer else None
        if eligible and not source and clean_query:
            previous = turns.continuation(message) if turns is not None and not turns.active(message) else None
            if turns is not None and turns.claimed(message):
                source = "continuation"
            elif previous and self.plugin._turn_judge(ctx, "resume" if previous.other_recipient else "follow", previous.question,
                    previous=previous.other_recipient or "\n".join(filter(None, (previous.text, previous.voice_action))),
                    new=clean_query):
                source, depth = "follow", previous.depth + 1
                if exchange_intent(clean_query, previous.text) == "clarify" and not EDIT_HINT.search(clean_query):
                    chat_answer = self.plugin._turn_judge(ctx, "clarify", previous.question, previous=previous.text,
                                                   new=clean_query)
            elif recent_job and (clean_query.strip(" ？?！!。") in PROGRESS_WORDS or
                    (recent_job.stage == "complete" and EDIT_HINT.search(clean_query)) or
                    (recent_job.stage not in ("failed", "expired", "cancelled", "delivery_unknown") and
                     self.plugin._turn_judge(ctx, "follow", recent_job.prompt,
                                      previous="刚已发图" if recent_job.stage == "complete" else "本人最近的绘图任务",
                                      new=clean_query))):
                source = "image_follow"
        if source and turns is not None and not turns.claimed(message):
            turns.claim(message)
        if previous_song and previous_song.voice_action == "点歌" and not inventory and not answer:
            chat_answer = False
        if source and eligible and not chat_answer:
            snapshot = self.members.conversation_snapshot(message) if self.plugin.actions is not None else None
            personality = ctx.personality(message) if snapshot else None
            action = (self.plugin.actions.intent(message, ctx, clean_query, snapshot=snapshot)
                      if self.plugin.actions is not None else None)
            if action and not allowed_action(action.mode, images=images, songs=songs):
                action = None
            if action and action.mode in ("song", "song_any", "song_list"):
                return self.plugin._deliver_song(message, ctx, clean_query, action, snapshot, personality, turns, depth)
            if action is None:
                retry = clean_query.strip(" ？?！!。") in ("重试", "再试一次")
                with self.plugin._followup_lock:
                    last_chat = _tool_followup(self.plugin._retry, turn_key(message), message.received_at, 300) if retry else None
                if ((not last_chat or (recent_job and recent_job.message.received_at >= last_chat.received_at))
                        and images and drawing.status(message, ctx, clean_query)):
                    return
            else:
                if (action.mode in ("create", "edit") and recent_job and
                        image_input is None and drawing.followup(message, ctx, clean_query, addressed=True, can_revise=True)):
                    return
                edit_job = (recent_job if action.mode == "edit" and recent_job and
                            (action.previous_prompt or source == "image_follow" or EDIT_HINT.search(clean_query)) and
                            not message.data.get("quote") else None)
                drawing.request(message, ctx, clean_query, mode=action.mode,
                                         previous_prompt=action.previous_prompt, edit_job=edit_job)
                return
        if (not checked_status and eligible and not chat_answer and self.plugin._wait is not None and
                self.plugin._wait.followup(message, ctx, clean_query, addressed=directed)):
            if turns is not None:
                turns.claim(message)
            return
        return self.plugin._resume_chat(message, ctx, turns, clean_query, game, source, depth)

    def _should_interpret(self):
        message, turns, source = self.message, self.turns, self.address.source
        drawing, query, reference = self.drawing, self.query, self.reference
        if not self.plugin.contextual_routing or self.plugin.actions is None or turns is None or message.is_self:
            return False
        if self.plugin.contextual_rooms is not None and message.chat_id not in self.plugin.contextual_rooms:
            return False
        if is_control(message.text) and not self.plugin._quoted_image_command(message):
            return False
        if turns.claimed(message):
            return False
        if reference:
            return True
        mentions = message.data.get("at_members")
        if not query or len(query) > 2000 or (mentions and self.members.account not in mentions):
            return False
        if turns.active(message) or (not source and addressed_elsewhere(message)):
            return False
        short = len(query) <= 190
        if drawing is not None and drawing.has_waiting_choice(message, allow_plain=short):
            return True
        return short and has_anchor(self.members, message, source, self.plugin.aliases)

    def _prepare_scene(self, snapshot):
        message, ctx, address = self.message, self.ctx, self.address
        drawing, clean_query = self.drawing, self.query
        reference, vision = self.reference, self.vision
        source = address.source
        image_input = None
        quote = message.data.get("quote") or {}
        image_quote = None
        direct = source == "nickname" or address.direct
        if (drawing is not None or vision) and (reference or direct) and str(quote.get("ref_type")) == "3":
            image_quote = RECENT_IMAGES.resolve_quote(self.members, message.chat_id, quote, snapshot.anchor_time, message.received_at)
            ctx.logger.info("生图引用核验：消息=%s 结果=%s", snapshot.anchor_id, image_quote.status)
        # 原生引用也能回答上一次追问，只有已核实的绑定可以授权继续。
        if drawing is not None:
            image_input = drawing.waiting_input(message, ctx, directed=bool(source) or reference,
                                                image_quote=image_quote)
        if image_input:
            binding = ("number_mismatch" if image_input.question.native_number else "number_unconfirmed") if (
                image_input.relation == "unbound") else image_input.relation
            ctx.logger.info("生图追问核验：消息=%s 任务=%s 结果=%s", snapshot.anchor_id,
                            image_input.job.filename if image_input.job else "format", binding)
        bound_choice = bool(image_input and image_input.relation != "unbound" and (
            image_input.question.choice or image_input.kind in ("等创作要求", "等选画面主体")))
        scene = build_scene(self.members, message, snapshot, clean_query, source, self.plugin.aliases,
                            quoted_image=image_quote, pending_image_choice=bound_choice, address=address)
        if not reference and len(clean_query) > 190 and not (image_input and image_input.question.choice
                                         and image_input.relation in ("unquoted", "quoted")):
            scene = None
        tied = image_input is not None and image_input.relation == "quoted"
        if scene and image_quote is not None and self.plugin._quoted_image_command(message):
            scene.state["本轮引用生图命令"] = "本人正文以 /生图 开头；判断是否委托，别把示例当授权"
        if scene and image_input and image_input.relation != "unbound":
            image_input = drawing.with_tentative(image_input, message, ctx, scene)
            scene.state["当前等待用户回答的生图任务"] = image_input.facts()
            if image_input.question.choice and len(clean_query) > 190:
                scene.state["画图追问的完整本轮原话"] = re.sub(r"wxid_[A-Za-z0-9_-]+", "[成员]", clean_query)
            if tied:
                # 绑定的是原追问的服务器编号，聊天文字本身不足以授权操作。
                scene = replace(scene, explicit=True, quote_missing=False)
        return scene, image_input

    def _plan_frame(self, scene, image_input):
        message, ctx, clean_query = self.message, self.ctx, self.query
        images, songs, vision = self.images, self.songs, self.vision
        source, reference, image_quote = scene.address.source, scene.native_reply, scene.quoted_image
        current_song = None
        if songs and len(clean_query) <= 85:
            with ctx.service("media.song", message.chat_id) as player:
                if player:
                    current_song, complete = player.identify(clean_query)
                    if current_song:
                        scene.state["可核实的实体"] = {
                            "本句与正式歌名/别名匹配": current_song.title,
                            "完整播放请求": complete,
                            "注意": "同名日常用语不是点歌授权，要结合正在回复谁。",
                        }

        frame_plan = decide_frame(scene, self.plugin._context_judge(ctx), cache=self.plugin.frame_cache,
                                  speaker=turn_key(message), images=images, songs=songs, vision=vision)
        if not allowed_action(frame_plan.mode, images=images, songs=songs):
            frame_plan = Plan("safe_text" if source else "silent", reason="disabled", generation=scene.generation)
        if trace.enabled():
            diag.emit("front.plan", action=trace.choice(frame_plan.mode), quoted=bool(reference),
                      selected=bool(scene.scoped_quote), target_ref=trace.row_ref(frame_plan.ref),
                      version=scene.generation, available=not scene.quote_missing)
        if reference and scene.quote_missing and frame_plan.mode not in ("silent", "paused", "clarify"):
            # 只有引用文字、没有本群原消息时，需要重新确认。
            frame_plan = Plan("clarify", reason="unverified quote", generation=scene.generation,
                              question="无法核实引用的原消息，请对方重新发一下原话或原图")
        if image_quote is not None and frame_plan.mode == "legacy":
            # 已判断过图片引用，不能再次分流成创作任务。
            frame_plan = replace(frame_plan, mode="safe_text", reason="image quote is not a legacy action")
        if image_quote is not None and frame_plan.mode == "safe_text":
            # 引用失效时也不能用群内其他图片顶替。
            frame_plan = replace(frame_plan, quoted_image=image_quote)
        if reference or image_quote is not None:
            ctx.logger.info("引用意图判断：消息=%s 动作=%s 原因=%s",
                            scene.anchor, frame_plan.mode, frame_plan.reason)
        if (image_input and image_input.relation == "unbound" and message.data.get("quote")
                and frame_plan.mode in ("create", "edit")):
            # 旧追问或未确认的追问不能新建任务。
            frame_plan = replace(frame_plan, mode="clarify", reason="unbound image quote",
                                 question="没有证据表明引用的是当前生图追问；确认要继续原任务还是单独发起")
        if image_input and frame_plan.mode != "image_input":
            ctx.logger.info("生图追问未续接：消息=%s 分流=%s 原因=%s",
                            scene.anchor, frame_plan.mode, frame_plan.reason)
        if frame_plan.image_choice_audit:
            answer, probability, margin = frame_plan.image_choice_audit
            ctx.logger.info("生图追问判断：消息=%s 选项=%s 分数=%.3f 差值=%.3f",
                            scene.anchor, answer, probability, margin)
        return frame_plan, current_song

    def _adopt_frame(self, snapshot, scene, frame_plan, image_input):
        message, ctx, turns = self.message, self.ctx, self.turns
        drawing, clean_query = self.drawing, self.query
        reference, address = scene.native_reply, scene.address
        if not self.members.snapshot_is_current(snapshot):
            if trace.enabled():
                diag.emit("front.stop", reason="snapshot")
            emit("frame_exit", source_id=snapshot.anchor_id, result="snapshot_expired")
            return False
        if trace.enabled():
            diag.emit("front.adopt", action=trace.choice(frame_plan.mode), edge="consumes",
                      target_ref=trace.row_ref(frame_plan.ref),
                      from_quote=bool(scene.scoped_quote and scene.scoped_quote == frame_plan.ref))
        must_reply = address.direct
        if frame_plan.mode in ("silent", "paused", "safe_text", "delivery_status") and must_reply and asks_for_silence(
                strip_at_labels(self.plugin._submitted_words(message))):
            # 要求静默不撤销已授权的媒体任务。
            if trace.enabled():
                diag.emit("front.stop", reason="requested_silence")
            emit("direct_reply", source_id=snapshot.anchor_id, result="requested_silence")
            return False
        # 用文字答复进度时仍要核对本人的绘图任务。
        if (drawing is not None and frame_plan.mode == "safe_text" and must_reply and not reference and not address.shared
                and image_input is None and drawing.recent_task(message) is not None
                and drawing.status(message, ctx, clean_query, read_only=True)):
            turns.claim(message)
            return False
        if frame_plan.mode in ("silent", "paused") and must_reply:
            if trace.enabled():
                diag.emit("front.override", reason="direct", action="restricted")
            restricted_answer(self.plugin, message, ctx, clean_query, snapshot, turns, frame_plan.reason or frame_plan.mode)
            return False
        if frame_plan.mode == "silent":
            if trace.enabled():
                diag.emit("front.stop", reason="silent")
            emit("frame_exit", source_id=snapshot.anchor_id, result="silent", reason=frame_plan.reason)
            return False
        if frame_plan.mode == "legacy":
            return True
        if not self.plugin.frame_cache.claim((turn_key(message), message.dispatch_epoch, message.dispatch_sequence)):
            emit("frame_exit", source_id=snapshot.anchor_id, result="duplicate")
            return False
        turns.claim(message)
        return True

    def _answer_image_input(self, message, snapshot, frame_plan, image_input):
        ctx, turns, game, drawing = self.ctx, self.turns, self.game, self.drawing
        action = frame_plan.reason
        result, selected = drawing.use_waiting_input(
            image_input, message, ctx, frame_plan.image_text, action)
        ctx.logger.info("生图追问处理：消息=%s 建议=%s 判定=%s", snapshot.anchor_id, action, result)
        if selected:
            message, original, mode = selected
            if mode == "create":
                drawing.request(message, ctx, original, mode=mode,
                                         recovery_epoch=image_input.question.epoch,
                                         recovery_refs=(image_input.question.native_number,))
                return
            return self.plugin._reply_turn(message, ctx, original + "\n请写成文字。", game, turns=turns, source="format")
        if result in ("queued", "cancel", "status", "waiting"):
            return
        facts = {"未处理原因": {"missing_required_input": "必要的参考图或主体尚未提供，需要本人确认",
                               "no_longer_waiting": "原先等待补充的生图任务已经变化或取消",
                               "not_queued": "这次没有成功加入绘图队列",
                               "cancel_format": "原先等待选择图片或文字的任务已经取消",
                               "replace_blocked": "原任务已取消；新图的具体要求或素材还没确认，尚未开始",
                               "incompatible": "没有收到这个任务需要的内容"}.get(result, "无法确认原生图任务")}
        reply_in_voice(ctx, message, intent="说明没有开始画图的原因，并在需要时问一句最必要的问题",
                       facts=facts, timeout=STATUS_SECONDS, delivery_guard=lambda: self.plugin._delivery_guard(
                           message, ctx.response_guard, snapshot, ctx.personality(message)))

    def _draw_or_clarify(self, message, snapshot, frame_plan, scene, image_input, source):
        ctx, drawing, clean_query = self.ctx, self.drawing, self.query
        def reply_question(needed):
            reply_in_voice(ctx, message, intent="只问一个澄清问题，不执行或许诺操作",
                           facts={"需要澄清": needed},
                           timeout=None if scene.quoted_image is not None else STATUS_SECONDS,
                           required=tuple(re.findall(r"《[^《》]{1,40}》", needed)),
                           delivery_guard=lambda: self.plugin._delivery_guard(
                               message, ctx.response_guard, snapshot, ctx.personality(message)))
        if frame_plan.mode in ("edit", "create"):
            if self.plugin._quoted_image_command(message):
                clean_query = command_text(message.text)[len(IMAGE_COMMAND):].strip()
            needed = drawing.request_from_scene(message, ctx, clean_query, frame_plan, scene, source)
            if needed:
                reply_question(needed)
            return
        if frame_plan.image_text and image_input:
            drawing.remember_tentative(image_input, message, ctx, frame_plan.image_text)
        reply_question(frame_plan.question or "对方指的是刚才哪一项")
