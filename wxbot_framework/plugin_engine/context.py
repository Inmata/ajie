"""插件上下文：只暴露已装配的服务和稳定的回复接口。"""
from __future__ import annotations

import copy
import logging
from contextlib import ExitStack, contextmanager, nullcontext
from time import monotonic_ns
from types import MappingProxyType

from .. import diagnostics as diag
from ..messaging.message import CapabilityError
from ..messaging.reply_piece import CURRENT_PIECE, scoped_entry
from ..messaging.text_receipts import PendingText, TextNotSubmitted
from ..integrations.reply_budget import CURRENT
from ..integrations.reply_measure import DELIVERY_PURPOSE, emit
from .packages import checked_path


class PluginContext:
    def __init__(self, name, options, service, capabilities, *, llm_config_path=None, member_store=None,
                 knowledge_store=None, room_state_store=None, display_timezone=None, message_watermarks=None,
                 data_directory=None, feature_options=None, managed_features=False, media_paths=None, active_commands=None,
                 borrow_service=None):
        self.name = name
        self.config = MappingProxyType(copy.deepcopy(options))
        self.logger = logging.getLogger(f"Plugin.{name}")
        self.capabilities = frozenset(capabilities)
        self._service = service
        self._llm_config_path = llm_config_path
        self._llm = None
        self._jev = None
        self._magpie = None
        self._extra_models = []
        self._members = member_store
        from ..messaging.delivery import ServiceFacade
        from ..conversation.members import MemberStore
        if type(service) is ServiceFacade and isinstance(member_store, MemberStore):
            service.outbound = member_store.outbound
            from ..recent_images import RECENT_IMAGES
            RECENT_IMAGES.bind_observer(member_store)
        self._knowledge = knowledge_store
        self._room_state = room_state_store
        self.display_timezone = display_timezone
        self._message_watermarks = message_watermarks
        self._data_directory = data_directory
        self._active_commands = active_commands
        self._feature_options = feature_options
        self._borrow_service = borrow_service
        self._registering = ()
        self._services = {}
        self._managed_features = managed_features
        self.media_paths = MappingProxyType(dict(media_paths or dict.fromkeys(("songs", "voice", "asr", "images"))))
        self._resources = ExitStack()
        self._include_rooms = frozenset(options.get("include_rooms", ()))
        self._exclude_rooms = frozenset(options.get("exclude_rooms", ()))
        self._sender_scope = options.get("sender_scope", "全部成员")
        self._sender_ids = frozenset(options.get("sender_ids", ()))

    @property
    def data_dir(self):
        """本插件的持久目录。只在首次使用时创建，代码更新和卸载均保留。"""
        if self._data_directory is None:
            raise CapabilityError("尚未配置插件数据目录")
        directory = checked_path(self._data_directory / self.name)
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def on_cleanup(self, callback, *args, **kwargs):
        """注册按相反顺序执行的清理动作，加载中途失败时同样执行。"""
        return self._resources.callback(callback, *args, **kwargs)

    def allows_room(self, room):
        return room not in self._exclude_rooms and (not self._include_rooms or room in self._include_rooms)

    def allows_sender(self, sender):
        if self._sender_scope == "仅维护者":
            return self._members is not None and self._members.is_admin(sender)
        if self._sender_scope == "指定成员":
            return sender in self._sender_ids
        return True

    def config_for(self, room):
        """仅给适用群叠加单独设置。未覆盖的字段随全局配置更新。"""
        if not self.allows_room(room):
            return None
        if "room_overrides" not in self.config:
            return self.config
        values = dict(self.config)
        values.update(values.pop("room_overrides").get(room, {}))
        return MappingProxyType(values)

    def provide(self, feature, implementation):
        """在 on_load 中为清单声明的功能注册本实例提供的函数或对象。"""
        if feature not in self._registering:
            raise ValueError(f"只能在 on_load 注册 provides 声明的功能：{feature}")
        if implementation is None or feature in self._services:
            raise ValueError(f"服务实现为空或重复注册：{feature}")
        self._services[feature] = implementation

    def service(self, feature, room_id):
        """在 with 块内借用本群当前的服务。未启用或未注册时得到 None。"""
        if self._borrow_service is None or not self.allows_room(room_id):
            return nullcontext(None)
        return self._borrow_service(feature, room_id)

    def active_commands(self, room, sender=None):
        """本群已加载的公开命令与维护命令。独立回放没有插件目录时返回 None。"""
        if self._active_commands:
            public, admin, _ = self._active_commands(room, sender)
            return frozenset(public), frozenset(admin)
        return None

    def feature_options(self, feature, *, room=None):
        if self._feature_options is not None:
            return self._feature_options(feature, room=room)
        return None

    def has_feature(self, feature, *, room=None):
        return self.feature_options(feature, room=room) is not None

    @property
    def managed_features(self):
        """当前上下文使用 A 姐实例管理的功能与数据目录。"""
        return self._managed_features

    def feature_enabled(self, feature, *, room=None):
        """旧回放按原路径执行，A 姐实例仅使用实际启用的能力。"""
        return not self._managed_features or self.has_feature(feature, room=room)

    def message_watermark(self, room):
        """当前群已进入框架的最大接收序号，包含仍在落库或排队的消息。"""
        return self._message_watermarks.latest(room) if self._message_watermarks is not None else 0

    @property
    def message_epoch(self):
        return self._message_watermarks.epoch if self._message_watermarks is not None else ""

    @property
    def members(self):
        if self._members is None:
            raise CapabilityError("尚未配置框架成员目录")
        return self._members

    @property
    def room_state(self):
        """按群共享的插件状态；未配置成员目录时为 None，插件需自行降级。"""
        return self._room_state

    @property
    def knowledge(self):
        if self._knowledge is None:
            raise CapabilityError("尚未配置知识库；知识库由应用启动时装配")
        return self._knowledge

    def track_model(self, client):
        """把本插件另建的模型客户端计入当前实例的请求统计。"""
        self._extra_models.append(client)
        return client

    @property
    def model_requests(self):
        return sum(getattr(client, "request_count", 0) for client in (self._llm, self._jev, *self._extra_models))

    @property
    def llm(self):
        if self._llm is None:
            if self._llm_config_path is None:
                raise ValueError("尚未配置大模型文件")
            from ..integrations.llm import LLMClient
            self._llm = LLMClient.from_file(self._llm_config_path)
        return self._llm

    @property
    def jev(self):
        """Jev 判断客户端：读同一份大模型配置的 "jev" 段，缺省项取主模型配置。"""
        if self._jev is None:
            if self._llm_config_path is None:
                raise ValueError("尚未配置大模型文件")
            from ..integrations.jev import JevClient
            self._jev = JevClient.from_file(self._llm_config_path)
        return self._jev

    @property
    def magpie(self):
        """本机 Magpie 识图 / 联网工具：读同一份大模型配置的可选 "magpie_tools" 段，缺省用本机默认地址。"""
        if self._magpie is None:
            if self._llm_config_path is None:
                raise ValueError("尚未配置大模型文件")
            from ..integrations.magpie_tools import MagpieTools
            self._magpie = MagpieTools.from_file(self._llm_config_path)
        return self._magpie

    def send_text(self, chat_id, text):
        return self._service.send_text(chat_id, text)

    def personality(self, message):
        from ..conversation.personality import PersonalityState
        return self._members.personality(message.chat_id) if self._members is not None else PersonalityState(message.chat_id)

    def llm_for(self, message, *, personality=None, for_reply=False, speaker=None):
        from ..conversation.personality import PersonalityLLM
        state = personality if personality is not None else self.personality(message)
        return PersonalityLLM(self.llm, state, for_reply=for_reply, speaker=speaker, current=lambda: self._members is None or
                              self._members.personality_is_current(state))

    def personality_guard(self, state):
        return self._members.personality_delivery_guard(state) if self._members is not None else nullcontext()

    @contextmanager
    def response_guard(self, snapshot, personality):
        with self.members.delivery_guard(snapshot), self.personality_guard(personality):
            yield

    @scoped_entry
    def reply(self, message, text, *, delivery_guard=None):
        return self._service.send_text(message.chat_id, text, expected_session=message.session_id,
                                       delivery_guard=delivery_guard, receipt=self._receipt(message, "text", text=text))

    @scoped_entry
    def reply_image(self, message, path, *, delivery_guard=None, source_id=0, revision=0):
        if "group.image.send" not in self.capabilities:
            raise CapabilityError("当前后端尚未开放群图片发送")
        return self._service.send_image(message.chat_id, path, expected_session=message.session_id,
                                        delivery_guard=delivery_guard, receipt=self._receipt(
                                            message, "image", path=path, source_id=source_id, revision=revision))

    @scoped_entry
    def reply_voice(self, message, path, *, transcript="", delivery_guard=None):
        if "voice.send" not in self.capabilities:
            raise CapabilityError("当前后端尚未开放语音条发送")
        sent = self._service.send_voice(message.chat_id, path, expected_session=message.session_id,
                                        delivery_guard=delivery_guard, receipt=self._receipt(message, "voice", text=transcript))
        return bool(sent)

    @scoped_entry
    def reply_at(self, message, text, *, display_name=None, delivery_guard=None):
        if not message.is_group:
            raise ValueError("reply_at 仅用于群消息")
        if self._members is not None:
            member = self._members.find_by_wxid(message.sender_id, message.chat_id)
            if member is not None and (display_name is None or member.self_named):
                display_name = member.display_name
            elif display_name is None:
                display_name = self._members.wechat_name(message.sender_id) or "群友"
        return self._service.send_at_text(message.chat_id, text, [message.sender_id],
                                          expected_session=message.session_id,
                                          display_names=[display_name] if display_name is not None else None,
                                          delivery_guard=delivery_guard, receipt=self._receipt(message, "text", text=text))

    def reply_send_seconds(self, text, display):
        from ..conversation.utterance import QA, plan_utterance
        prefix = "@" + display + "\u2005\n"
        plan = plan_utterance(text, QA, byte_budget=1023-len(prefix.encode("utf-8")))
        return sum(self._service.text_delay.maximum_for(prefix + part) + 0.3 for part in plan.parts)

    def _receipt(self, message, kind, *, text="", path=None, source_id=0, revision=0):
        purpose = DELIVERY_PURPOSE.get()
        piece = CURRENT_PIECE.get()
        members = self._members
        persist = members is not None and members.history_enabled and message.chat_id in members.groups

        def record(result):
            boundary = monotonic_ns()
            budget = CURRENT.get()
            if result and budget is not None and purpose == "answer":
                budget.submitted()
            if isinstance(result, PendingText) and not result:
                result.bind_piece(piece)
            if not persist:
                return
            room = message.chat_id
            try:
                with members.transaction() as db:
                    target = members.message_id(message) or 0
                    source = source_id or (budget.source_id if budget is not None else 0) or target
                    state = db.execute(
                        "SELECT generation,context_floor FROM chat_buffers WHERE account=? AND room=?",
                        (members.account, room)).fetchone()
                    generation, floor = state if state is not None else (0, 0)
                    output = text if result else ""
                    if result and (not source or source > floor):
                        if kind == "image":
                            # 只描述提交给发送接口的文件；还不能说群里出现了这张图。
                            from pathlib import Path
                            import hashlib
                            output = hashlib.md5(Path(path).read_bytes()).hexdigest()
                    status = "submitted" if result else ("not_submitted" if isinstance(result, TextNotSubmitted) else "unconfirmed")
                    row = db.execute("""INSERT INTO reply_receipts(account,room,source_id,generation,revision,kind,status,output,created_at)
                        VALUES(?,?,?,?,?,?,?,?,?)""", (members.account, room, source, generation,
                        budget.revision if budget is not None else revision, kind, status,
                        output, members.now().isoformat())).lastrowid
                    if piece:
                        db.execute("INSERT INTO reply_receipt_context VALUES(?,?,?,?)",
                                   (row,purpose,piece.operation,piece.ordinal))
                delivery = dict(source_id=source, receipt_id=row, generation=generation, medium=kind, purpose=purpose,
                                revision=budget.revision if budget is not None else revision)
                native_id = getattr(result, "client_message_id", None)
                emit("backend_receipt", **delivery, status=status, boundary_ns=boundary,
                     client_message_id=native_id if isinstance(native_id, str) else None)
                if isinstance(result, PendingText) and not result:
                    def confirmed():
                        confirmation = monotonic_ns()
                        try:
                            with members.transaction() as db:
                                updated = db.execute("""UPDATE reply_receipts SET status='submitted',output=?
                                    WHERE id=? AND status='unconfirmed' AND NOT EXISTS
                                    (SELECT 1 FROM chat_buffers WHERE account=? AND room=? AND
                                    (generation<>? OR (?<>0 AND context_floor>=?)))""",
                                    (text, row, members.account, room, generation, source, source))
                            if updated.rowcount:
                                emit("backend_receipt", **delivery, status="submitted", late=True,
                                     boundary_ns=confirmation)
                        except Exception:
                            self.logger.exception("迟到的微信文字回执未能登记")
                    result.on_confirmation(confirmed)
            except Exception:
                self.logger.exception("发送结果未能登记：会话=%s 类型=%s 接口确认=%s", room, kind, bool(result))
        def metadata():
            budget = CURRENT.get()
            source = source_id or (budget.source_id if budget is not None else 0)
            if not source and persist:
                source = members.message_id(message) or 0
            return source, str(path) if kind == "image" else text
        record._outbound_metadata = metadata
        record._diagnostic_scope = getattr(message, "trace_scope", None)
        record._diagnostic_root = getattr(message, "trace_ref", None)
        if record._diagnostic_scope and record._diagnostic_scope == diag.current_scope():
            record._diagnostic_root = diag.current_root() or record._diagnostic_root
        return record
