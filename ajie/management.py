"""桌面程序和本机网页共用管理接口。"""
from __future__ import annotations

import sqlite3
import time

from wxbot_framework.app.control import RuntimeControl
from wxbot_framework.conversation.dialogue import CHAT_STYLE_PROMPT, CONVERSATION_GUIDE
from wxbot_framework.conversation.personality import PersonalityLLM, PersonalityState
from wxbot_framework.diagnostics.dashboard import overview, task_detail
from wxbot_framework.integrations.llm import LLMClient, LLMError
from wxbot_framework.storage.diagnostic_sqlite import diagnostic_reader
from . import VERSION, assets, community, extensions, notices, reply_trace, transfer
from .model_setup import discover_models, model_problem
from .fields import FIELDS
from .logbook import Logbook
from .runtime import Runtime
from .settings import Conflict, Settings, checked_persona, public_settings, groups_view, require_model

THEMES = ("system", "light", "dark")
GUIDE = ("welcome", "profile", "model", "chat", "wechat", "ready", "home")
LIVE_VIEWS = ("status", "home", "tasks", "logs", "rooms", "memory", "plugins", "backups", "media")
EVENTS = {
    "start": "启动机器人", "stop": "停止机器人", "restart": "重启机器人", "reconnect": "重连微信",
    "save": "更新设置", "plugin": "变更插件", "install": "安装本地插件", "chat": "本机试聊",
    "test_model": "测试模型", "avatar": "更新头像", "backup": "备份实例", "restore": "恢复备份",
    "change_member_voice": "更新成员固定语音",
    "learn": "请求后台学习", "person": "维护人物", "cancel": "取消任务",
    "forget_memory": "停用记忆", "edit_memory": "修订记忆", "persona_import": "导入人格",
    "preview_room_persona": "试生成群人格",
    "restore_memory": "恢复记忆", "change_room_persona": "更新群人格", "change_room_voice": "更新群音色",
    "trace_mark": "标注回复", "trace_export": "导出单条诊断", "trace_observe": "更新微信收件记录",
    "trace_replay": "隔离回放", "change_preset": "管理人格预设", "persona_export": "导出人格", "export_diagnostics": "导出诊断包",
}


