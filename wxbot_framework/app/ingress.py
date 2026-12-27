"""消息接收入口：把一条收到的消息交给成员库、维护通道与插件。

顺序即契约，逐段阅读即可看清一条消息的去向：

1. 唯一维护者私聊是管理通道，不要求加入群收发名单；
2. 其余消息先按 ``chat_allowlist`` 过滤；
3. ``capture`` 先编号再落库，落库慢时发题水位仍能排除已收到的答案；
4. 落库成功后通知学习线程；
5. 冷处理成员单独分发，其余消息进入快速上下文清空、群维护分流；
6. 准备档案查询，交给插件分发。
"""
from __future__ import annotations

import logging
from xml.etree import ElementTree as ET
from dataclasses import replace

from .. import diagnostics as diag
from ..conversation import cold_state
from ..conversation.outbound import native_key
from ..conversation.controls import prepare_reset

logger = logging.getLogger("Bot")


class MessageIngress:
    """接收处理；运行时对象由应用装配，这里只按顺序调用公开接口。"""

    def __init__(self, app):
        self.app = app

    def submit(self, message):
        app = self.app
        allowed = app.config.get("chat_allowlist", [])
        # 手工装配的替身应用可能没有维护通道与学习线程。
        router = getattr(app, "maintenance_router", None)
        # 唯一维护者私聊是明确的管理通道，不要求把其个人会话加入群收发名单。
        if (router and not message.is_group and app.members.is_admin(message.sender_id) and
                message.chat_id == message.sender_id):
            if diag.active():
                router.submit(message, private_trace=True)
            else:
                router.submit(message)
            return
        if not allowed or message.chat_id in allowed:
            message = self._trace_receipt(message)
            # 必须先编号：落库慢时，发题水位仍能排除已经收到但尚未入队的答案。
            message = app.plugins.capture(message)
            if app.members is not None:
                if message.is_group and message.type == 10002 and "<revokemsg>" in message.text:
                    number = ""
                    # Only the explicitly revoked server number, never the notice's own ID.
                    if len(message.text) <= 8192 and "<!DOCTYPE" not in message.text.upper() and "<!ENTITY" not in message.text.upper():
                        try:
                            root = ET.fromstring(message.text)
                            node = root if root.tag == "revokemsg" else root.find(".//revokemsg")
                            if node is not None:
                                number = node.findtext("newmsgid", "")
                        except ET.ParseError:
                            pass
                    app.members.turns.invalidate_dialogues(message.chat_id, revoked_number=number)
                    if message.trace_ref:
                        self._trace(message, "revoke", key_present=bool(native_key(number)),
                                    subject=self._native_ref(message.trace_scope, number))
                    return
                try:
                    inserted = app.members.record(message)
                    worker = getattr(app, "memory_worker", None)
                    if message.trace_ref:
                        self._trace(message, "history_inserted" if inserted else "history_not_inserted")
                    if inserted and worker:
                        worker.notify()
                        if message.trace_ref:
                            self._trace(message, "learn_notified")
                except Exception:
                    logger.exception("群文本保存失败，消息继续分发到插件")
                    if message.trace_ref:
                        self._trace(message, "history_failed")
            if message.data.get("dispatch_to_plugins", True):
                if (cold_state.active(getattr(app, "room_state", None), message)
                        and ("ajie_version" not in app.config or app.plugins.cold_enabled(message.chat_id))):
                    if message.trace_ref:
                        self._trace(message, "cold_plugins")
                    app.plugins.dispatch(replace(message, data={**message.data, "cold_at_ingress": True}))
                    return
                message = prepare_reset(message, app.members)
                if router and router.submit(message):
                    if message.trace_ref:
                        self._trace(message, "maintenance_group")
                    return
                if app.members is not None:
                    message = app.members.profile_queries.prepare(message)
                if message.trace_ref:
                    self._trace(message, "plugins")
                app.plugins.dispatch(message)
            elif message.trace_ref:
                self._trace(message, "no_plugin_dispatch")
        elif diag.active():
            with diag.bound(None, scope=None):
                diag.emit("ingress.decision", reason="not_allowed")

    @staticmethod
    def _native_ref(scope, value):
        number = native_key(value)
        return diag.ref(f"native:{scope}:{number}") if scope and number else None

    def _trace_receipt(self, message):
        if not diag.active():
            return message
        members = self.app.members
        if (not message.is_group or members is None or not members.history_enabled or
                getattr(members, "daily_clear", False) or
                message.chat_id not in members.groups):
            with diag.bound(None, scope=None):
                diag.emit("ingress.decision", reason="not_observable")
            return replace(message, trace_ref=None, trace_scope=None) if message.trace_ref else message
        scope = diag.scope_ref(members.account, message.chat_id)
        reused = message.trace_ref if (message.trace_origin == "bridge_callback" and message.trace_scope == scope) else None
        root = (reused or diag.new_ref()) if scope else None
        if root is None:
            return replace(message, trace_ref=None, trace_scope=None) if message.trace_ref else message
        native = self._native_ref(scope, message.data.get("native_message_id"))
        diag.emit("ingress.received", root=root, scope=scope, subject=native,
                  msg_type=message.type, is_self=message.is_self, is_group=True,
                  mentioned=bool(message.data.get("is_at_self")),
                  quoted=bool(message.data.get("quote")), key_present=native is not None,
                  source=message.trace_origin,
                  scene=(("收到的文字", message.text),)
                  if not message.is_self and message.type == 1 and message.data.get("is_at_self") else None)
        return replace(message, trace_ref=root, trace_scope=scope)

    @staticmethod
    def _trace(message, reason, *, subject=None, **fields):
        if message.trace_ref:
            diag.emit("ingress.decision", root=message.trace_ref, scope=message.trace_scope,
                      subject=subject, reason=reason, **fields)
