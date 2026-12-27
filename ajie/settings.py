"""配置中心。程序、机器人和管理台共用一个原子写入的本机配置。"""
from __future__ import annotations

from contextlib import nullcontext
from copy import deepcopy
import sqlite3
from pathlib import Path
import re
from urllib.parse import urlsplit
import uuid

from wxbot_framework.account import validate_account
from wxbot_framework.config import ConfigStore, HISTORY_PLUGINS
from wxbot_framework.feature_config import maintenance_options
from wxbot_framework.integrations.jev import JevClient
from wxbot_framework.integrations.llm import LLMClient
from wxbot_framework.integrations.magpie_tools import MagpieTools
from wxbot_framework.settings_file import protect
from .fields import FIELDS, PATHS, checked

CONFIG = "ajie.json"
BACKGROUND = {"memory_learning": "memory", "scheduled_chat": "hourly_chat"}
PRIVILEGED = ("llm.api_key", "llm.jev.api_key")
ROOM = re.compile(r"[0-9]+@chatroom\Z")
BASE_PLUGINS = {
    "mention_chat": {"enabled": True, "mention_aliases": []},
    "chat_summary": {"enabled": False},
    "idiom_chain": {"enabled": False},
    "knowledge": {"enabled": False},
    "proactive_chat": {"enabled": False},
}


class Conflict(ValueError):
    """另一个窗口或微信管理命令已经更新了设置。"""


def read_field(data, key):
    if key == "maintenance.announcements" and (single := data.get("maintenance", {}).get("announcement")):
        return [single]
    value = data
    for part in PATHS[key]:
        if part not in value or value[part] is None:
            if key.endswith("reasoning_effort"):
                return "默认"
            return FIELDS[key]["default"]
        value = value[part]
    return value


def assign(data, key, value):
    *parts, last = PATHS[key]
    section = data
    for part in parts:
        section = section.setdefault(part, {})
    if key == "maintenance.announcements":
        section.pop("announcement", None)
    if key in PRIVILEGED:
        if value == "":
            return
        value = protect(value)
    if (value is None or value == "默认" and key.endswith("reasoning_effort")
            or not value and key in {"llm.jev.base_url", "llm.jev.api_key", "llm.learning.model",
                                     "maintenance.default_room", "maintenance.startup_greeting", "memory.seed_file",
                                     "wechat.account", "wechat.owner", "wechat.pid"}):
        section.pop(last, None)
    else:
        section[last] = value


def defaults():
    data = {
        "ajie_version": 1, "backend": "native_text",
        "members_config_file": CONFIG, "llm_config_file": CONFIG, "database_file": "data/chat.sqlite3",
        "groups": {}, "group_names": {}, "inactive_groups": {}, "chat_allowlist": [],
        "plugins": deepcopy(BASE_PLUGINS),
    }
    for key, info in FIELDS.items():
        assign(data, key, deepcopy(info["default"]))
    return data


def groups_view(data):
    images = data.get("image_allowlist", data["group_names"])
    return [{"id": room, "name": data["group_names"].get(room) or room,
             "enabled": room in data["groups"], "images": room in images, "members": len(profiles)}
            for room, profiles in (data["groups"] | data["inactive_groups"]).items()]


def update_groups(data, groups):
    if not isinstance(groups, list):
        raise ValueError("需要提供群列表")
    current = data["groups"] | data["inactive_groups"]
    names, active, inactive, images = {}, {}, {}, []
    for item in groups:
        if not isinstance(item, dict) or type(item.get("enabled")) is not bool:
            raise ValueError("每个群需要明确启用或停用")
        room = item.get("id")
        if not isinstance(room, str) or not ROOM.fullmatch(room) or len(room) > 127:
            raise ValueError("群 ID 应为数字加 @chatroom")
        if room in names:
            raise ValueError("同一群不能重复添加")
        allow_images = item.get("images", room not in current or room in data.get("image_allowlist", current))
        if type(allow_images) is not bool:
            raise ValueError("请明确是否接收群图片")
        if allow_images:
            images.append(room)
        name = item.get("name", "")
        if not isinstance(name, str) or len(name.strip()) > 128:
            raise ValueError("群名称应为 128 字以内的文字")
        names[room] = name.strip() or room
        (active if item["enabled"] else inactive)[room] = current.get(room, [])
    data.update(group_names=names, groups=active, inactive_groups=inactive, chat_allowlist=list(active),
                image_allowlist=images)


def checked_persona(persona):
    if not isinstance(persona, dict) or set(persona) != {"name", "voice", "prompt"}:
        raise ValueError("人格包应包含名字、默认音色和人格设定")
    values = {key: checked("persona." + key, value) for key, value in persona.items()}
    if not values["name"] or len(values["name"]) > 64:
        raise ValueError("请填写 1 到 64 字的名字")
    if not values["voice"] or len(values["prompt"]) > 24000:
        raise ValueError("请填写默认音色，人格设定须在 24000 字以内")
    return values


