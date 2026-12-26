"""长期运行、连接监督与本地控制台命令。"""
from __future__ import annotations

import logging
import queue
import signal
import threading
import time

from .. import diagnostics as diag
from ..integrations.media_resources import media_paths
from ..integrations.voice_asr import has_model_files
from ..integrations.wechat import CAPABILITIES, TEXT_CAPABILITIES, NativeFileHelperBackend, NativeTextBackend
from ..plugin_engine.manager import PluginManager
from ..sdk import ServiceFacade
from ..conversation.members import MemberStore
from ..memory.knowledge import KnowledgeStore
from ..feature_config import feature_options, maintenance_options
from .announcements import send_startup_messages
from .bootstrap import release, startup_services
from .control import RuntimeControl
from .console import ConsoleCommands
from .ingress import MessageIngress
from .maintenance import MaintenanceRouter, MaintenanceService

logger = logging.getLogger("Bot")


class BotApplication:
    def __init__(self, root, store, *, backend_factory=None):
        self.root, self.store = root, store
        self.config = store.load()
        self.display_timezone = self.config.get("display_timezone", "Asia/Shanghai")
        self.service = ServiceFacade(text_delay=self.config.get("text_send_delay"))
        self.members = MemberStore.from_config(self.config, self.store.path.parent)
        self.service.outbound = self.members.outbound if self.members is not None else None
        if self.members is not None:
            from ..recent_images import RECENT_IMAGES
            RECENT_IMAGES.bind_observer(self.members)
        self.knowledge = (KnowledgeStore(self.members, display_timezone=self.display_timezone)
                          if self.members is not None else None)
        self.room_state = self.members.room_state if self.members is not None else None
        self.memory_options, self.hourly_options = feature_options(self.config)
        self.memory_worker = self.hourly_scheduler = None
        self.startup_notice = None
        self.startup_greeting = None
        self._startup_messages_attempted = False
        self._background_lock = threading.RLock()
        generic = self.config.get("backend") == "native_text"
        capabilities = TEXT_CAPABILITIES if generic else CAPABILITIES
        self.plugins = PluginManager(root / "plugins", store, self.service, capabilities,
                                     self.config.get("plugin_queue_size", 128), member_store=self.members,
                                     knowledge_store=self.knowledge, room_state_store=self.room_state,
                                     on_features_changed=self._features_changed if "ajie_version" in self.config else None)
        # 插件发现后复用与发送相同的署名快照校验公告长度。
        self.contributors = self.plugins.contributions()
        self.maintenance_options = maintenance_options(self.config, contributors=self.contributors)
        self.maintenance = (MaintenanceService(self.knowledge, control=RuntimeControl(self),
                                               options=self.maintenance_options)
                            if self.knowledge else None)
        self.maintenance_router = MaintenanceRouter(self.maintenance, self.service) if self.maintenance else None
        self.backend_factory = backend_factory or self._make_backend
        self.backend = None
        self.stop_event = threading.Event()
        self.ready_event = threading.Event()
        self.commands = queue.Queue()
        self.last_cleanup = None
        self._connection_ready = False
        self._voice_recognition = (0, "")
        self._last_connection_log = 0
        self._last_connection_error = ""
        # 控制台命令只做解析；命令实现见 app/console.py。
        self.console = ConsoleCommands(self)

    def _make_backend(self):
        if self.config.get("backend") != "native_text":
            return NativeFileHelperBackend(self.root, self.config)
        rooms = self.members.groups if self.members is not None and self.members.history_enabled else ()
        allowed = self.config.get("chat_allowlist") or rooms
        authorized = set(rooms).intersection(allowed)
        trace_rooms = authorized if self.members is not None and not self.members.daily_clear else ()
        config = self.config
        transcriber = None
        if "ajie_version" in config:
            config = {**config, "image_directory": str(self.store.path.parent / "data" / "images")}
            voice_rooms = frozenset()
            self._voice_recognition = (0, "")
            for room in sorted(authorized):
                with self.plugins.borrow_service("media.asr", room) as provider:
                    if provider is not None:
                        voice_rooms = provider.connect(authorized)
                        failure = getattr(provider, "start_failure", "")
                        self._voice_recognition = (len(voice_rooms), failure if failure in (
                            "resources", "dependency", "io", "model") else "")
                        if voice_rooms:
                            transcriber = provider
                        break
            authorized = voice_rooms
        return NativeTextBackend(self.root, config, voice_rooms=authorized, trace_rooms=trace_rooms,
                                 transcriber=transcriber)

    def voice_recognition_status(self):
        config = self.plugins.config
        if not config.get("plugins", {}).get("voice_recognition", {}).get("enabled"):
            return {"state": "disabled", "rooms": 0, "failure": ""}
        rooms, failure = self._voice_recognition
        if self._connection_ready and (rooms or failure):
            return {"state": "failed" if failure else "ready", "rooms": rooms, "failure": failure}
        if not self.plugins.is_active("voice_recognition"):
            directory = media_paths(config, self.store.path.parent)["asr"]
            try:
                present = has_model_files(directory)
            except OSError:
                return {"state": "failed", "rooms": 0, "failure": "io"}
            if not present:
                return {"state": "failed", "rooms": 0, "failure": "resources"}
        return {"state": "waiting", "rooms": 0, "failure": ""}

    def _log_connection_error(self, error):
        text = f"{type(error).__name__}: {error}"
        now = time.monotonic()
        if text != self._last_connection_error or now - self._last_connection_log >= 30:
            logger.warning("等待微信连接：%s", text)
            self._last_connection_error, self._last_connection_log = text, now

    def _connect(self):
        trace = diag.new_ref() if diag.active() else None
        if trace:
            diag.emit("app.lifecycle", root=trace, stage="connect", status="started")
        try:
            candidate = self.backend_factory()
            self.backend = candidate
            self.service.bind(candidate)
            candidate.start(self._emit)
            self._connection_ready = True
            self._last_connection_error = ""
            logger.info("微信已连接，PID=%s；收发范围：%s", candidate.pid,
                        getattr(candidate, "scope", "文本"))
            self.sync_wechat_directory()
        except Exception as error:
            self._connection_ready = False
            self._log_connection_error(error)
            self._disconnect()
        if trace:
            diag.emit("app.lifecycle", root=trace, stage="connect",
                      status="connected" if self._connection_ready else "failed")
        if self._connection_ready:
            # 公告失败不影响微信连接；本次运行只继续尚未成功的公告。
            self._send_startup_messages()

    def sync_wechat_directory(self, room=None):
        if not self._connection_ready or self.backend is None or self.members is None:
            return {"members": 0, "names": 0}
        reader = getattr(self.backend, "read_room_directory", None)
        if not callable(reader):
            return {"members": 0, "names": 0}
        rooms = [room] if room else sorted(self.members.groups)
        total_members, total_names = 0, 0
        for target_room in rooms:
            try:
                members, names = reader(target_room)
                if members or names:
                    self.members.sync_room_directory(target_room, members, names)
                    total_members += len(members)
                    total_names += len(names)
            except Exception:
                logger.warning("同步群成员缓存暂缓：room=%s", target_room)
        return {"members": total_members, "names": total_names}

    def _emit(self, message):
        """后端回调入口；处理顺序见 ``app/ingress.py``。"""
        return MessageIngress(self).submit(message)

    def _disconnect(self):
        self._connection_ready = False
        self._voice_recognition = (0, "")
        traced = diag.active() and self.backend is not None
        try:
            self.last_cleanup = self.service.close()
            self.backend = None
            if traced:
                diag.emit("app.lifecycle", stage="disconnect", status="closed")
            return True
        except Exception as error:
            # 清理忙时保留实例，只重试清理，不覆盖 DLL、不再次注入。
            if traced:
                diag.emit("app.lifecycle", stage="disconnect", status="failed")
            self._log_connection_error(error)
            return False

    def _send_startup_messages(self):
        """首次连上后处理启动公告；没有待发公告时补一句问候。"""
        if self._startup_messages_attempted:
            return
        self._startup_messages_attempted = True
        # Local operator may explicitly request one silent maintenance restart.
        # Consume only after a successful connection; never suppress subsequent normal starts.
        once = (self.store.path.parent if hasattr(self, "store") else self.root) / ".runtime" / "silent_start.once"
        try:
            once.replace(once.with_suffix(".consumed"))
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning("一次性静默启动标记无法归档；本次仍跳过群公告和问候")
            return
        else:
            logger.info("本次为静默维护重启，已跳过启动公告和问候")
            return
        send_startup_messages(self.startup_notice, self.startup_greeting)

    def execute(self, command):
        """控制台命令入口；解析与执行见 ``app/console.py``。"""
        return self.console.execute(command)

    def _features_changed(self, features):
        if "media.asr" in features:
            self._voice_recognition = (0, "")
            if self._connection_ready:
                self.commands.put("reconnect")
        if not features.intersection({"memory.learning", "timers.hourly"}):
            return
        with self._background_lock:
            data = self.store.load()
            self.config.update(memory=data["memory"], hourly_chat=data["hourly_chat"])
            self.memory_options, self.hourly_options = feature_options(self.config)
            # 管理器在通知前已经卸载了旧实例。仅撤掉宿主给入站和维护命令用的引用。
            if "memory.learning" in features:
                self.memory_worker = None
            if "timers.hourly" in features:
                self.hourly_scheduler = None
            self._start_background()

    def _service_rooms(self, feature):
        allowed = self.config.get("chat_allowlist") or self.members.groups
        return {room for room in self.members.groups.intersection(allowed)
                if "ajie_version" not in self.config or self.plugins.has_feature(feature, room=room)}

    def _activate(self, feature, rooms, **settings):
        with self.plugins.borrow_service(feature, min(rooms)) as provider:
            if provider is None:
                raise ValueError(f"未找到后台服务：{feature}")
            return provider.activate(rooms, **settings)

    def _start_background(self):
        if self.stop_event.is_set():
            return
        if not (self.memory_options["enabled"] or self.hourly_options["enabled"]):
            return
        if self.members is None or not self.members.history_enabled or self.members.daily_clear:
            raise ValueError("长期记忆和定时聊天需要成员记录，history_enabled=true、daily_clear=false")
        managed = "ajie_version" in self.config
        if not managed:
            from ..integrations.llm import LLMClient
        path = self.store.path.parent / self.config.get("llm_config_file", "llm_config.json")
        memory_rooms = self._service_rooms("memory.learning")
        hourly_rooms = self._service_rooms("timers.hourly")
        if self.memory_options["enabled"] and not self.memory_worker and memory_rooms:
            options = {key: self.memory_options[key] for key in (
                "batch_size", "flush_seconds", "persona_refresh_hours", "persona_days")}
            if managed:
                self.memory_worker = self._activate("memory.learning", memory_rooms, model_file=path,
                                                    jev=self._jev_client(), options=options)
            else:
                from ..memory.worker import MemoryWorker
                self.memory_worker = MemoryWorker(self.knowledge, LLMClient.learning_from_file(path),
                                                  display_timezone=self.display_timezone, jev=self._jev_client(), **options)
                self.memory_worker.enabled_rooms = memory_rooms
                self.memory_worker.start()
        if self.hourly_options["enabled"] and not self.hourly_scheduler and hourly_rooms:
            options = {key: value for key, value in self.hourly_options.items() if key != "enabled"}
            dependencies = dict(jev=self._jev_client(), ready=lambda: self._connection_ready,
                                stale_minutes=lambda: self.hourly_options["stale_candidate_minutes"])
            if managed:
                self.hourly_scheduler = self._activate("timers.hourly", hourly_rooms, service=self.service,
                                                       options=options, **dependencies)
            else:
                from ..memory.hourly import HourlyScheduler
                self.hourly_scheduler = HourlyScheduler(self.knowledge, self.service, LLMClient.from_file(path),
                                                         allowlist=hourly_rooms, **dependencies, **options)
                self.hourly_scheduler.start()

    def _jev_client(self):
        """人格补充的安全筛查客户端；配置缺失时关闭归纳，只记错误类型，不回显密钥。"""
        if not self.memory_options.get("persona_refresh_hours"):
            return None
        from ..integrations.jev import JevClient
        try:
            return JevClient.from_file(self.store.path.parent / self.config.get("llm_config_file", "llm_config.json"))
        except Exception as error:
            logger.warning("人格补充已关闭：Jev 配置不可用 error=%s", type(error).__name__)
            return None

    def update_feature(self, section, changes):
        if hasattr(self, "settings_changed"):
            return self.settings_changed(section, changes)
        with self._background_lock:
            if self.stop_event.is_set():
                raise ValueError("机器人正在退出，未修改后台设置")
            candidate = dict(self.config)
            candidate[section] = {**candidate.get(section, {}), **changes}
            self.store.validate(candidate)
            memory, hourly = feature_options(candidate)
            display_timezone = candidate.get("display_timezone", "Asia/Shanghai")
            if memory["enabled"] or hourly["enabled"]:
                if not self.members or not self.members.history_enabled or self.members.daily_clear:
                    raise ValueError("后台功能需要持久化的群聊记录")
                from ..integrations.llm import LLMClient
                path = self.store.path.parent / candidate.get("llm_config_file", "llm_config.json")
                LLMClient.from_file(path)
                if memory["enabled"]:
                    LLMClient.learning_from_file(path)
            if section == "memory" and self.memory_worker:
                self.memory_worker.close()
                self.memory_worker = None
            if section == "hourly_chat" and self.hourly_scheduler:
                self.hourly_scheduler.close()
                self.hourly_scheduler = None
            self.config = self.store.update_section(section, changes)
            if self.knowledge:
                self.display_timezone = display_timezone
                self.knowledge.display_timezone = self.display_timezone
                self.maintenance.display_timezone = self.display_timezone
            self.memory_options, self.hourly_options = feature_options(self.config)
            self._start_background()

    def run(self, *, seconds=0):
        traced = diag.active()
        run_trace = diag.new_ref() if traced else None
        if run_trace:
            diag.emit("app.lifecycle", root=run_trace, stage="runtime", status="started")
        started = time.monotonic()
        next_connect = 0
        next_rollover = 0
        try:
            startup_services(self)
            if run_trace:
                diag.request_scope_refresh()
            if "ajie_version" not in self.config:
                self._start_background()
            self.plugins.reload()
            if self.maintenance_router:
                self.maintenance_router.start()
            if self.config.get("console", True):
                threading.Thread(target=self.console.read_stdin, name="BotConsole", daemon=True).start()
            self.ready_event.set()
            logger.info("机器人已启动")
            if run_trace:
                diag.emit("app.lifecycle", root=run_trace, stage="runtime", status="framework_ready")
            while not self.stop_event.is_set():
                now = time.monotonic()
                if self.members is not None and now >= next_rollover:
                    self.members.rollover()
                    next_rollover = now + 0.5
                if seconds and now - started >= seconds:
                    break
                while True:
                    try:
                        command = self.commands.get_nowait()
                    except queue.Empty:
                        break
                    try:
                        self.execute(command)
                    except Exception:
                        logger.exception("控制台命令执行失败")
                if self.stop_event.is_set():
                    break
                if self._connection_ready and self.backend.last_error:
                    self._log_connection_error(self.backend.last_error)
                    self._disconnect()
                    next_connect = now + self.config.get("reconnect_seconds", 5)
                elif not self._connection_ready and now >= next_connect:
                    if self.backend is None or self._disconnect():
                        self._connect()
                    next_connect = time.monotonic() + self.config.get("reconnect_seconds", 5)
                self.stop_event.wait(0.1)
        except KeyboardInterrupt:
            logger.info("收到退出指令")
        except BaseException:
            if run_trace:
                diag.emit("app.lifecycle", root=run_trace, stage="runtime", status="failed")
            raise
        finally:
            self.stop()
            if run_trace:
                diag.emit("app.lifecycle", root=run_trace, stage="runtime", status="closed")

    def stop(self):
        previous_interrupt = None
        if threading.current_thread() is threading.main_thread():
            previous_interrupt = signal.signal(signal.SIGINT, lambda *_: logger.warning("正在清理退出，请等待，不要关闭窗口"))
        try:
            release(self)
        finally:
            if previous_interrupt is not None:
                signal.signal(signal.SIGINT, previous_interrupt)
