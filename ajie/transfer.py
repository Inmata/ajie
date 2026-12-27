"""本机备份与恢复。只在副本上预检和升级，替换前另存当前实例。"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
from pathlib import Path
import json
import re
import shutil
import sqlite3
import tempfile
import uuid

from wxbot_framework.app.bootstrap import open_knowledge
from wxbot_framework.diagnostics.reply_archive import clear_scopes
from wxbot_framework.storage.diagnostic_sqlite import diagnostic_reader
from . import VERSION
from .settings import CONFIG, Settings, read_field

PORTABLE = (CONFIG, "avatar.png", "data", "local_plugins", "plugin_data", "resources")
DB_FILE = Path("data/chat.sqlite3")
BACKUP_NAME = re.compile(r"\d{8}-\d{6}-[0-9a-f]{8}\Z")
TABLES = ("messages", "people", "knowledge_entities", "knowledge_items", "knowledge_edits", "memory_cursors",
          "persona_versions", "room_personalities", "room_members", "outbound_attempts")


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


def verify_backup_account(store, data):
    profile = store.load()
    current, incoming = profile.get("wechat_account"), data.get("wechat_account")
    if current and incoming and current != incoming:
        raise ValueError("备份和当前实例的微信账号不同，请为其他账号使用独立的数据目录")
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
        finally:
            members.close()


def activate(store, stage):
    root = store.path.parent
    staged = Settings(stage)
    data = staged.load()
    # 任务日志留在目标机。旧备份中的预算可能比当前库的实际大小还小。
    minimum = store.minimum_trace_mib()
    if read_field(data, "logs.trace_budget_mib") < minimum:
        data["logs"]["trace_budget_mib"] = minimum
    installed_data = staged.save(data)
    original = store.load() if store.settings_written else None
    saved = backup(store, "before_restore")
    # 切换时旧实例的每个目录先保留在同一卷内，任一步出错就原地还原。
    previous = stage.parent / "previous"
    previous.mkdir()
    moved, installed = [], []
    try:
        for name in PORTABLE:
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
        verify_backup_account(store, read_json(source / CONFIG))
        totals = copy_payload(source, stage, archived=True)
        if info["counts"] != totals:
            raise ValueError("库内记录数与备份时不符，已保留原数据")
        if info["size"] != payload_size(stage):
            raise ValueError("文件总大小与备份时不符，请检查备份是否完整，已保留原数据")
        if totals:
            preflight_copy(stage)
        rollback = activate(store, stage)
    return {"message": "已恢复。恢复前的数据已另行备份", "rollback": rollback}