def public_settings(data):
    return {k: (bool(read_field(data, k)) if k in PRIVILEGED else read_field(data, k)) for k in FIELDS}


def verify_revision(data, revision):
    if revision != data["revision"]:
        raise Conflict("设置已被其他操作更新，请刷新后再保存")


def validate_routes(data):
    llm = data["llm"]
    jev = llm["jev"]
    if bool(llm["learning"].get("model")) != bool(llm["learning"].get("reasoning_effort")):
        raise ValueError("学习模型和学习推理档位请一并设置，或一起沿用主模型")
    if jev.get("base_url") and not jev.get("api_key"):
        raise ValueError("自定义判断地址需要单独的密钥")
    # 允许先填写一个字段，保存时仍按客户端的实际规则校验已经提供的参数。
    check = {**llm, "model": llm.get("model") or "draft",
             "base_url": llm.get("base_url") or "http://127.0.0.1", "api_key": "draft"}
    LLMClient(check)
    JevClient({**jev, "api_key": "draft"}, fallback=check)
    MagpieTools(llm["magpie_tools"])


def require_model(data):
    llm = data["llm"]
    if not all(llm.get(k) for k in ("model", "base_url", "api_key")):
        raise ValueError("请先在模型设置里填写接口地址、模型和密钥")


def require_account(data):
    if not data.get("wechat_account"):
        raise ValueError("请填写机器人微信 ID")
    if not data["groups"]:
        raise ValueError("请至少启用一个群，当前没有允许收发的群")


