"""文本发送：序列化发送、连接切换、发送节奏与取消。"""
from __future__ import annotations

import logging
import threading
from contextlib import contextmanager, nullcontext
from time import monotonic_ns
from types import FunctionType

from .. import diagnostics as diag
from ..conversation.outbound import native_key
from .message import CapabilityError, IdentifiedSubmission, VoiceSubmission
from .pacing import TextSendDelay
from .text import validate_mentions, validate_target
from .text_receipts import PendingText, TextNotSubmitted

logger = logging.getLogger("TextSend")


class _DeliveryEvidence:
    """Small immutable observations publish after the existing send lock has unwound."""

    def __init__(self, root, scope, medium):
        from ..integrations.reply_measure import DELIVERY_PURPOSE
        from ..conversation.foreground_trace import ACTION
        from .reply_piece import CURRENT_PIECE
        self.piece = CURRENT_PIECE.get()
        self.parent = ACTION.get() if root == diag.current_root() and scope == diag.current_scope() else None
        self.role = DELIVERY_PURPOSE.get()
        self.root, self.scope, self.medium = root, scope, medium
        self.subject = diag.new_ref()
        self.started = monotonic_ns()
        self.stage = "validation"
        self.attempts = []
        self.byte_size = None
        self.mentions = None
        self.text = None
        self.delay_ms = None
        self.lock_wait_ns = None

    def returned(self, result, ticket=0):
        # Never invoke a third-party __class__, truth test, equality or formatting hook.
        proof = "submit_unknown"
        native = None
        kind = type(result)
        if result is True or (kind is VoiceSubmission and self.medium == "voice"):
            proof = "backend_submit_only"
        elif kind is TextNotSubmitted and self.medium == "text":
            proof = "not_submitted"
        elif kind is IdentifiedSubmission:
            medium = getattr(result, "kind", None)
            value = getattr(result, "native_message_id", None)
            if (type(medium) is str and medium == self.medium and
                    (type(value) is int or (type(value) is str and len(value) <= 20))):
                number = native_key(value)
                if number:
                    proof = "server_ack_only"
                    native = diag.ref(f"native:{self.scope}:{number}")
        elif kind is PendingText and self.medium == "text":
            submitted = getattr(result, "submitted_on_return", None)
            if type(submitted) is bool:
                proof = "backend_submit_only" if submitted else "confirmation_pending"
        if type(ticket) is not int or not 0 < ticket < 2**63:
            ticket = 0
        pending = result if kind is PendingText and self.medium == "text" else None
        self.attempts.append((proof, ticket, native, monotonic_ns(), pending))

    def finish(self, failed):
        diag.emit("delivery.request", root=self.root, scope=self.scope, subject=self.subject, parent=self.parent,
                  medium=self.medium, role=self.role, status="failed" if failed else "returned", stage=self.stage,
                  link_ref=diag.ref(self.piece.operation) if self.piece else None,
                  index=self.piece.ordinal if self.piece else None,
                  byte_size=self.byte_size, mentions=self.mentions, delay_ms=self.delay_ms,
                  start_ns=self.started, duration_ns=monotonic_ns()-self.started, lock_wait_ns=self.lock_wait_ns,
                  scene=(("提交内容", self.text),) if self.text else None)
        for ordinal, (proof, ticket, native, boundary, pending) in enumerate(self.attempts, 1):
            attempt = diag.ref(f"ledger:{self.scope}:{ticket}") if ticket else self.subject
            fields = dict(root=self.root, scope=self.scope, parent=self.subject, subject=attempt,
                          medium=self.medium, ordinal=ordinal, role=self.role)
            diag.emit("delivery.attempt", **fields, status=proof, native_ref=native, boundary_ns=boundary)
            if pending is None:
                continue
            if proof == "confirmation_pending":
                pending.on_confirmation(lambda p=pending, f=fields: diag.emit(
                    "delivery.confirmation", **f, status="backend_submit_only", boundary_ns=p.confirmed_ns))
            if type(pending.server_ack_path) is str and pending.server_ack_path:
                pending.on_server_confirmation(lambda _, f=fields: diag.emit(
                    "delivery.server_ack", **f, status="server_ack_only"))


