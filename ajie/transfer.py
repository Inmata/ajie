"""只在副本升级数据。旧配置和 SQLite 库均以只读方式打开。"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
from pathlib import Path
import json
import os
import re
import shutil
import sqlite3
import tempfile
import uuid

from wxbot_framework.app.bootstrap import open_knowledge
from wxbot_framework.config import ConfigStore
from wxbot_framework.integrations.llm import DEFAULT_BASE_URL, DEFAULT_MODEL
from wxbot_framework.diagnostics.reply_archive import clear_scopes
from wxbot_framework.settings_file import protect
from wxbot_framework.storage.diagnostic_sqlite import diagnostic_reader
from . import VERSION
from .settings import CONFIG, HISTORY_PLUGINS, Settings, defaults, read_field, update_groups

PORTABLE = (CONFIG, "avatar.png", "data", "local_plugins", "plugin_data", "resources")
DB_FILE = Path("data/chat.sqlite3")
BACKUP_NAME = re.compile(r"\d{8}-\d{6}-[0-9a-f]{8}\Z")
TABLES = ("messages", "people", "knowledge_entities", "knowledge_items", "knowledge_edits", "memory_cursors",
          "persona_versions", "room_personalities", "room_members", "outbound_attempts")
LEGACY_MEDIA = {"images": ("群友照片", "人物档案照"), "voice": ("voice-xuanshen", "本地音色"),
                "asr": ("voice-asr", "语音识别模型"), "songs": ("星瞳点歌库", "曲库")}


def read_json(path):
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} 需要是配置对象")
    return value


def counts(db):
    actual = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return {name: db.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in TABLES if name in actual}


def snapshot_database(source, dest, *, archived=False):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if archived:
        # 没有共享内存文件的停机副本即使以 mode=ro 打开也会在来源建立 WAL 辅助文件。
        shutil.copyfile(source, dest)
        wal = source.with_name(source.name + "-wal")
        if wal.is_file():
            shutil.copyfile(wal, dest.with_name(dest.name + "-wal"))
    with closing(sqlite3.connect(dest)) as output:
        if not archived:
            with diagnostic_reader(source) as original:
                original.backup(output, pages=256, sleep=0.02)
        output.execute("PRAGMA trusted_schema=OFF")
        if output.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("数据副本未通过完整性检查，已保留当前实例")
        return counts(output)


def verify_transfer_account(store, data):
    profile = store.load()
    current, incoming = profile.get("wechat_account"), data.get("wechat_account")
    if current and incoming and current != incoming:
        raise ValueError("来源和当前实例的微信账号不同，请为其他账号使用独立的数据目录")
    if current and not incoming:
        store.check_photo_transfer(profile["media"].get("images"), data.get("media", {}).get("images"))


def copy_payload(source, dest, *, archived=False):
    dest.mkdir(exist_ok=True, parents=True)
    for name in PORTABLE:
        path = source / name
        if not path.exists():
            continue
        if path.is_file():
            shutil.copy2(path, dest / name)
        else:
            def durable_files(directory, filenames):
                if Path(directory) == source / "plugin_data" / "voice_reply":
                    return ["cache"]
                if Path(directory) == source / "data":
                    return [n for n in filenames if n == "chat.sqlite3" or n.startswith("chat.sqlite3-")]
                return []
            shutil.copytree(path, dest / name, ignore=durable_files)
    if (source / DB_FILE).is_file():
        return snapshot_database(source / DB_FILE, dest / DB_FILE, archived=archived)
    return {}


def payload_size(stage):
    return sum(path.stat().st_size for path in stage.rglob("*") if path.is_file())


def read_backups(directory):
    folder = directory / "backups"
    result = []
    if folder.is_dir():
        for path in sorted(folder.iterdir(), reverse=True):
            if not BACKUP_NAME.fullmatch(path.name):
                continue
            try:
                info = read_json(path / "backup.json")
                result.append({"id": path.name, "time": info["time"], "size": info["size"]})
            except (OSError, KeyError, ValueError):
                continue
    return result


def backup(store, reason="manual"):
    root = store.path.parent
    now = datetime.now().astimezone()
    name = now.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
    base = root / "backups"
    base.mkdir(exist_ok=True)
    with store._write_lock, tempfile.TemporaryDirectory(dir=base, prefix=".backup-") as temporary:
        stage = Path(temporary) / name
        totals = copy_payload(root, stage)
        info = {"time": now.isoformat(timespec="seconds"), "size": payload_size(stage), "id": name,
                "version": VERSION, "reason": reason, "counts": totals}
        (stage / "backup.json").write_text(json.dumps(info, ensure_ascii=False), "utf8")
        stage.replace(base / name)
    return info


def preflight_copy(stage):
    store = Settings(stage)
    data = store.load()
    if data.get("wechat_account") and (data["groups"] or (stage / DB_FILE).is_file()):
        members, _ = open_knowledge(data, stage, seed=False, rollover=False)
        try:
            db = members.connection()
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("升级后的副本未通过完整性检查")
            return counts(db)
        finally:
            members.close()
    return {}


def activate(store, stage, *, reason, replace=PORTABLE):
    root = store.path.parent
    staged = Settings(stage)
    data = staged.load()
    # 任务日志留在目标机。旧备份中的预算可能比当前库的实际大小还小。
    minimum = store.minimum_trace_mib()
    if read_field(data, "logs.trace_budget_mib") < minimum:
        data["logs"]["trace_budget_mib"] = minimum
    installed_data = staged.save(data)
    original = store.load() if store.settings_written else None
    saved = backup(store, reason)
    # 切换时旧实例的每个目录先保留在同一卷内，任一步出错就原地还原。
    previous = stage.parent / "previous"
    previous.mkdir()
    moved, installed = [], []
    try:
        for name in replace:
            if (root / name).exists():
                (root / name).replace(previous / name)
                moved.append(name)
            if (stage / name).exists():
                (stage / name).replace(root / name)
                installed.append(name)
        clear_scopes(root / ".runtime" / "local-trace", keep=set())
    except (OSError, sqlite3.Error):
        for name in reversed(installed):
            (root / name).replace(stage / name)
        for name in reversed(moved):
            (previous / name).replace(root / name)
        raise
    if original is not None:
        store.settings_written(original, installed_data)
    return saved["id"]


def restore(store, ident):
    if not isinstance(ident, str) or not BACKUP_NAME.fullmatch(ident):
        raise ValueError("请从本机备份列表选择一份备份")
    root = store.path.parent
    source = root / "backups" / ident
    info = read_json(source / "backup.json")
    if info.get("id") != ident or not (source / CONFIG).is_file():
        raise ValueError("备份缺少配置或来源不符")
    with store._write_lock, tempfile.TemporaryDirectory(dir=root, prefix=".restore-") as temp:
        stage = Path(temp) / "incoming"
        verify_transfer_account(store, read_json(source / CONFIG))
        totals = copy_payload(source, stage, archived=True)
        if info["counts"] != totals:
            raise ValueError("库内记录数与备份时不符，已保留原数据")
        if info["size"] != payload_size(stage):
            raise ValueError("文件总大小与备份时不符，请检查备份是否完整，已保留原数据")
        if totals:
            preflight_copy(stage)
        rollback = activate(store, stage, reason="before_restore")
    return {"message": "已恢复。恢复前的数据已另行备份", "rollback": rollback}


def source_path(root, filename):
    path = (root / filename).resolve()
    if not path.is_relative_to(root):
        raise ValueError("资料位于旧目录之外，请使用包含这份资料的完整副本")
    return path


def find_media(source, configured=None):
    if configured is not None and not isinstance(configured, dict):
        raise ValueError("旧配置的媒体目录需要使用对象")
    paths = {}
    for kind, (folder, _) in LEGACY_MEDIA.items():
        value = (configured or {}).get(kind) or str(Path(".runtime") / folder)
        if not isinstance(value, str) or "\0" in value:
            continue
        path = Path(value)
        if not path.is_absolute():
            path = (source / path).resolve()
            if not path.is_relative_to(source):
                continue
        if path.is_dir() and (kind != "songs" or (path / "曲库.json").is_file()):
            paths[kind] = str(path)
    return paths


def previous_song_folder():
    folder = Path.home() / "Downloads" / "星瞳点歌库"
    return str(folder) if (folder / "曲库.json").is_file() else ""


def convert_legacy(root, song_folder):
    old = ConfigStore(root / "bot_config.json").load()
    members_path = source_path(root, old.get("members_config_file") or "members_config.json")
    members = read_json(members_path)
    llm = read_json(source_path(root, old.get("llm_config_file", "llm_config.json")))
    if old.get("backend", "native_text") != "native_text" or not old.get("wechat_account"):
        raise ValueError("请选择固定账号的群聊机器人配置目录")
    data = defaults()
    for key in ("wechat_account", "reconnect_seconds", "plugin_queue_size", "display_timezone", "log_level"):
        if key in old:
            data[key] = old[key]
    for key in ("history_enabled", "daily_clear", "owner_wxid", "groups"):
        if key in members:
            data[key] = members[key]
    allowed = set(old.get("chat_allowlist") or data["groups"])
    # 旧后端把显式空名单解释为不限，新实例始终受启用群范围约束。
    images = set(old.get("image_allowlist") or data["groups"])
    update_groups(data, [{"id": room, "enabled": room in allowed, "images": room in images}
                         for room in data["groups"]])
    for key in ("memory", "hourly_chat", "text_send_delay"):
        data[key].update(old.get(key, {}))
    data["memory"].pop("seed_file", None)
    maintenance = old.get("maintenance", {})
    if maintenance.get("default_room") in data["groups"]:
        data["maintenance"]["default_room"] = maintenance["default_room"]
    if llm.get("api_key"):
        llm.setdefault("base_url", DEFAULT_BASE_URL)
        llm.setdefault("model", DEFAULT_MODEL)
    for key in ("reasoning_effort", "chat_reasoning_effort"):
        data["llm"].pop(key, None)
    for key in ("chat_timeout_seconds", "chat_max_tokens", "detail_max_tokens"):
        if key not in llm:
            llm[key] = llm.get("timeout_seconds", 20) if key == "chat_timeout_seconds" else llm.get(
                "chat_max_tokens", llm.get("max_tokens", 512))
    for key, value in llm.items():
        if key in ("jev", "magpie_tools"):
            data["llm"][key].update(value)
        else:
            data["llm"][key] = value
    for section in (data["llm"], data["llm"]["jev"]):
        if section.get("api_key"):
            section["api_key"] = protect(section["api_key"])
    media = find_media(root, old.get("media"))
    if song_folder is not None:
        if "songs" in media or not song_folder or song_folder != previous_song_folder():
            raise ValueError("旧曲库的目录发生了变化，请重新预览后选择")
        media["songs"] = song_folder
    data["media"].update(media)
    removed = {"personality", "member_identity", "chat_records", "echo", "id_responder"}
    ignored = []
    for name, options in old.get("plugins", {}).items():
        if name in removed:
            continue
        if name not in data["plugins"] and name != "stickers":
            ignored.append(name)
            continue
        data["plugins"][name] = options
    features = data["plugins"]
    # 旧宿主默认加载已安装的插件，唯有主动发言要求明确开启。
    for name in ("mention_chat", "chat_summary", "knowledge", "stickers", "idiom_chain", "proactive_chat"):
        explicit = old.get("plugins", {}).get(name, {})
        features.setdefault(name, {})["enabled"] = explicit.get("enabled", name != "proactive_chat")
    use_tools = features["mention_chat"].get("tools", {}).pop("enabled", True)
    proactive = features["proactive_chat"]
    legacy_rooms = proactive.pop("rooms", [])
    if legacy_rooms:
        allowed = proactive.get("include_rooms") or legacy_rooms
        proactive["include_rooms"] = [room for room in legacy_rooms if room in allowed]
        if not proactive["include_rooms"]:
            proactive["enabled"] = False
    if data["history_enabled"]:
        for name in ("vision", "web_search", "image_generation", "cold_reply", "memory_recall", "voice_reply",
                     "song_request"):
            enabled = features["mention_chat"].get("enabled", True)
            if name in {"vision", "web_search"}:
                enabled = enabled and use_tools
            if name == "memory_recall":
                enabled = enabled or proactive["enabled"] or (data["hourly_chat"]["enabled"] and not data["daily_clear"])
            if name == "song_request":
                enabled = enabled and "songs" in media
            features[name] = {"enabled": enabled}
        features["voice_recognition"] = {"enabled": "asr" in media}
        repeat_keys = ("enabled", "include_rooms", "exclude_rooms", "quiet_seconds", "max_wait_seconds",
                       "start_hour", "end_hour", "mention_aliases")
        features["repeat"] = {key: proactive[key] for key in repeat_keys if key in proactive}
    else:
        for key in HISTORY_PLUGINS:
            features.setdefault(key, {})["enabled"] = False
    if not data["history_enabled"] or data["daily_clear"]:
        data["memory"]["enabled"] = data["hourly_chat"]["enabled"] = False
    database = source_path(root, members_path.parent / members.get("database_file", ".runtime/member_data.sqlite3"))
    notices = maintenance.get("announcements", [])
    reused = "、".join(label for kind, (_, label) in LEGACY_MEDIA.items() if kind in media)
    effort = data["llm"].get("chat_reasoning_effort") or data["llm"].get("reasoning_effort") or "默认"
    details = [f"微信账号　{data['wechat_account']}",
               f"启用 {len(data['groups'])} 个群，另有 {len(data['inactive_groups'])} 个停用群",
               f"对话模型　{data['llm']['model']}，推理档位 {effort}",
               "密钥由当前 Windows 账号保护",
               f"历史公告 {len(notices)} 条和启动问候不会重发",
               f"复用 {len(media)} 个本机媒体目录的路径" + (f"（{reused}）" if reused else "") + "，未复制外部模型和素材"]
    if media:
        details.append("迁移后仍从这些目录读取资源，请保留来源目录或在媒体资源中重新选定路径")
    missing = [label for kind, (_, label) in LEGACY_MEDIA.items() if kind not in media]
    if missing:
        details.append("未找到可迁移的" + "、".join(missing) + "，可在新实例中手动设置这些目录")
    if old.get("wechat_pid"):
        details.append("将按账号连接微信，原进程号仅在旧进程有效。如需指定，可在微信设置中重新选择")
    if not data["history_enabled"] and features["mention_chat"]["enabled"]:
        details.append("聊天记录已关闭。新版仍会回复单条艾特，启动前可在插件中心关闭艾特对话")
    if "image_allowlist" in old:
        details.append(f"已启用群中允许下载图片的群有 {len(images & data['groups'].keys())} 个，可在群与成员中调整")
    if ignored:
        details.append("以下额外插件需自行审查后安装 " + "、".join(ignored))
    return data, database, details


def migrate(store, source, preview, *, song_folder=None):
    if not isinstance(source, str) or not source.strip() or not Path(source).is_absolute():
        raise ValueError("请填写旧 helper 根目录的完整路径")
    if type(preview) is not bool:
        raise ValueError("请选择先预览或应用迁移")
    root, target = Path(source).resolve(), store.path.parent
    if target.is_relative_to(root) or root.is_relative_to(target):
        raise ValueError("新旧目录必须相互独立")
    data, db_path, details = convert_legacy(root, song_folder)
    for name, options in store.load()["plugins"].items():
        if name not in data["plugins"] and (target / "local_plugins" / name).is_dir():
            data["plugins"][name] = {**options, "enabled": False}
    store.validate(data)
    verify_transfer_account(store, data)
    details.append("导入前会自动备份。保留本机头像、自装插件与插件数据，自装插件需核对新群范围后重新启用。回复追踪的现场、收藏、待办与微信收件记录会被清除，无法通过备份找回。")
    with store._write_lock, tempfile.TemporaryDirectory(dir=target, prefix=".migrate-") as temp:
        stage = Path(temp) / "incoming"
        original = {}
        replace = [CONFIG, "resources"]
        if db_path.is_file():
            replace.append("data")
            # 活跃连接使用 SQLite 在线备份，完整保留已提交但还未写回主库的记录。
            live = (all(db_path.with_name(db_path.name + suffix).is_file() for suffix in ("-shm", "-wal"))
                    or db_path.with_name(db_path.name + "-journal").is_file())
            original = snapshot_database(db_path, stage / DB_FILE, archived=not live)
            if "messages" not in original:
                raise ValueError("未找到聊天表，当前数据库格式不匹配")
            details.append(f"聊天 {original['messages']} 条，人物及群档案 {original.get('knowledge_entities', 0)} 份，记忆 {original.get('knowledge_items', 0)} 条")
            if store.database.is_file():
                details.append("来源聊天库将替换当前实例的聊天、人物和记忆，两份记录不会合并。")
        else:
            details.append("未找到原聊天库，只导入配置和历史资料，保留当前实例的聊天、人物和记忆。")
        if preview:
            return {"message": "预览完成，原目录只读", "details": details,
                    "song_folder": "" if data["media"]["songs"] else previous_song_folder()}
        staged = Settings(stage)
        staged.save(data)
        totals = preflight_copy(stage) if original else {}
        for name, value in original.items():
            if name in {"messages", "knowledge_items", "knowledge_entities", "people", "memory_cursors"} and totals.get(name, 0) < value:
                raise ValueError(f"副本升级后的 {name} 记录数减少，已保留现有数据")
        # 保留旧配置的历史发布资料，避免将它们放回发送队列。
        resources = stage / "resources"
        resources.mkdir(exist_ok=True)
        old = read_json(root / "bot_config.json")
        notices = old.get("maintenance", {})
        (resources / "archived_notices.json").write_text(json.dumps(notices, ensure_ascii=False), encoding="utf-8")
        for key, file in ((old.get("memory", {}).get("seed_file"), "knowledge_seed.json"),
                          (notices.get("upgrade_file"), "applied_upgrade.json")):
            if key:
                resource = source_path(root, key)
                if resource.is_file():
                    shutil.copy2(resource, resources / file)
        rollback = activate(store, stage, reason="before_migration", replace=replace)
    return {"message": "迁移完成。请检查资料，机器人仍保持停止", "details": details,
            "rollback": rollback, "before": original, "after": totals}
