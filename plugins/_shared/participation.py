"""没人艾特时的事件驱动主动发言：群里一停顿，先过代码闸门，再让 Jev 判断要不要插一句。

流程：on_message 记下待判断的群 → 计时线程在群里停顿 ``quiet_seconds``（或首条起满 ``max_wait_seconds``）
后取出 → ``SpeakBudget.check``（10 分钟配额、间隔、连续次数）→ ``JevSpeakPlanner.decide`` 返回
reply / wait / skip → 只有 reply 才用本群人格生成一句，经 ``utterance.speak`` 以闲聊档发出；
wait 则在 ``wait_recheck_seconds`` 后、群里仍然安静时复判一次（复判再得 wait 按 skip）。
艾特机器人的消息交给 mention_chat，不在这里回复，也不占配额。
"""
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

from . import idiom_state
from .stickers import sticker_catalog

from wxbot_framework import diagnostics as diag
from wxbot_framework.commands import is_control
from wxbot_framework.conversation.members import BEIJING, SnapshotExpired
from wxbot_framework.conversation.planner import (PARTICIPATION, REPLY, WAIT, JevSpeakPlanner, build_speak_context,
                                                  generate_proactive)
from wxbot_framework.conversation.turns import judge_turn
from wxbot_framework.conversation.utterance import CHAT, QA, InterjectionGate, SpeakResult, interjection_probe, speak
from wxbot_framework.integrations.llm import LLMError
from wxbot_framework.integrations.reply_measure import DELIVERY_PURPOSE
from wxbot_framework.messaging.mentions import addressed_elsewhere, at_source
from wxbot_framework.timeutil import describe_local, parse_utc

GAME_FEATURE = "idiom_chain"
CALLBACK_SECONDS = 30 * 60
# (配置键, 默认值, 下限, 上限)；数值都是整数，阈值按百分比填写。
OPTIONS = (
    ("quiet_seconds", 3, 1, 60),
    ("max_wait_seconds", 8, 1, 120),
    ("wait_recheck_seconds", 20, 5, 120),
    ("threshold_percent", 25, 1, 100),
    ("streak_step_percent", 10, 0, 50),
    ("limit", 5, 1, 30),
    ("window_seconds", 600, 60, 86400),
    ("gap_seconds", 60, 0, 3600),
    ("max_streak", 2, 1, 10),
    ("streak_reset_messages", 3, 1, 50),
    ("context_limit", 15, 3, 50),
    ("start_hour", 0, 0, 23),
    ("end_hour", 24, 1, 24),
)


def read_options(config):
    values = {}
    for key, default, lower, upper in OPTIONS:
        value = config.get(key, default)
        if type(value) is not int or not lower <= value <= upper:
            raise ValueError(f"proactive_chat.{key} 应为 {lower}–{upper} 的整数")
        values[key] = value
    if values["start_hour"] >= values["end_hour"]:
        raise ValueError("proactive_chat.start_hour 应早于 end_hour")
    if values["max_wait_seconds"] < values["quiet_seconds"]:
        raise ValueError("proactive_chat.max_wait_seconds 不应小于 quiet_seconds")
    aliases = config.get("mention_aliases", [])
    if not isinstance(aliases, list) or not all(isinstance(name, str) and 0 < len(name) <= 24 for name in aliases):
        raise ValueError("proactive_chat.mention_aliases 应为 1–24 字的字符串列表")
    values["mention_aliases"] = tuple(aliases)
    return values


class _ExpiredRemark(Exception):
    """排到发送时已经错过插话时间。"""