def _delivery_evidence(receipt, medium):
    if not diag.active():
        return None
    if receipt is not None and type(receipt) is not FunctionType:
        # Only the framework's function callbacks carry proven scope metadata.
        return None
    if receipt is not None and hasattr(receipt, "_diagnostic_root"):
        # A receipt explicitly outside diagnostic scope must not inherit a different message's scope.
        scope = getattr(receipt, "_diagnostic_scope", None)
        root = receipt._diagnostic_root
    else:
        scope = diag.current_scope()
        root = diag.current_root()
    if type(root) is not str or type(scope) is not str or len(root) != 32 or len(scope) != 32:
        return None
    return _DeliveryEvidence(root, scope, medium)


def _complete(send, receipt, ledger=None, attempt=0, evidence=None):
    try:
        result = send()
    except (OSError, RuntimeError):
        if evidence is not None:
            evidence.returned(None, attempt)
        if receipt is not None:
            receipt(False)
        raise
    if evidence is not None:
        evidence.returned(result, attempt)
        evidence.stage = "ledger"
    if ledger is not None:
        ledger.finish(attempt, result)
    if receipt is not None:
        receipt(result)
    return result


class ServiceFacade:
    """序列化发送与连接切换，避免卸载正在使用的原生桥接。"""

    def __init__(self, *, text_delay=None):
        self._lock = threading.RLock()
        self._send_lock = threading.Lock()
        self._last_delivery_ns = 0
        self.outbound = None
        self._backend = None
        self._available = False
        self._cancel = threading.Event()
        self.text_delay = TextSendDelay.from_config(text_delay)

    def _prepare(self, target, kind, body, receipt):
        if self.outbound is None:
            from .reply_piece import CURRENT_PIECE
            piece = CURRENT_PIECE.get()
            if piece and piece.recovery:
                raise RuntimeError("缺少可核对的发送记录")
            return 0
        metadata = getattr(receipt, "_outbound_metadata", None)
        source, body = metadata() if callable(metadata) else (0, body)
        return self.outbound.prepare(target, kind, body, source)

    def bind(self, backend):
        with self._lock:
            if self._backend is not None:
                raise RuntimeError("已有连接，需先关闭")
            self._backend = backend
            self._available = True
            self._cancel = threading.Event()

    @property
    def connected(self):
        with self._lock:
            return self._backend is not None and self._available

    @property
    def session_id(self):
        with self._lock:
            return self._backend.session_id if self._backend is not None and self._available else None

    @contextmanager
    def _serialized_delivery(self):
        with self._send_lock:
            try:
                yield
            finally:
                self._last_delivery_ns = monotonic_ns()

    def _typing_delay(self, text):
        from ..integrations.reply_budget import CURRENT
        from ..integrations.reply_measure import DELIVERY_PURPOSE

        seconds = self.text_delay.seconds_for(text)
        budget = CURRENT.get()
        if not budget or DELIVERY_PURPOSE.get() != "answer":
            return seconds
        if not budget.sent and budget.composition_ns:
            # 同一段撰写时间只抵首个气泡，上次发送以前的部分不占用本次间隔。
            start, end = budget.composition_ns
            overlap = max(0, end - max(self._last_delivery_ns, start))
            seconds = max(0.0, seconds - overlap / 1e9)
        # 剩余时间不够模拟打字时，优先交付已经写好的正文。
        return 0.0 if budget.clock() + seconds >= budget.deadline else seconds

    def send_text(self, to_wxid, content, *, expected_session=None, _mentions=(), delivery_guard=None, receipt=None):
        evidence = _delivery_evidence(receipt, "text")
        if evidence is None:
            return self._send_text(to_wxid, content, expected_session, _mentions, delivery_guard, receipt, None)
        try:
            result = self._send_text(to_wxid, content, expected_session, _mentions, delivery_guard, receipt, evidence)
        except BaseException:
            evidence.finish(True)
            raise
        evidence.finish(False)
        return result

    def _send_text(self, to_wxid, content, expected_session, _mentions, delivery_guard, receipt, evidence):
        validate_target(to_wxid)
        if not isinstance(content, str):
            raise ValueError("文本正文必须是字符串")
        encoded = content.encode("utf-8")
        if not encoded or len(encoded) > 1023 or b"\0" in encoded:
            raise ValueError("文本应为 1–1023 个 UTF-8 字节，且不能包含 NUL")
        if evidence is not None:
            evidence.byte_size, evidence.mentions = len(encoded), len(_mentions)
            evidence.text = content
            evidence.stage = "session"
        with self._lock:
            if self._backend is None or not self._available:
                raise RuntimeError("微信尚未连接")
            if expected_session and expected_session != self._backend.session_id:
                raise RuntimeError("消息所属的微信连接已结束，跳过旧会话回复")
            if _mentions and not callable(getattr(self._backend, "send_at_text", None)):
                raise CapabilityError("当前后端尚未开放真实群艾特")
            backend, cancel = self._backend, self._cancel
        # 等待不占用连接锁，状态查询、断线清理和退出可以及时进行。
        # 发送锁覆盖等待及原生发送，多个插件不会同时等待后集中发送。
        if evidence is not None:
            wait_started = monotonic_ns()
            evidence.stage = "send_lock"
        with self._serialized_delivery():
            if evidence is not None:
                evidence.lock_wait_ns = monotonic_ns()-wait_started
            with self._lock:
                self._check_pending(backend, cancel)
            seconds = self._typing_delay(content)
            if evidence is not None:
                evidence.delay_ms = round(seconds * 1000)
            logger.debug("文本发送等待 %.3f 秒（%d 个字符）", seconds, len(content))
            from .reply_piece import CURRENT_PIECE
            piece = CURRENT_PIECE.get()
            attempts = 1 if piece and piece.recovery else 2
            for attempt in range(attempts):
                if evidence is not None:
                    evidence.stage = "pacing"
                if cancel.wait(seconds if attempt == 0 else 0.3):
                    raise RuntimeError("微信连接已结束，取消待发送文本")
                with self._lock:
                    self._check_pending(backend, cancel)
                    if evidence is not None:
                        evidence.stage = "guard"
                    with delivery_guard() if delivery_guard is not None else nullcontext():
                        if evidence is not None:
                            evidence.stage = "prepare"
                        ticket = self._prepare(to_wxid, "text", content, receipt)
                        if evidence is not None:
                            evidence.stage = "backend"
                        try:
                            result = (backend.send_at_text(to_wxid, content, _mentions) if _mentions
                                      else backend.send_text(to_wxid, content))
                        except TextNotSubmitted as error:
                            if evidence is not None:
                                evidence.returned(error, ticket)
                            if self.outbound is not None:
                                self.outbound.finish(ticket, error)
                            if attempt + 1 < attempts:
                                continue
                            result = error
                        except (OSError, RuntimeError):
                            if evidence is not None:
                                evidence.returned(None, ticket)
                            if receipt is not None:
                                receipt(False)
                            raise
                        else:
                            if evidence is not None:
                                evidence.returned(result, ticket)
                        if evidence is not None:
                            evidence.stage = "ledger"
                        if self.outbound is not None:
                            self.outbound.finish(ticket, result, session_id=backend.session_id)
                        if receipt is not None:
                            receipt(result)
                        return result

    def send_at_text(self, room_wxid, content, at_list, *, expected_session=None, display_names=None, delivery_guard=None,
                     receipt=None):
        members = validate_mentions(room_wxid, at_list)
        if not isinstance(content, str) or not content:
            raise ValueError("文本正文必须是非空字符串")
        names = members if display_names is None else display_names
        if not isinstance(names, (list, tuple)) or len(names) != len(members) or any(
                not isinstance(name, str) or not name.strip() or len(name) > 64 or
                any(ch in name for ch in ("\n", "\r", "\0")) for name in names):
            raise ValueError("艾特显示昵称必须与成员列表一一对应，且每个昵称最多 64 字符")
        # 标签用于显示；真实通知始终使用 members 中的微信 ID。
        labels = " ".join("@" + name + " " for name in names)
        return self.send_text(room_wxid, labels + "\n" + content,
                              expected_session=expected_session, _mentions=members, delivery_guard=delivery_guard, receipt=receipt)

    def send_image(self, room_wxid, path, *, expected_session, delivery_guard=None, receipt=None):
        return self._media_call("image", room_wxid, path, expected_session, delivery_guard, receipt)

    def send_voice(self, chat_id, path, *, expected_session=None, delivery_guard=None, receipt=None):
        return self._media_call("voice", chat_id, path, expected_session, delivery_guard, receipt)

    def _media_call(self, kind, target, path, expected_session, delivery_guard, receipt):
        evidence = _delivery_evidence(receipt, kind)
        if evidence is None:
            return self._send_media(kind, target, path, expected_session, delivery_guard, receipt, None)
        try:
            result = self._send_media(kind, target, path, expected_session, delivery_guard, receipt, evidence)
        except BaseException:
            evidence.finish(True)
            raise
        evidence.finish(False)
        return result

    def _send_media(self, kind, target, path, expected_session, delivery_guard, receipt, evidence):
        if kind == "voice":
            validate_target(target)
        if evidence is not None:
            wait_started = monotonic_ns()
            evidence.stage = "send_lock"
        with self._serialized_delivery(), self._lock:
            if evidence is not None:
                evidence.lock_wait_ns = monotonic_ns()-wait_started
                evidence.stage = "session"
            if kind == "image":
                if not self._available or self._backend.session_id != expected_session:
                    raise RuntimeError("消息所属的微信连接已结束，跳过旧会话回复")
                def send():
                    return self._backend.send_image(target, path)
            else:
                if not self._available:
                    raise RuntimeError("微信尚未连接")
                if expected_session is not None and self._backend.session_id != expected_session:
                    raise RuntimeError("消息所属的微信连接已结束，跳过旧会话回复")
                voice = getattr(self._backend, "send_voice", None)
                if not callable(voice):
                    raise CapabilityError("当前后端尚未开放语音条发送")
                def send():
                    return voice(target, path)
            if evidence is not None:
                evidence.stage = "guard"
            with delivery_guard() if delivery_guard is not None else nullcontext():
                if evidence is not None:
                    evidence.stage = "prepare"
                ticket = self._prepare(target, kind, str(path) if kind == "image" else "", receipt)
                if evidence is not None:
                    evidence.stage = "backend"
                return _complete(send, receipt, self.outbound, ticket, evidence)

    def _check_pending(self, backend, cancel):
        if cancel.is_set() or not self._available or self._backend is not backend or self._cancel is not cancel:
            raise RuntimeError("微信连接已结束，取消待发送文本")

    def cancel_pending(self):
        with self._lock:
            self._available = False
            self._cancel.set()

    def send_payload(self, payload, *, expected_session=None):
        if payload.get("type") != 11237:
            raise CapabilityError("当前后端只支持文本发送 11237")
        data = payload["data"]
        return self.send_text(data["to_wxid"], data["content"], expected_session=expected_session)

    def close(self):
        with self._lock:
            self.cancel_pending()
            if self._backend is None:
                return None
            # 清理失败时仍持有此实例，下次可以继续清理，不能重新注入。
            result = self._backend.stop()
            self._backend = None
            return result


class LegacyService:
    def __init__(self, service, session_id):
        self._service, self._session_id = service, session_id

    def send_text(self, to_wxid, content):
        return self._service.send_text(to_wxid, content, expected_session=self._session_id)

    def send_payload(self, payload):
        return self._service.send_payload(payload, expected_session=self._session_id)