class Management:
    def __init__(self, directory, **runtime_options):
        self.store = Settings(directory)
        self.directory = self.store.path.parent
        self.theme_file = self.directory / "theme.txt"
        self.theme = self.theme_file.read_text(encoding="utf-8").strip() if self.theme_file.exists() else "system"
        if self.theme not in THEMES:
            self.theme = "system"
        self.guide_file = self.directory / "guide.txt"
        self.guide = self.guide_file.read_text(encoding="utf-8").strip() if self.guide_file.exists() else ""
        self.runtime = Runtime(self.store, **runtime_options)
        data = self.store.load()
        self.log = Logbook(self.directory, data["logs"]["retention_days"], data["log_level"])
        self.store.settings_written = self.log.settings_written
        self.log.write(f"管理台已就绪 · {VERSION}")
        self._last_connection = False
        self._trial_target = None
        self._source = self._activity = self._last_log = None
        self._profile = self._plugin_version = self._log_version = 0

    def close(self):
        self.runtime.stop()
        self.log.write("管理台已关闭")

    def _learning(self, data, groups):
        worker = self.runtime.app.memory_worker if self.runtime.running else None
        if self.store.database.is_file() and data.get("wechat_account"):
            try:
                with diagnostic_reader(self.store.database) as db:
                    result = community.learning_status(db, data, worker)
                    for group in groups:
                        n, = db.execute("SELECT count(*) FROM room_members WHERE account=? AND room=?",
                                        (data["wechat_account"], group["id"])).fetchone()
                        group["members"] = max(n, group["members"])
                    return result
            except sqlite3.Error:
                result = community.learning_status(None, data, worker)
                result["error"] = "暂时读取不到学习进度"
                return result
        return community.learning_status(None, data, worker)

    def _display_source(self):
        avatar = self.directory / "avatar.png"
        local = self.directory / "local_plugins"
        return (self.store.path.stat().st_mtime_ns, avatar.stat().st_mtime_ns if avatar.is_file() else None,
                local.stat().st_mtime_ns if local.is_dir() else None, self.runtime.running, self.runtime.started_at)

    def state(self, view=None, *, profile="", plugin_version="", log_version=""):
        if view is not None and view not in LIVE_VIEWS:
            raise ValueError("未知的状态视图")
        rt = self.runtime
        with rt.lock:
            source = self._display_source()
            if view is None or source != self._source:
                self._display_config = self.store.load()
                if source != self._source:
                    self._source = source
                    self._profile += 1
            data = self._display_config
            full = view is None or profile != str(self._profile)
            if self._last_connection != rt.connected:
                self._last_connection = rt.connected
                self.log.write("微信已连接" if rt.connected else "微信连接已断开")
            error = rt.error
            if rt.running and rt.app._last_connection_error and not rt.connected:
                error = "等待微信连接，请检查客户端版本与账号。程序会按设定间隔重试。"
            result = dict(profile=self._profile, revision=data["revision"], running=rt.running, connected=rt.connected,
                          started_at=rt.started_at, error=error, theme=self.theme, restart_required=rt.restart_required,
                          cleanup_pending=rt.cleanup_pending)
            if full:
                configured = bool(data.get("wechat_account") or data["llm"].get("api_key"))
                result.update(version=VERSION, chat_scope=self._trial_scope(data), configured=configured,
                              guide=self.guide if self.guide in GUIDE else "home" if configured else "welcome",
                              mode="offline" if rt.backend_factory else "wechat", account=data.get("wechat_account", ""),
                              avatar=assets.avatar(self.directory), data_dir=str(self.directory),
                              config=public_settings(data), fields=list(FIELDS.values()),
                              presets=data.get("persona_presets", {}))
            activity, counts = rt.plugins.activity() if rt.running else (None, {})
            if activity != self._activity:
                self._activity = activity
                self._plugin_version += 1
            result["plugin_version"] = self._plugin_version
            if full or plugin_version != str(self._plugin_version):
                result["plugins"] = extensions.present_plugins(rt.plugins)
            elif view == "plugins" and counts:
                result["plugin_counts"] = counts
            if full or view in ("home", "tasks"):
                result["metrics"], result["tasks"] = overview(self.store, data, extensions.cancellable_tasks(rt))
            if full or view in ("rooms", "memory"):
                result["groups"] = groups_view(data)
                result["learning"] = self._learning(data, result["groups"])
            if full or view == "media":
                result["transcription"] = rt.voice_recognition_status()
            if full or view == "logs":
                logs = self.log.tail()
                latest = logs[0] if logs else None
                if latest is not self._last_log:
                    self._last_log = latest
                    self._log_version += 1
                result["log_version"] = self._log_version
                if full or log_version != str(self._log_version):
                    result["logs"] = logs
            if full or view == "backups":
                result["backups"] = transfer.read_backups(self.directory)
            return result

    def _trial_scope(self, data):
        llm = data["llm"]
        target = (data.get("wechat_account"), llm.get("base_url"), llm.get("model"), llm.get("api_key"))
        if self._trial_target != target:
            self._trial_target = target
            self._trial_revision = data["revision"]
        return self._trial_revision

    def _model(self, body):
        text, history = body.get("text"), body.get("history", [])
        trial = body["action"] == "chat"
        if trial and (not isinstance(text, str) or not text.strip() or len(text) > 12000):
            raise ValueError("请输入 1 到 12000 字的试聊内容")
        if not isinstance(history, list) or len(history) > 100 or any(
                not isinstance(m, dict) or m.get("role") not in ("assistant", "user") or
                not isinstance(m.get("content"), str) for m in history):
            raise ValueError("试聊上下文格式不正确或过长")
        with self.runtime.lock:
            data = self.store.load()
            require_model(data)
            if trial and (history or "scope" in body) and body.get("scope") != self._trial_scope(data):
                raise Conflict("试聊账号或模型接口已变更，请刷新后重新开始试聊")
            client = LLMClient.from_file(self.store.path)
        if trial:
            persona = checked_persona(body["persona"]) if "persona" in body else data["persona"]
        start = time.perf_counter()
        try:
            if trial:
                state = PersonalityState("preview", **persona)
                author = PersonalityLLM(client, state, current=lambda: True, for_reply=True)
                reply = author.complete_text(CHAT_STYLE_PROMPT + CONVERSATION_GUIDE, text, history=history[-30:])
            else:
                reply = client.complete_text("连接检查，只需答一个词。", "请答正常。", max_tokens=128)
            if not reply or not reply.strip():
                raise ValueError("接口已响应，但没有返回正文")
        except LLMError as problem:
            raise ValueError(model_problem(problem)) from None
        result = {"model": client.model, "latency_ms": round((time.perf_counter() - start) * 1000)}
        if trial:
            result["reply"] = reply
        else:
            result["message"] = "模型已返回正文"
        return result

    def _find_task(self, ident):
        data = self.store.load()
        metrics, tasks = overview(self.store, data, extensions.cancellable_tasks(self.runtime))
        if metrics["notice"]:
            raise ValueError(metrics["notice"])
        for item in tasks:
            if item["id"] == ident:
                return task_detail(self.store, data, item)
        raise ValueError("当前群没有这条可查看的任务")

    def _export(self):
        state = self.state()
        data, tasks = self.store.load(), []
        for item in state["tasks"]:
            task = {k: v for k, v in item.items() if k != "room"}
            try:
                details = task_detail(self.store, data, item)
                task.update(events=details["events"], truncated=details["truncated"])
            except ValueError:
                task.update(events=[], truncated=True)
            tasks.append(task)
        return self.log.export(state, tasks)

    def action(self, body):
        if not isinstance(body, dict) or not isinstance(body.get("action"), str):
            raise ValueError("请选择操作")
        action = body["action"]
        try:
            result = self._dispatch(action, body)
        except Exception as exc:
            if action in EVENTS:
                self.log.write(f"{EVENTS[action]}失败（{type(exc).__name__}）", "ERROR")
            raise
        if action in EVENTS:
            self.log.write(EVENTS[action] + ("预览完成" if body.get("preview") else "完成"))
        return result

    def _dispatch(self, action, body):
        rt = self.runtime
        if action == "notice_credits":
            return notices.credits(self.store)
        if action == "notices":
            with rt.lock:
                return notices.overview(self.store, self.store.load())
        if action == "discover_models":
            return discover_models(self.store)
        if action == "inspect_accounts":
            if rt.backend_factory:
                return {"accounts": [], "message": "离线模式不连接微信。可以手动填写测试账号。"}
            from .wechat_setup import inspect_accounts
            return inspect_accounts()
        if action == "guide":
            step = body.get("step")
            if step not in GUIDE:
                raise ValueError("请选择引导中的一页")
            with rt.lock:
                temp = self.guide_file.with_suffix(".tmp")
                temp.write_text(step, encoding="utf8")
                temp.replace(self.guide_file)
                self.guide = step
            return {"guide": step}
        if action == "theme":
            theme = body.get("theme")
            if theme not in THEMES:
                raise ValueError("请选择跟随系统、浅色或深色")
            with rt.lock:
                temp = self.theme_file.with_suffix(".tmp")
                temp.write_text(theme, encoding="utf-8")
                temp.replace(self.theme_file)
                self.theme = theme
            return {"theme": theme}
        if action in ("chat", "test_model"):
            return self._model(body)
        if action in ("start", "stop", "restart", "reconnect"):
            getattr(rt, action)()
            return {"message": {"start": "已启动，正在连接微信", "stop": "机器人已停止",
                                "restart": "机器人已重新启动", "reconnect": "已请求重连"}[action]}
        if action == "settings_history":
            return {"records": self.log.settings_history()}
        if action == "save":
            saved = rt.save(body.get("revision"), body.get("changes", {}), body.get("groups"))
            self.log.configure(saved)
            return {"message": "已保存，部分设置需要重启" if rt.restart_required else "设置已保存",
                    "revision": saved["revision"]}
        if action in ("plugin", "install"):
            with rt.lock:
                result = extensions.operate(rt, action, body)
                self._source = None
                return result
        if action == "preview_room_persona":
            return community.preview_room_persona(rt, body)
        if action in ("people", "person", "change_member_voice", "memories", "memory_detail", "edit_memory", "forget_memory",
                      "restore_memory", "room_persona", "change_room_persona", "room_voice", "change_room_voice"):
            return community.operate(rt, action, body)
        if action == "learn":
            if not rt.running or not RuntimeControl(rt.app).request_learning_now():
                raise ValueError("请先启动机器人并启用后台学习")
            return {"message": "已请求处理积压，完成后会更新各群进度"}
        if action in reply_trace.ACTIONS:
            return reply_trace.operate(rt, action, body)
        if action == "task":
            return self._find_task(body.get("id"))
        if action == "cancel":
            ident = body.get("id")
            provider = extensions.cancellable_tasks(rt).get(ident)
            if not provider or not provider.cancel_task(ident):
                raise ValueError("这条任务已经结束或已进入交付阶段")
            return {"message": "已取消这条回复"}
        if action == "voice_choices":
            return {"choices": community.voice_choices(self.store.load(), self.directory)}
        if action == "media":
            return assets.media(self.store.load(), self.directory)
        if action == "avatar":
            with rt.lock:
                assets.set_avatar(self.directory, body.get("data"))
            return {"message": "已更新本机管理台头像"}
        if action == "persona_export":
            return {"persona": self.store.load()["persona"]}
        if action == "change_preset":
            with rt.lock:
                revision = self.store.change_preset(body.get("revision"), body.get("op"), body.get("label"),
                                                    body.get("persona"))
            return {"revision": revision}
        if action == "persona_import":
            persona = checked_persona(body.get("persona"))
            if body.get("preview"):
                return {"persona": persona}
            rt.save(body.get("revision"), {f"persona.{k}": v for k, v in persona.items()})
            return {"message": "已导入人格设置"}
        if action == "export_diagnostics":
            return self._export()
        if action == "backup":
            with rt.lock:
                info = transfer.backup(self.store)
            return {"id": info["id"], "message": "已创建本机备份"}
        if action == "restore":
            with rt.lock:
                rt.ensure_stopped()
                result = transfer.restore(self.store, body.get("id"))
                self.log.configure(self.store.load())
                return result
        raise ValueError("此操作不可用")