class Settings(ConfigStore):
    settings_written = None

    def __init__(self, directory):
        directory = Path(directory).resolve()
        directory.mkdir(parents=True, exist_ok=True)
        super().__init__(directory / CONFIG)
        if not self.path.exists():
            self.save(defaults())

    def validate(self, data):
        super().validate(data)
        if data.get("ajie_version") != 1:
            raise ValueError("当前版本无法打开这份设置")
        if (data.get("database_file") != "data/chat.sqlite3" or data.get("members_config_file") != CONFIG
                or data.get("llm_config_file") != CONFIG or data.get("backend") != "native_text"):
            raise ValueError("数据文件必须属于当前实例")
        if data.get("owner_wxid"):
            if validate_account(data["owner_wxid"]) == data.get("wechat_account"):
                raise ValueError("维护者与机器人要用两个微信账号")
        checked_persona(data["persona"])
        if set(data["groups"]) != set(data["chat_allowlist"]):
            raise ValueError("启用群和微信收发列表不一致")
        management = maintenance_options(data)
        if management["default_room"] and management["default_room"] not in data["groups"]:
            raise ValueError("管理默认群必须是启用中的群")
        greeting = management["startup_greeting"]
        if greeting and greeting["room"] not in data["groups"]:
            raise ValueError("启动问候只能发到启用中的群")
        if any(item["room"] not in data["groups"] for item in management["announcements"]):
            raise ValueError("公告只能发到启用中的群")
        for path in data["media"].values():
            if path and not Path(path).is_absolute():
                raise ValueError("媒体目录请填写本机绝对路径")
        if "seed_file" in data["memory"]:
            seed = Path(data["memory"]["seed_file"])
            if seed.anchor or ".." in seed.parts or not seed.name:
                raise ValueError("本地知识种子文件请填写本实例数据目录内的相对路径")
        if (not data["history_enabled"] or data["daily_clear"]) and (
                data["memory"]["enabled"] or data["hourly_chat"]["enabled"]):
            raise ValueError("后台学习和定时聊天需要持久记录，请先关闭这两项或启用持久记录")
        validate_routes(data)
        return data

    def save(self, data):
        with self._write_lock:
            for plugin, section in BACKGROUND.items():
                data["plugins"].setdefault(plugin, {})["enabled"] = data[section]["enabled"]
            previous = self.load() if self.settings_written else None
            saved = super().save({**data, "revision": uuid.uuid4().hex})
            if previous is not None:
                self.settings_written(previous, saved)
            return saved

    def change_preset(self, revision, op, label, persona):
        if not isinstance(label, str) or not 1 <= len(label.strip()) <= 64:
            raise ValueError("请给预设取一个 1 到 64 字的名字")
        label = label.strip()
        with self._write_lock:
            data = self.load()
            verify_revision(data, revision)
            presets = data.setdefault("persona_presets", {})
            if op == "save":
                presets[label] = checked_persona(persona)
            elif op == "delete" and label in presets:
                del presets[label]
            else:
                raise ValueError("请选择已有的人格预设")
            return self.save(data)["revision"]

    def set_plugin_options(self, name, changes):
        if name not in BACKGROUND:
            return super().set_plugin_options(name, changes)
        with self._write_lock:
            data = self.load()
            if "enabled" in changes:
                data[BACKGROUND[name]]["enabled"] = changes["enabled"]
            data["plugins"].setdefault(name, {}).update(changes)
            return self.save(data)

    def check_photo_transfer(self, previous, incoming):
        # 档案照只按群和人物编号匹配，恢复备份也不会替换本机媒体目录。
        photos = self.path.parent / "media" / "images"
        if photos.is_dir() and any(photos.iterdir()):
            raise ValueError(f"本机仍有原账号的档案照，不能清空或更换微信账号。请先将 {photos} "
                             "移到实例目录外妥善保管，再重试")
        if previous and incoming and Path(previous) == Path(incoming):
            raise ValueError("不能沿用原账号的图片资料目录。请在媒体资源中清空或更换图片资料目录后再重试")

    def minimum_trace_mib(self):
        from wxbot_framework.diagnostics.recorder import DB
        from wxbot_framework.diagnostics.store import minimum_mib
        database = self.path.parent / ".runtime" / "local-trace" / DB
        return minimum_mib(database) if database.is_file() else 0

    def prepare(self, revision, changes, groups=None):
        data = self.load()
        verify_revision(data, revision)
        if not isinstance(changes, dict):
            raise ValueError("请提供修改项")
        old = public_settings(data)
        changes = {key: checked(key, value) for key, value in changes.items()}
        for key, value in changes.items():
            assign(data, key, value)
        updated = public_settings(data)
        if "logs.trace_budget_mib" in changes and updated["logs.trace_budget_mib"] < (needed := self.minimum_trace_mib()):
            raise ValueError(f"已有任务详情和回滚空间需要至少 {needed} MiB，请提高日志中的任务详情空间预算")
        if old["wechat.account"] and old["wechat.account"] != updated["wechat.account"]:
            if self.database.exists():
                raise ValueError("本实例已有该账号的数据，请为其他账号选择新的数据目录")
            self.check_photo_transfer(old["media.images"], updated["media.images"])
        # 判断接口可沿用主接口地址，同时保留独立密钥。按整批修改后的实际去向核对。
        for secret in PRIVILEGED:
            if not old[secret] or changes.get(secret, "") != "":
                continue
            address = secret.removesuffix("api_key") + "base_url"
            previous = urlsplit(old[address] or old["llm.base_url"])
            current = urlsplit(updated[address] or updated["llm.base_url"])
            if (previous.scheme, previous.netloc) != (current.scheme, current.netloc):
                key_name = "判断接口密钥" if ".jev." in secret else "主模型密钥"
                raise ValueError(f"切换接口地址前请同时更新或清除{key_name}")
        if groups is not None:
            update_groups(data, groups)
        if "members.history_enabled" in changes and not data["history_enabled"]:
            data["daily_clear"] = False
            for name in HISTORY_PLUGINS:
                data["plugins"].setdefault(name, {})["enabled"] = False
            for name in ("memory", "hourly_chat"):
                data[name]["enabled"] = False
        self.validate(data)
        return data

    @property
    def database(self):
        return self.path.parent / "data" / "chat.sqlite3"

    def apply(self, revision, changes, groups=None):
        with self._write_lock:
            previous = self.load()
            updated = self.prepare(revision, changes, groups)
            try:
                with self._retire_scenes(previous, updated):
                    return self.save(updated)
            except (BlockingIOError, TimeoutError, sqlite3.Error):
                raise ValueError("本机追踪记录正忙，暂时无法清理，请稍后再保存") from None

    def _retire_scenes(self, previous, updated):
        from wxbot_framework.diagnostics.dashboard import authorized_dashboard
        from wxbot_framework.diagnostics.reply_archive import FILE, retiring
        directory = self.path.parent / ".runtime" / "local-trace"
        if not (directory / FILE).is_file():
            return nullcontext()
        if (not updated["history_enabled"] or updated["daily_clear"] or not updated["logs"]["trace"]
                or previous.get("wechat_account") != updated.get("wechat_account")):
            return retiring(directory, keep=set())
        clear_text = previous["logs"].get("capture_scene") and not updated["logs"].get("capture_scene")
        if previous["groups"].keys() - updated["groups"].keys():
            if not self.database.is_file():
                return retiring(directory, keep=set())
            with authorized_dashboard(directory, self.path, updated) as (_, rooms, _):
                return retiring(directory, keep=set(rooms), clear_text=clear_text)
        return retiring(directory, clear_text=True) if clear_text else nullcontext()
