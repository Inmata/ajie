"""插件实例、串行消息队列和资源释放。"""
from __future__ import annotations

import copy
from datetime import datetime
import time
import queue
import threading
from contextlib import nullcontext

from .. import diagnostics as diag
from ..sdk import LegacyService, PluginContext
from .source import release_module


class _Busy(RuntimeError):
    pass


class PluginRecord:
    def __init__(self, spec, instance, context, module_name, queue_size):
        self.spec, self.instance, self.context = spec, instance, context
        self.module_name = module_name
        self.queue = queue.Queue(maxsize=queue_size)
        self.stop_event = threading.Event()
        self.ready = threading.Event()
        self.ready.set()
        self._service_users = 0
        self._services_idle = threading.Event()
        self._services_idle.set()
        self.receives_messages = callable(getattr(instance, "on_message", None))
        self.active = True
        self.draining = False
        self.handled = self.errors = self.dropped = 0
        self.last_callback = None
        self.last_error = ""
        self.unload_error = ""
        self.thread = threading.Thread(target=self._run, name=f"Plugin.{spec.name}", daemon=True)

    @property
    def accepting(self):
        return self.active and not self.draining

    def _trace(self, kind, root, scope, status):
        if root:
            diag.emit(kind, root=root, scope=scope, plugin=self.spec.name, status=status)

    def enqueue(self, message):
        if not self.receives_messages:
            return
        if isinstance(self.context, PluginContext) and not self.context.allows_room(message.chat_id):
            return
        root = getattr(message, "trace_ref", None)
        scope = getattr(message, "trace_scope", None) if root else None
        if isinstance(self.context, PluginContext) and not self.context.allows_sender(message.sender_id):
            self._trace("plugin.queue", root, scope, "sender_excluded")
            return
        if not self.accepting:
            self._trace("plugin.queue", root, scope, "inactive")
            return
        try:
            self.queue.put_nowait(message)
        except queue.Full:
            self.dropped += 1
            self._trace("plugin.queue", root, scope, "queue_full")
            if self.dropped == 1 or self.dropped % 100 == 0:
                self.context.logger.warning("插件队列已满，累计丢弃 %d 条", self.dropped)
        else:
            self._trace("plugin.queue", root, scope, "enqueued")

    def _run(self):
        try:
            while not self.stop_event.is_set():
                message = self.queue.get()
                if message is None:
                    self.queue.task_done()
                    break
                self.ready.wait()
                root = getattr(message, "trace_ref", None)
                scope = getattr(message, "trace_scope", None) if root else None
                outcome = "inactive" if root else None
                started = None
                try:
                    if not self.active:
                        continue
                    started = time.monotonic_ns()
                    if root:
                        self._trace("plugin.callback", root, scope, "started")
                        with diag.bound(root, scope=scope):
                            self._dispatch_callback(message)
                        outcome = "returned"
                    else:
                        self._dispatch_callback(message)
                    self.handled += 1
                except BaseException as error:
                    if root:
                        outcome = "failed"
                    self.errors += 1
                    self.last_error = str(error)
                    self.context.logger.exception("插件处理消息失败；继续处理后续消息")
                finally:
                    if started is not None:
                        self.last_callback = (time.time(), time.monotonic_ns() - started)
                    if outcome is not None:
                        self._trace("plugin.callback", root, scope, outcome)
                    self.queue.task_done()
        finally:
            self.unload()

    def _dispatch_callback(self, message):
        if self.spec.api == "legacy":
            service = LegacyService(self.context._service, message.session_id)
            self.instance.on_message(message.protocol, copy.deepcopy(dict(message.data)), service)
        else:
            self.instance.on_message(message, self.context)

    def acquire_service(self, feature):
        # 计数随管理器的实例选择一起加锁。换包期间旧实例的文件已被移走，暂停出借。
        implementation = self.context._services.get(feature) if self.ready.is_set() else None
        if implementation is not None:
            self._service_users += 1
            self._services_idle.clear()
        return implementation

    def release_service(self):
        self._service_users -= 1
        if not self._service_users:
            self._services_idle.set()

    def unload(self):
        # 强制停机也要等最后一位调用者释放，管理器仍按原超时返回待停止的插件。
        self._services_idle.wait()
        try:
            with self.context._resources if isinstance(self.context, PluginContext) else nullcontext():
                if self.spec.api == "v1" and callable(getattr(self.instance, "on_unload", None)):
                    self.instance.on_unload(self.context)
        except (Exception, SystemExit) as error:
            self.unload_error = f"插件资源释放失败：{error}"
            self.context.logger.exception("插件资源释放失败")
        finally:
            release_module(self.module_name)

    def counts(self):
        last = self.last_callback
        return dict(handled=self.handled, errors=self.errors, dropped=self.dropped,
                    messages_pending=self.queue.unfinished_tasks, borrowed=self._service_users,
                    last_callback_at=datetime.fromtimestamp(last[0]).isoformat(timespec="seconds") if last else None,
                    last_callback_ms=round(last[1] / 1e6, 3) if last else None, model_requests=self.context.model_requests)

    def busy(self):
        # unfinished_tasks 同时覆盖排队、已取出未执行以及执行中的消息。
        if self.queue.unfinished_tasks or self._service_users:
            return True
        pending = getattr(self.instance, "has_pending_callbacks", None)
        return bool(self.spec.api == "v1" and callable(pending) and pending())

    def require_idle(self):
        if self.busy():
            raise _Busy(f"插件 {self.spec.name} 正在处理消息或提供服务，请稍后重试")

    def deactivate(self, *, force=False):
        if not self.active:
            return
        if not force:
            self.require_idle()
        self.active = False
        self.stop_event.set()
        if not self.receives_messages:
            # 纯能力插件平时没有工作线程，退出也要纳入有界等待。
            self.thread.start()
        elif self.thread.ident is None:
            self.unload()
        else:
            try:
                self.queue.put_nowait(None)
            except queue.Full:
                pass  # 强制退出时，工作线程处理完当前消息就会结束。

    def join(self):
        """有界等待线程退出；返回是否已退出，供停止流程报告未完成。"""
        if self.thread.ident is None:
            return True
        self.thread.join(timeout=3)
        if self.thread.is_alive():
            self.context.logger.warning("插件退出仍在等待回调或 on_unload；主程序继续清理连接")
            return False
        return True
