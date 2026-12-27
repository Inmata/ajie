"""桌面宿主掌管一个账号。停机时管理台仅检查清单，不运行任何插件。"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import logging
import os
from pathlib import Path
import threading

from wxbot_framework import diagnostics as diag
from wxbot_framework.app.bootstrap import open_knowledge
from wxbot_framework.app.checks import check_runtime, check_plugins
from wxbot_framework.app.runtime import BotApplication
from wxbot_framework.feature_config import feature_options
from wxbot_framework.integrations.media_resources import media_paths
from wxbot_framework.integrations.voice_asr import has_model_files
from wxbot_framework.integrations.wechat import TEXT_CAPABILITIES, image_rooms
from wxbot_framework.locking import InstanceLock
from wxbot_framework.messaging.pacing import TextSendDelay
from wxbot_framework.plugin_engine.manager import PluginManager
from . import VERSION
from .fields import FIELDS
from .settings import BACKGROUND, read_field, require_account, require_model

ROOT = Path(__file__).resolve().parents[1]
LOG = logging.getLogger("Ajie")
MEDIA_PROVIDERS = {"media.asr": "media.asr", "media.songs": "media.song", "media.voice": "media.voice",
                   "media.images": "tools.image"}


def offline_plugins(store, root=ROOT):
    return PluginManager(root / "plugins", store, None, TEXT_CAPABILITIES, dormant=True)


class Runtime:
    def __init__(self, store, *, root=ROOT, backend_factory=None):
        self.root, self.store = Path(root), store
        self.backend_factory = backend_factory
        self.app = self.thread = self.started_at = None
        self.error = ""
        self.restart_required = False
        self.lock = threading.RLock()
        self.cleanup_pending = False
        self._account_lock = None

    @property
    def running(self):
        return self.thread is not None and self.thread.is_alive()

    @property
    def connected(self):
        return bool(self.running and self.app._connection_ready)

    def voice_recognition_status(self):
        with self.lock:
            if not self.running:
                return {"state": "stopped", "rooms": 0, "failure": ""}
            config = self.plugins.config
            if not config.get("plugins", {}).get("voice_recognition", {}).get("enabled"):
                return {"state": "disabled", "rooms": 0, "failure": ""}
            rooms, failure = self.app.transcription
            if self.connected and (rooms or failure):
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

    @property
    def plugins(self):
        if self.running:
            return self.app.plugins
        return offline_plugins(self.store, self.root)

    def start(self):
        with self.lock:
            if self.running:
                raise ValueError("机器人已在运行")
            if self.cleanup_pending:
                raise RuntimeError("上次退出尚未清理完成，请先重试停止")
            data = self.store.load()
            require_account(data)
            if data["plugins"]["mention_chat"]["enabled"]:
                require_model(data)
            app = BotApplication(self.root, self.store, backend_factory=self.backend_factory,
                                 settings_changed=self._save_feature)
            try:
                check_runtime(app, self.store, data)
                check_plugins(app, self.store, data, app.plugins.discover())
                if self.backend_factory is None:
                    locks = Path(os.environ["LOCALAPPDATA"]) / "Ajie" / "locks"
                    self._account_lock = InstanceLock(locks / ("user-" + data["wechat_account"] + ".lock"),
                                                      "这个微信账号已在另一个实例运行").acquire()
            except Exception:
                app.members.close()
                raise
            self.app = app
            self.restart_required = False
            self.started_at = datetime.now().astimezone().isoformat(timespec="seconds")
            self.error = ""
            logging.getLogger().setLevel(data["log_level"])
            self.thread = threading.Thread(target=self._run, name="AjieRuntime", daemon=True)
            self.thread.start()
            if not app.ready_event.wait(30):
                app.stop_event.set()
                raise RuntimeError("启动等待超时，正在停止机器人，请查看本机日志")
            if self.error:
                raise RuntimeError(self.error)

    def _run(self):
        app = self.app
        logs = app.config["logs"]
        try:
            trace_options = None
            if logs["trace"] and app.members.history_enabled and not app.members.daily_clear:
                trace_options = dict(directory=self.store.path.parent / ".runtime" / "local-trace",
                                     build=VERSION, policy_file=self.store.path, capture_scene=logs.get("capture_scene", False),
                                     max_bytes=read_field(app.config, "logs.trace_budget_mib") * 1024**2,
                                     retention_seconds=logs["retention_days"] * 86400)
            app.run(trace_options=trace_options)
        except Exception as problem:
            self.error = f"机器人运行异常（{type(problem).__name__}），请查看本机任务记录"
            self.cleanup_pending = not app.members.database.closed
            if self.cleanup_pending:
                self.error = "上次停止还没完成，微信连接或后台任务仍在退出。请稍后点「重试停止」。"
            LOG.error(self.error)
        finally:
            # stop 统一限制界面等待时间。最后一批记录落盘前仍由此线程持有账号。
            diag.uninstall(timeout=None)
            if not self.cleanup_pending:
                self._release_account()
            self.started_at = None
            app.ready_event.set()

    def _release_account(self):
        if self._account_lock:
            self._account_lock.close()
            self._account_lock = None

    def stop(self):
        with self.lock:
            if self.running:
                self.app.stop_event.set()
                self.thread.join(timeout=30)
                if self.running:
                    raise RuntimeError("正在等待任务收尾，请稍后重试停止")
            if self.cleanup_pending:
                self.app.stop()
                self.error = ""
                self.cleanup_pending = False
                self._release_account()
            self.restart_required = False
            self.app = self.thread = None
            self.started_at = None

    def restart(self):
        with self.lock:
            self.stop()
            self.start()

    def reconnect(self):
        if not self.running:
            raise ValueError("请先启动机器人")
        self.app.reconnect_event.set()

    def ensure_stopped(self):
        if self.running or self.cleanup_pending:
            raise ValueError("请先停止机器人，等待正在运行的任务结束")

    @contextmanager
    def knowledge(self, room, *, create=True):
        with self.lock:
            if self.running:
                if room not in self.app.members.groups:
                    raise ValueError("当前实例未启用这个群")
                yield self.app.knowledge
                return
            self.ensure_stopped()
            data = self.store.load()
            require_account(data)
            if room not in data["groups"]:
                raise ValueError("当前实例未启用这个群")
            # 首次浏览空群时不要建库。已有库会锁定实例账号，阻止纠正填错的微信 ID。
            if not create and not self.store.database.exists() and not any(data["groups"].values()):
                yield None
                return
            # 每日清空跟随机器人启动。持久记录仍需初始化聊天缓冲区供学习游标读取。
            members, knowledge = open_knowledge(data, self.store.path.parent, seed=False, rollover=not data["daily_clear"])
            try:
                yield knowledge
            finally:
                members.close()

    def _save_feature(self, section, changes):
        return self.save(self.store.load()["revision"], {f"{section}.{k}": v for k, v in changes.items()})

    def save(self, revision, changes, groups=None):
        with self.lock:
            if not self.running:
                return self.store.apply(revision, changes, groups)
            app = self.app
            # 管理命令与界面遵循相同的加锁次序。新设置不跨过进行中的插件调用。
            with app.plugins._changes, self.store._write_lock:
                old = self.store.load()
                data = self.store.prepare(revision, changes, groups)
                changed = {k for k in changes if read_field(data, k) != read_field(old, k)}
                scope_changed = data["groups"] != old["groups"] or image_rooms(data) != image_rooms(old)
                if scope_changed or any(FIELDS[key]["apply"] == "stop" for key in changed):
                    raise ValueError("更换账号、群收发范围或记录权限前，请先停止机器人")
                if not changed and data == old:
                    return old
                reloads = {"magpie" if k.startswith("llm.magpie_tools.") else k.partition(".")[0]
                           for k in changed if FIELDS[k]["apply"] == "reload"}
                restarted = {k for k in changed if FIELDS[k]["apply"] == "restart"}
                if "llm" in reloads and data["plugins"]["mention_chat"]["enabled"]:
                    require_model(data)
                for name, section in BACKGROUND.items():
                    if changed == {f"{section}.enabled"} and not data[section]["enabled"]:
                        result = app.plugins.disable(name)
                        if not result["ok"]:
                            raise ValueError(result["error"])
                        return self.store.load()
                targets = []
                specs = app.plugins.discover() if reloads else {}
                rows = app.plugins.status(specs=specs) if reloads else ()
                if reloads & {"llm", "magpie", "media"}:
                    media = {MEDIA_PROVIDERS[k] for k in changed if k in MEDIA_PROVIDERS}
                    services = reloads & {"llm", "magpie"}
                    if changed & {"llm.base_url", "llm.api_key"} or any(k.startswith("llm.jev.") for k in changed):
                        services.add("jev")
                    for row in rows:
                        name = row["name"]
                        spec = specs.get(name)
                        if not spec or not row["enabled"] or name in BACKGROUND:
                            continue
                        if not (media.intersection(spec.provides)
                                or services.intersection(spec.services | spec.optional_services)):
                            continue
                        targets.append(name)
                for name, section in BACKGROUND.items():
                    if section in reloads or ("llm" in reloads and data[section]["enabled"]):
                        targets.append(name)
                for row in rows:
                    if row["name"] in targets and row["busy"]:
                        raise ValueError(f"{row['name']} 正在处理任务，请稍后保存")
                saved = self.store.save(data)
                try:
                    self._refresh(saved, targets, specs)
                except Exception:
                    restored = self.store.save(old)
                    self._refresh(restored, [n for n in targets if n in BACKGROUND or n in app.plugins.records], specs)
                    raise
                if restarted:
                    self.restart_required = True
                return saved

    def _refresh(self, data, targets, specs):
        app = self.app
        app.members.persona = data["persona"]
        app.service.text_delay = TextSendDelay.from_config(data["text_send_delay"])
        logging.getLogger().setLevel(data["log_level"])
        for name in ("memory", "hourly_chat", "persona", "media", "text_send_delay", "llm", "log_level"):
            app.config[name] = data[name]
        for name in targets:
            row = app.plugins.reload(name, specs=specs)[0]
            if not row["ok"]:
                raise ValueError(row["error"] or f"{name} 重载失败")
        app.memory_options, app.hourly_options = feature_options(app.config)
