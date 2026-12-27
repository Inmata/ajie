"""可选的本机对话现场。正文与匿名事件分库，沿用事件的群权限和到期时间。"""
from __future__ import annotations

import json
import time
import zlib
from contextlib import closing, contextmanager

from ..storage.diagnostic_sqlite import SCENE_FILE as FILE, diagnostic_reader, scene_writer


MAX_PAGES = 8192  # 4 KiB 页面，最多 32 MiB，另留回滚日志空间。
MAX_TEXT = 48 * 1024
MAX_BUFFER = 64
MAX_VIEW = 512 * 1024
SCHEMA = """
CREATE TABLE IF NOT EXISTS fragments (
    pos INTEGER PRIMARY KEY, scope TEXT NOT NULL, root TEXT NOT NULL, event TEXT NOT NULL,
    kind TEXT NOT NULL, expires INTEGER NOT NULL, body BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS fragment_task ON fragments(scope,root,pos);
CREATE INDEX IF NOT EXISTS fragment_expiry ON fragments(expires);
CREATE TABLE IF NOT EXISTS saved (
    pos INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, root TEXT NOT NULL,
    started INTEGER NOT NULL, expires INTEGER NOT NULL, body BLOB NOT NULL,
    snapshot BLOB, scene BLOB, UNIQUE(scope,root));
CREATE INDEX IF NOT EXISTS saved_expiry ON saved(expires);
"""


def seal(value):
    import win32crypt
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return win32crypt.CryptProtectData(zlib.compress(raw, 1), "Ajie", None, None, None, 1)


def unseal(body):
    import win32crypt
    try:
        compressed = win32crypt.CryptUnprotectData(body, None, None, None, 1)[1]
        return json.loads(zlib.decompress(compressed))
    except (win32crypt.error, zlib.error, ValueError):
        raise ValueError("无法用当前 Windows 账号打开这份现场") from None


@contextmanager
def archive(directory, *, exclusive=False):
    directory.mkdir(parents=True, exist_ok=True)
    with closing(scene_writer(directory)) as db:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute(f"PRAGMA max_page_count={MAX_PAGES}")
        db.executescript(SCHEMA)
        with db:
            if exclusive:
                # 先等读者退出，再允许保存新权限，避免提交清理时才发现读锁。
                db.execute("BEGIN EXCLUSIVE")
            now = time.time_ns()
            db.execute("DELETE FROM fragments WHERE expires<=?", (now,))
            db.execute("DELETE FROM saved WHERE expires<=?", (now,))
            yield db


@contextmanager
def retiring(directory, *, retired=(), keep=None, clear_text=False):
    if not (directory / FILE).is_file():
        yield
        return
    with archive(directory, exclusive=True) as db:
        if clear_text:
            db.execute("DELETE FROM fragments")
            db.execute("UPDATE saved SET scene=NULL WHERE scene IS NOT NULL")
        for table in ("fragments", "saved"):
            if keep is None:
                db.executemany(f"DELETE FROM {table} WHERE scope=?", ((x,) for x in retired))
            else:
                scopes = {s for s, in db.execute(f"SELECT DISTINCT scope FROM {table}")}
                db.executemany(f"DELETE FROM {table} WHERE scope=?", ((x,) for x in scopes - keep))
        yield


def clear_scopes(directory, *, retired=(), keep=None):
    with retiring(directory, retired=retired, keep=keep):
        pass


def pack_sections(sections):
    """仅接受调用点明确挑选的文本，不复制响应对象、附件、请求头或异常。"""
    remaining, kept = MAX_TEXT, []
    for label, value in sections:
        if type(value) is not str or not value:
            continue
        if remaining:
            kept.append({"label": label, "value": value[:remaining]})
        remaining -= len(value)
        if remaining < 0:
            break
    return kept, remaining < 0


