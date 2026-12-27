"""Writer-only store. Never open the business database or migrate a user file."""
import json
import sqlite3
import time

from ..storage.diagnostic_sqlite import diagnostic_writer

DDL = """
CREATE TABLE IF NOT EXISTS policy (id INTEGER PRIMARY KEY CHECK(id=1), tag TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
    run TEXT PRIMARY KEY, build TEXT NOT NULL, started_ns INTEGER NOT NULL,
    updated_ns INTEGER, allocated INTEGER, committed INTEGER, closed INTEGER,
    coverage_unknown INTEGER, gaps TEXT, pruned INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS retired (scope TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS events (
    position INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT NOT NULL, seq INTEGER NOT NULL,
    event_id TEXT NOT NULL, occurred_ns INTEGER NOT NULL, monotonic_ns INTEGER NOT NULL,
    kind TEXT NOT NULL, root TEXT NOT NULL, parent TEXT, subject TEXT, scope TEXT,
    fields TEXT NOT NULL, collected_ns INTEGER NOT NULL, expires_ns INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS e_root ON events(root,position);
CREATE INDEX IF NOT EXISTS e_subject ON events(subject,position);
CREATE INDEX IF NOT EXISTS e_native ON events(json_extract(fields,'$.native_ref'),position)
    WHERE json_extract(fields,'$.native_ref') IS NOT NULL;
CREATE INDEX IF NOT EXISTS e_parent ON events(parent,position);
CREATE INDEX IF NOT EXISTS e_scope ON events(scope,position);
CREATE INDEX IF NOT EXISTS e_run ON events(run,position);
CREATE INDEX IF NOT EXISTS e_time ON events(occurred_ns,position);
CREATE INDEX IF NOT EXISTS e_expiry ON events(expires_ns,position);
"""
INSERT = """
INSERT INTO events(run,seq,event_id,occurred_ns,monotonic_ns,kind,root,parent,subject,
                   scope,fields,collected_ns,expires_ns)
SELECT ?,?,?,?,?,?,?,?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM retired WHERE scope=?10)
"""


# 回滚日志和文件系统余量与数据库共用预算，配置页面和写入端遵守同一个上限。
_FILES = 3
_OVERHEAD = 16384


def minimum_mib(database):
    return (_FILES * database.stat().st_size + _OVERHEAD + 1024**2 - 1) // 1024**2


class Store:
    def __init__(self, owner):
        self.owner = owner
        self.started = time.time_ns()
        self.db = db = diagnostic_writer(owner.directory)
        try:
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("PRAGMA temp_store=MEMORY")
            db.execute("PRAGMA secure_delete=ON")
            db.execute("PRAGMA cache_size=-512")
            # Allow for rollback journal, header, key file and filesystem slack.
            page = db.execute("PRAGMA page_size").fetchone()[0]
            self.pages = (owner.max_bytes - _OVERHEAD) // (_FILES * page)
            if db.execute(f"PRAGMA max_page_count={self.pages}").fetchone()[0] > self.pages:
                raise sqlite3.OperationalError("existing store exceeds cap")
            with db:
                # 首次建表、建索引和绑定访问策略只提交一次。失败时整批回滚。
                db.executescript("BEGIN;\n" + DDL)
                db.execute("INSERT OR IGNORE INTO policy(id,tag) VALUES(1,?)", (owner.policy_tag,))
                if db.execute("SELECT tag FROM policy WHERE id=1").fetchone()[0] != owner.policy_tag:
                    raise PermissionError
        except Exception:
            db.close()
            raise

    def revoked(self):
        return {r[0] for r in self.db.execute("SELECT scope FROM retired LIMIT 4097")}

    def _prune(self, now, incoming):
        db = self.db
        used = db.execute("PRAGMA page_count").fetchone()[0] - db.execute(
            "PRAGMA freelist_count").fetchone()[0]
        if used > self.pages * 0.65:
            rows = db.execute("SELECT position,run FROM events ORDER BY position LIMIT ?",
                              (min(512, max(128, incoming * 2)),)).fetchall()
        else:
            rows = db.execute("SELECT position,run FROM events WHERE expires_ns <= ? "
                              "ORDER BY expires_ns LIMIT 128", (now,)).fetchall()
        if rows:
            db.executemany("DELETE FROM events WHERE position=?", ((r[0],) for r in rows))
            db.executemany("UPDATE runs SET pruned=pruned+1 WHERE run=?", ((r[1],) for r in rows))
        db.execute("""DELETE FROM runs WHERE rowid IN (
            SELECT rowid FROM runs ORDER BY rowid DESC LIMIT 8 OFFSET 32)
            AND NOT EXISTS(SELECT 1 FROM events WHERE events.run=runs.run)""")

    def commit(self, pending, retired, final):
        batch, through, allocated, drops = pending
        now = time.time_ns()
        owner = self.owner
        gap_rows = [
            dict(scope=scope, kind=kind, reason=reason, first=first, last=last, count=count)
            for (scope, kind, reason), (first, last, count) in drops.items() if scope not in retired
        ]
        rows = [
            (owner.run, *event[:-1], json.dumps(event[-1], allow_nan=False, separators=(",", ":")),
             now, event[2] + owner.retention_ns)
            for event in batch if event[8] not in retired and event[2] + owner.retention_ns > now
        ]
        with self.db as db:
            self._prune(now, len(rows))
            if len(retired) != owner._erased:
                for scope in retired:
                    db.execute("INSERT OR IGNORE INTO retired(scope) VALUES(?)", (scope,))
                    db.execute("DELETE FROM events WHERE scope=?", (scope,))
            db.executemany(INSERT, rows)
            db.execute("""
                INSERT INTO runs(run,build,started_ns,updated_ns,allocated,committed,closed,
                                 coverage_unknown,gaps) VALUES(?,?,?,?,?,?,?,?,?)
                ON CONFLICT(run) DO UPDATE SET updated_ns=excluded.updated_ns,
                    allocated=excluded.allocated, committed=excluded.committed,
                    closed=excluded.closed, coverage_unknown=excluded.coverage_unknown,
                    gaps=excluded.gaps
                -- 看板按运行时段判断记录是否完整，保留有缺口的运行时钟。
                WHERE excluded.closed OR excluded.coverage_unknown OR runs.pruned OR runs.gaps != '[]'
                   OR (runs.allocated, runs.committed, runs.gaps) !=
                      (excluded.allocated, excluded.committed, excluded.gaps)""",
                       (owner.run, owner.build, self.started, now, allocated, through, int(final),
                        int(owner.coverage_unknown), json.dumps(gap_rows, separators=(",", ":"))))
        owner._initialized = True

    def close(self):
        self.db.close()
