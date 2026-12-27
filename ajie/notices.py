"""按本机账号和启用群查看启动公告，不启动队列或重放历史。"""
from __future__ import annotations

import sqlite3

from wxbot_framework.plugin_engine.manifest import announcement_contributions, announcement_text
from wxbot_framework.storage.diagnostic_sqlite import diagnostic_reader
from .runtime import offline_plugins
from .transfer import read_json


def credits(store):
    contributors = offline_plugins(store).contributions()
    return {"credits": {row["plugin"]: announcement_contributions([row["plugin"]], contributors)
                        for row in contributors}}


def _entries(options):
    if single := options.get("announcement"):
        return [single]
    return options.get("announcements", [])


def _archive(directory, account, rooms):
    path = directory / "resources/archived_notices.json"
    if not path.is_file():
        return {}

    def belongs(entry):
        return entry.get("wechat_account", account) == account and entry.get("account", account) == account

    options = read_json(path)
    if not belongs(options):
        return {}
    # 归档只保存了当时填写的文案，不能用现有插件清单推断当年的署名。
    return {(item["room"], item["id"]): item.get("text") or "" for item in _entries(options)
            if item["room"] in rooms and belongs(item)}


def _history(database, account, rooms):
    if not database.is_file():
        return {}
    marks = ",".join("?" for _ in rooms)
    # 迟到的确认只会更新对应尝试。和发送队列一样，用总表判定当前状态。
    try:
        with diagnostic_reader(database) as db:
            rows = db.execute(f"""SELECT n.room, n.notice_id, n.status, n.updated_at,
                        (SELECT count(*) FROM startup_notice_attempts a
                         WHERE a.account=n.account AND a.room=n.room AND a.notice_id=n.notice_id)
                    FROM startup_notices n WHERE n.account=? AND n.room IN ({marks})
                    ORDER BY n.updated_at DESC, n.room, n.notice_id""", (account, *rooms))
            return {(room, ident): (status, updated, count) for room, ident, status, updated, count in rows}
    except sqlite3.Error:
        raise ValueError("暂时无法读取公告记录，请稍后刷新") from None


def overview(store, data):
    account, rooms = data.get("wechat_account"), data["groups"]
    if not rooms:
        return {"items": [], "archived": 0}
    notices = _entries(data.get("maintenance", {}))
    contributors = offline_plugins(store).contributions() if any(n.get("plugins") for n in notices) else []
    configured = {(n["room"], n["id"]): announcement_text(n, contributors) for n in notices if n["room"] in rooms}
    archived = _archive(store.path.parent, account, rooms) if account else {}
    history = _history(store.database, account, rooms) if account else {}
    items = []
    for key in dict.fromkeys((*configured, *history, *archived)):
        room, ident = key
        queued = key in configured
        source = "configured" if queued else "archived" if key in archived else "history"
        status, updated, attempts = history.get(key, ("pending" if queued else "archived", None, 0))
        items.append(dict(id=ident, room=room, text=configured.get(key, archived.get(key, "")),
                          status=status, updated_at=updated, attempts=attempts, queued=queued, source=source))
    return {"items": items, "archived": len(archived)}