class SceneBuffer:
    """采集端只保留有界文本。单一诊断写线程在匿名事件提交后压缩和写入。"""

    def __init__(self):
        self.pending = {}

    def put(self, event, sections):
        if len(self.pending) >= MAX_BUFFER:
            return False
        self.pending[event] = pack_sections(sections)
        return True

    def flush(self, owner, batch, retired):
        now, pending = time.time_ns(), []
        for _, event, occurred, _, kind, root, _, _, scope, _ in batch:
            saved = self.pending.pop(event, None)
            expires = occurred + owner.retention_ns
            if not saved or scope in retired or expires <= now:
                continue
            sections, partial = saved
            if sections:
                pending.append((scope, root, event, kind, expires, seal(
                    {"kind": kind, "event": event, "sections": sections, "partial": partial})))
        if not pending:
            return
        with archive(owner.directory) as db:
            used = db.execute("PRAGMA page_count").fetchone()[0] - db.execute(
                "PRAGMA freelist_count").fetchone()[0]
            # 冻结样本也占空间，只按本批次的实际缺口回收整条旧回复。
            page_size = db.execute("PRAGMA page_size").fetchone()[0]
            need = sum(len(row[-1]) + page_size for row in pending) - (MAX_PAGES - used) * page_size
            if need > 0:
                writing = {(scope, root) for scope, root, *_ in pending}
                oldest = db.execute("""SELECT scope,root,sum(length(body)) FROM fragments
                                       GROUP BY scope,root ORDER BY min(pos)""").fetchall()
                for scope, root, size in oldest:
                    if (scope, root) in writing:
                        continue
                    db.execute("DELETE FROM fragments WHERE scope=? AND root=?", (scope, root))
                    need -= size
                    if need <= 0:
                        break
            db.executemany("INSERT INTO fragments(scope,root,event,kind,expires,body) VALUES(?,?,?,?,?,?)", pending)


def read_fragments(directory, rows, *, reveal):
    if not rows or not (directory / FILE).is_file():
        return [], False
    events = {row["event_id"] for row in rows}
    columns = "event,body" if reveal else "event,NULL"
    loaded, used, partial = [], 0, False
    with diagnostic_reader(directory / FILE) as db:
        results = db.execute(f"SELECT {columns} FROM fragments WHERE scope=? AND root=? AND expires>? ORDER BY pos",
                             (rows[0]["scope"], rows[0]["root"], time.time_ns()))
        for event, body in results:
            if event not in events:
                continue
            if not reveal:
                return [event], False
            item = unseal(body)
            used += sum(len(part["value"]) for part in item["sections"])
            if used > MAX_VIEW:
                return loaded, True
            partial |= item.pop("partial")
            loaded.append(item)
    expected = {r["event_id"] for r in rows if r["fields"].get("scene_expected")}
    expected.difference_update(item["event"] for item in loaded)
    return loaded, partial or bool(expected)


def excerpts(items, first_request):
    """只显示提问和有确认的首条文字正文。其他候选、提醒、提示词和备注不进目录。"""
    first, question, answer = "", "", ""
    for item in items:
        kind = item["kind"]
        if kind == "ingress.received":
            first = item["sections"][0]["value"]
        elif kind == "front.snapshot" and not question:
            question = next((s["value"] for s in item["sections"] if s["label"] == "当前提问"), "")
        elif item["event"] == first_request:
            answer = next((s["value"] for s in item["sections"] if s["label"] == "提交内容"), "")
    return {k: text[:96] for k, text in (("question", question or first), ("answer", answer)) if text}


def add_excerpts(directory, tasks, rooms, confirmed):
    if not tasks or not (directory / FILE).is_file():
        return
    now = time.time_ns()
    roots = [t["id"] for t in tasks]
    marks = ",".join("?" * len(roots))
    parts = {(t["room"], t["id"]): [] for t in tasks}
    scopes = ",".join("?" * len(rooms))
    with diagnostic_reader(directory / FILE) as archive_db:
        for scope, root, event, kind, body in archive_db.execute(f"""
                SELECT scope,root,event,kind,body FROM fragments
                WHERE scope IN ({scopes}) AND root IN ({marks}) AND expires>?
                AND kind IN ('ingress.received','front.snapshot','delivery.request') ORDER BY pos""",
                (*rooms, *roots, now)):
            key = rooms[scope], root
            if key in parts and (kind != "delivery.request" or event == confirmed.get(key)):
                parts[key].append(unseal(body))
    for task in tasks:
        key = task["room"], task["id"]
        task.update(excerpts(parts[key], confirmed.get(key)))