class Participation:
    repeat_only = False

    def __init__(self):
        # 热重载或测试可以直接构造插件；on_load 再补齐线程、预算与配置。
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._pending = {}
        self._waiting = {}
        self._versions = {}
        self._last_sticker = {}
        self._callbacks = {}
        self._repeated = {}
        self._room_options = {}
        self._room_planners = {}

    def on_load(self, ctx):
        self._thread = None
        self._stop = threading.Event()
        self.active = ctx.config.get("enabled") is True
        if not self.active:
            # 主动发言会在群里说话：只有在配置里显式写 "enabled": true 才启动，缺省保持静默。
            ctx.logger.info("主动发言未显式启用，保持静默")
            return
        self.members = ctx.members
        if not self.members.history_enabled:
            raise ValueError("主动发言需要 history_enabled: true")
        self.options = read_options(ctx.config)
        self._room_options = {room: read_options(ctx.config_for(room))
                              for room in ctx.config.get("room_overrides", {}) if ctx.allows_room(room)}
        self.room_state = getattr(ctx, "room_state", None)
        self.budget = self.members.speak_budget
        if not self.repeat_only:
            ctx.llm  # 启动时核对配置，不请求接口。

            def planner(options):
                return JevSpeakPlanner(ctx.jev, threshold=options["threshold_percent"] / 100,
                                       streak_step=options["streak_step_percent"] / 100)

            self.planner = planner(self.options)
            self._room_planners = {room: planner(options) for room, options in self._room_options.items()}
            # 与定时发言、自动加一共用计数。排除的群继续用预算本身的默认值。
            limits = {room: self._options_for(room) for room in self.members.groups if ctx.allows_room(room)}
            ctx.on_cleanup(self.budget.bind_rooms(limits))
        self.clock = time.monotonic
        self._pending = {}  # room -> [首条到达, 最后一条到达, 最后一条消息]
        self._waiting = {}  # room -> (复判到期时刻, 版本, 触发这一轮的消息)：WAIT 后过一会儿再判断一次
        self._versions = {}  # room -> 群友消息版本：判断、生成与发送守卫据此作废旧一轮
        self._lock = threading.Lock()
        self.feature = "chat.repeat" if self.repeat_only else "chat.proactive"
        ctx.provide(self.feature, self)
        self._thread = threading.Thread(target=self._run, args=(ctx,), name="Repeat.timer" if self.repeat_only else "ProactiveChat.timer", daemon=True)
        self._thread.start()

    def on_unload(self, ctx):
        self._stop.set()
        if self.active:
            # 发送守卫在聊天记录锁内检查停止标志：拿一次这把锁，已越过检查的那一条发完后，之后的段都会被拒。
            with self.members.lock:
                pass
        if self._thread is not None:
            # 阻塞中的 Jev/模型请求可能超过等待时间；发送守卫会检查停止标志，卸载后不再发出。
            self._thread.join(timeout=65)

    def _enabled_room(self, room):
        return room in self.members.groups

    def _options_for(self, room):
        return self._room_options.get(room, self.options)

    def on_message(self, message, ctx):
        if (not self.active or message.type != 1 or not message.is_group or not self._enabled_room(message.chat_id) or
                message.data.get("bot_generated") or message.data.get("profile_confirmation") or
                message.is_self or is_control(message.text)):
            return
        room = message.chat_id
        # 艾特、手打 @ 机器人或引用机器人的消息都算叫它，交给艾特回复，这一轮不插话。
        mentioned = bool(message.data.get("is_at_self")) or at_source(
            message, self.members, self.options.get("mention_aliases", ())) is not None
        # 群友消息计入预算由 MemberStore.record 统一完成（定时主动发言共用），这里不重复计。
        with self._lock:
            if self._repeated.get(room) != message.text.strip():
                self._repeated.pop(room, None)
            # 任何群友新消息（含艾特）都让正在判断、生成或发送的一轮作废，挂着的复判也一并作废。
            self._versions[room] = self._versions.get(room, 0) + 1
            self._waiting.pop(room, None)
            if mentioned or addressed_elsewhere(message):
                # 已有明确的对话对象时，这一轮不主动插话。
                self._pending.pop(room, None)
                return
            now = self.clock()
            entry = self._pending.get(room)
            if entry is None:
                self._pending[room] = [now, now, message]
            else:
                entry[1], entry[2] = now, message

    def _due(self):
        """取出已停顿的群：返回 [(room, 最后一条消息, 版本, 是否复判)]。"""
        now = self.clock()
        due = []
        with self._lock:
            for room, (first, last, message) in list(self._pending.items()):
                options = self._options_for(room)
                if now - last >= options["quiet_seconds"] or now - first >= options["max_wait_seconds"]:
                    del self._pending[room]
                    due.append((room, message, self._versions.get(room, 0), False))
            for room, (deadline, version, message) in list(self._waiting.items()):
                if now < deadline:
                    continue
                del self._waiting[room]
                # 复判前群里又有新消息：这一轮已经过时，交给新一轮判断。
                if self._versions.get(room, 0) == version:
                    due.append((room, message, version, True))
        return due

    def _run(self, ctx):
        while not self._stop.wait(0.5):
            for room, message, version, recheck in self._due():
                if self._stop.is_set():
                    return
                try:
                    with ctx.service(self.feature, room) as active:
                        if active is self:
                            self.consider(room, message, ctx, version=version, recheck=recheck)
                except SnapshotExpired:
                    ctx.logger.info("主动发言已取消：记录或人格状态已变更 room=%s", room)
                except LLMError as error:
                    ctx.logger.warning("主动发言生成失败：%s", error)
                except Exception as error:
                    ctx.logger.warning("主动发言暂缓：room=%s error=%s", room, type(error).__name__)

    def _schedule_recheck(self, room, message, version, ctx):
        """WAIT 不立刻放弃：安静一会儿再判断一次，等“有人问了没人回”的时长变长。

        期间群友说话、被艾特或插件卸载时，`on_message` 会清掉这条复判；
        同一轮只复判一次，复判再得 WAIT 按 skip 处理。
        """
        with self._lock:
            if self._versions.get(room, 0) != version:
                return
            seconds = self._options_for(room)["wait_recheck_seconds"]
            self._waiting[room] = (self.clock() + seconds, version, message)
        ctx.logger.info("主动发言复判：room=%s 秒=%s", room, seconds)

    def _game_active(self, room):
        if self.room_state is None:
            return False
        try:
            state = self.room_state.get(room, GAME_FEATURE)
        except Exception:
            return False
        if idiom_state.current_and_used(state) is None:
            return False
        age = idiom_state.updated_age(state)
        idle = state.get("idle_seconds", 1800)
        return age is not None and type(idle) is int and 0 <= age <= idle

    def _bot_names(self, room):
        """机器人会被叫到的名字：判断输入里都匿名成“机器人”，手打 @ 也能被识别。"""
        account = self.members.account
        names = [self.members.wechat_name(account), self.members.display_name(account, room)]
        names.extend(self.options.get("mention_aliases", ()))
        return tuple(name for name in names if isinstance(name, str) and name)

    def _recent_bot_texts(self, room):
        """本群机器人最近几条发言，供生成后的重复检测使用；读不到就当没有。"""
        try:
            rows = self.members.recent_rows(room, limit=5, include_bot=True,
                                            sender_id=self.members.account)
        except Exception:
            return ()
        if not isinstance(rows, (list, tuple)):
            return ()
        return tuple(row.get("text") or "" for row in rows
                     if isinstance(row, dict) and (row.get("bot_generated") or row.get("is_self")))

    def _superseded(self, room, version):
        """判断、生成或发送期间群里又有群友新消息，或插件正在卸载：这一轮作废。"""
        if self._stop.is_set():
            return True
        with self._lock:
            return self._versions.get(room, 0) != version

    def _fresh_guard(self, room, version, newer, guard, *, deadline, repeat_text=""):
        """发送守卫：在原守卫内、原生发送前再核对一次，使判定贴近真实发送时刻。

        原守卫持有聊天记录锁，群消息落库也要拿这把锁：守卫内读到的记录水位之后的消息，
        必然在这次原生发送完成之后才落库，因而 ``newer()`` 能可靠地排除检查与发送之间的空档。
        """
        @contextmanager
        def guarded():
            with guard():
                if datetime.now(BEIJING) >= deadline:
                    raise _ExpiredRemark
                if self._superseded(room, version) or newer():
                    raise SnapshotExpired("主动发言期间群里有新消息或插件已卸载")
                yield
                # 原生发送正常返回后仍在聊天记录锁内记账（数据库锁 → 预算锁）：此后到达的群友消息才计入新一轮；
                # 原生调用返回假值也记，是偏保守的一侧。
                self.budget.mark_sent(room)
                if repeat_text:
                    with self._lock:
                        self._repeated[room] = repeat_text
        return guarded

    def _callback_hint(self, room, message, context, action, ctx, *, recheck):
        """保留一个正在成形的梗；只有新的同话题消息可以把它带回来。"""
        if recheck or action.args.get("intent") != "reply_banter":
            return False, ""
        recent = "\n".join(f"{who}：{text}" for _, who, text in context.lines[-6:])
        current = context.lines[-1][2]
        held = self._callbacks.get(room)
        if held is not None:
            session, sequence, expires, previous = held
            if session == message.session_id and self.clock() < expires:
                if (sequence != message.dispatch_sequence and action.type in (REPLY, WAIT)
                        and judge_turn(ctx.jev, "hook", previous, previous=recent, new=current)):
                    return False, previous
                return False, ""
            self._callbacks.pop(room)
        for age, who, text in reversed(context.lines[:-1]):
            if who == "机器人" or age > CALLBACK_SECONDS:
                continue
            overlap = SequenceMatcher(None, text[:100], current[:100], autojunk=False).find_longest_match()
            if (overlap.size >= 3 and any(ch.isalnum() for ch in text[overlap.a:overlap.a + overlap.size])
                    and judge_turn(ctx.jev, "hook", text, previous=recent, new=current)):
                self._callbacks[room] = (message.session_id, message.dispatch_sequence,
                                         self.clock() + CALLBACK_SECONDS, text)
                ctx.logger.info("群聊接话：暂留一个梗 目标=%s", message.dispatch_sequence)
                return True, ""
        return False, ""

    def consider(self, room, message, ctx, *, version=None, recheck=False):
        scope = getattr(message, "trace_scope", None) if diag.active() else None
        if not scope:
            return self._consider(room, message, ctx, version=version, recheck=recheck)
        trace = diag.new_ref()
        with diag.bound(trace, scope=scope):
            diag.emit("background.proactive", root=trace, parent=getattr(message, "trace_ref", None),
                      stage="consider", status="started", attempt_no=2 if recheck else 1, version=version)
            try:
                result = self._consider(room, message, ctx, version=version, recheck=recheck)
            except BaseException:
                diag.emit("background.proactive", stage="consider", status="failed")
                raise
            diag.emit("background.proactive", stage="consider", status="returned", submitted=bool(result))
            return result

    def _consider(self, room, message, ctx, *, version=None, recheck=False):
        traced = diag.active() and diag.current_scope() is not None
        def stage(name, status, **fields):
            if traced:
                diag.emit("background.proactive", stage=name, status=status, **fields)
        if version is None:
            with self._lock:
                version = self._versions.get(room, 0)
        local = datetime.now(BEIJING)
        options = self._options_for(room)
        if not options["start_hour"] <= local.hour < options["end_hour"]:
            return False
        deadline = local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(hours=options["end_hour"])
        refused = self.budget.check(room)
        if refused:
            ctx.logger.info("主动发言跳过：room=%s reason=%s", room, refused)
            return False
        check = getattr(ctx, "feature_enabled", None)
        if (check is None or check("chat.idiom", room=room)) and self._game_active(room):
            ctx.logger.info("主动发言跳过：room=%s reason=idiom-game", room)
            return False
        turns = getattr(self.members, "turns", None)

        def direct():
            return turns is not None and (turns.claimed(message) or turns.active(message) is not None)

        if direct():
            return False
        # 水位绑定触发这一轮的消息自己的序号：它之后落库的消息（含已落库但尚未分发给插件的）都算新消息。
        # 消息还没落库（None）时无从界定“之后”，这一轮放弃。
        baseline = self.members.message_id(message)
        if type(baseline) is not int:
            return False
        # 先取快照再读记录：判断和生成期间 /清空、跨天或有新消息落库时，发送守卫会拒发。
        snapshot = self.members.recent_snapshot(room, limit=1, context=True)
        newer = interjection_probe(self.members, room, baseline=baseline)
        rows = self.members.recent_rows(room, limit=options["context_limit"], include_bot=True, context=True)
        if not rows or rows[-1].get("bot_generated") or rows[-1].get("is_self"):
            return False
        persona = self.members.personality(room)
        if newer():
            # 判断前就已有更新的消息：不浪费 Jev 调用，交给下一轮。
            ctx.logger.info("主动发言跳过：room=%s reason=newer-message", room)
            return False
        repeat_text = ""
        if (len(rows) >= 2 and not rows[-2].get("bot_generated") and not rows[-2].get("is_self")
                and rows[-2]["sender_id"] != rows[-1]["sender_id"]
                and rows[-2]["text"].strip() == rows[-1]["text"].strip()):
            repeat_text = rows[-1]["text"].strip()
        if bool(repeat_text) != self.repeat_only:
            return False
        if repeat_text:
            with self._lock:
                if self._repeated.get(room) == repeat_text:
                    return False
            text, callback, sticker = repeat_text, "", None
            ctx.logger.info("群聊接话：来源=加一 room=%s 目标=%s", room, rows[-1]["id"])
        else:
            for row in rows:
                row["received_at"] = parse_utc(row["received_at"])
            context = build_speak_context(rows, now=datetime.now(timezone.utc), bot_names=self._bot_names(room),
                                          persona="\n".join(filter(None, (f"你自称{persona.spoken_name}。",
                                                                        persona.prompt or PARTICIPATION,
                                                                        persona.supplement))),
                                          streak=self.budget.streak(room), local_time=describe_local(local))
            action = self._room_planners.get(room, self.planner).decide(context)
            args = action.args
            ctx.logger.info("主动发言判断：room=%s action=%s p=%s threshold=%s top=%s seconds=%s reason=%s",
                            room, action.type, args.get("probability"), args.get("threshold"), args.get("top"),
                            args.get("seconds"), args.get("reason", ""))
            if self._superseded(room, version) or direct():
                return False
            holding, callback = self._callback_hint(room, message, context, action, ctx, recheck=recheck)
            if holding:
                return False
            if action.type == WAIT and not recheck and not callback:
                self._schedule_recheck(room, message, version, ctx)
                stage("recheck", "scheduled", version=version)
                return False
            if (action.type != REPLY and not callback) or self._superseded(room, version):
                return False
            target = args.get("target")
            target_row = rows[-len(context.lines) + target] if target is not None else None
            if traced:
                scope = diag.current_scope()
                stage("material_target", "consumed", index=target, count=len(rows),
                      target_ref=diag.ref(f"row:{scope}:{target_row['id']}") if target_row is not None else None)
            speaker = target_row["sender_id"] if target_row is not None else None
            model = ctx.llm_for(message, personality=persona, for_reply=True, speaker=speaker)
            stickers = sticker_catalog() if "group.image.send" in ctx.capabilities else {}
            stickers.pop(self._last_sticker.get(room), None)
            intent = args.get("intent", "")
            ctx.logger.info("群聊接话：来源=主动 意图=%s 目标=%s", intent,
                            target_row["id"] if target_row is not None else "全群")
            from wxbot_framework.conversation.person_context import person_context
            with ctx.service("memory.recall", room) as recall:
                material = person_context(self.members, recall.knowledge, ctx.jev, room,
                                          (target_row if target_row is not None else rows[-1])["text"], history=rows,
                                          before_id=rows[-1]["id"] + 1) if recall else ()
            line = generate_proactive(model, context.lines, local_time=context.local_time,
                                      recent_bot=self._recent_bot_texts(room), stickers=stickers,
                                      intent=intent, target=target, callback=callback, person_messages=material)
            text = line.text
            if line.until is not None:
                deadline = min(deadline, datetime.combine(local.date(), line.until, BEIJING))
            sticker_name = text.removeprefix("表情:") if text.startswith("表情:") else ""
            sticker = stickers.get(sticker_name)
            if text.startswith("表情:") and sticker is None:
                return False
        if not text:
            ctx.logger.info("主动发言跳过：room=%s reason=nothing-to-say", room)
            return False
        if self._superseded(room, version):
            ctx.logger.info("主动发言跳过：room=%s reason=superseded", room)
            return False
        # 检查与占位一步完成：与定时主动发言共用预算，同群同时只有一个主动发言在发。
        refused = self.budget.reserve(room)
        if refused:
            ctx.logger.info("主动发言跳过：room=%s reason=%s", room, refused)
            return False
        result = SpeakResult()

        def send(part):
            # 首条记账在发送守卫内完成（见 _fresh_guard），这里不再记。
            if not repeat_text:
                return ctx.reply(message, part, delivery_guard=guard)
            purpose = DELIVERY_PURPOSE.set("repeat")
            try:
                return ctx.reply(message, part, delivery_guard=guard)
            finally:
                DELIVERY_PURPOSE.reset(purpose)
        try:
            gate = InterjectionGate(interjection_probe(self.members, room))
            if datetime.now(BEIJING) >= deadline:
                raise _ExpiredRemark
            guard = gate.wrap(self._fresh_guard(room, version, lambda: newer() or direct(),
                                                lambda: ctx.response_guard(snapshot, persona),
                                                deadline=deadline, repeat_text=repeat_text))
            if sticker is not None:
                if ctx.reply_image(message, sticker, delivery_guard=guard):
                    self._last_sticker[room] = sticker_name
                    result.sent.append(text)
                else:
                    result.failed = True
            else:
                speak(text, tier=QA if repeat_text else CHAT, byte_budget=1023, interjected=gate,
                      result=result, send_at=send)
        except _ExpiredRemark:
            stage("delivery", "expired", count=len(result.sent))
            ctx.logger.info("主动发言已过时：room=%s reason=expired", room)
            return bool(result.sent)
        finally:
            # 拆分发送中途抛异常时，已发出的部分照样计入配额。
            self.budget.release(room, sent=bool(result.sent))
        if result.interrupted:
            stage("interjection", "interrupted", count=result.dropped)
            ctx.logger.info("主动发言拆分发送中有人插话，丢弃剩余 %d 条：room=%s", result.dropped, room)
        if result.failed and not result.sent:
            ctx.logger.warning("主动发言发送未成功：room=%s", room)
            return False
        if callback and result.sent:
            self._callbacks.pop(room, None)
        ctx.logger.info("主动发言完成：room=%s persona=%s count=%d", room, persona.name, self.budget.count(room))
        return bool(result.sent)
