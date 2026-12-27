"""本机运维日志只接受固定事件，不保存提示词、微信 ID、群聊或模型响应。"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
import json
import logging
import threading
import zipfile

from wxbot_framework.diagnostics.dashboard import EVENT_FACTS
from wxbot_framework.diagnostics.schema import identifier, valid
from wxbot_framework.diagnostics.task_evidence import TOKENS
from . import VERSION
from .extensions import TITLES
from .settings import BACKGROUND, FIELDS, groups_view, read_field


def _stamp(value):
    try:
        return datetime.fromisoformat(value).isoformat() if value else None
    except (ValueError, TypeError):
        return None


def _numbers(data, keys):
    return {k: data[k] for k in keys if k in data and (data[k] is None or type(data[k]) in (int, bool))}


def _metrics(data):
    counters = _numbers(data, ("messages", "replies", "tokens", "paired", "unpaired", "progress", "status",
                               "repeat", "partial", "unknown", "untimed", "coarse", "usage_missing",
                               "model_attempts", "p50_ms", "p95_ms"))
    counters["usage"] = {k: _numbers(v, ("reports", "tokens")) for k, v in data.get("usage", {}).items() if k in TOKENS}
    counters["trend"] = [dict(time=_stamp(row["time"]), **_numbers(row, ("messages", "replies")))
                         for row in data["trend"]]
    return counters


def _task(item):
    """诊断包只带固定事件名、封闭词表和读数。显示文案和模型配置不进入导出文件。"""
    safe = _numbers(item, ("duration_ms", "first_answer_ms", "truncated"))
    safe.update(id=item["id"] if identifier(item["id"]) else None, time=_stamp(item["time"]), events=[])
    if item["status"] in {"running", "pending", "success", "partial", "failed", "cancelled", "skipped"}:
        safe["status"] = item["status"]
    for event in item["events"]:
        facts = {k: v for k, v in event.get("facts", {}).items() if k in EVENT_FACTS}
        if valid(event.get("kind"), (), facts):
            safe["events"].append(dict(time=_stamp(event["time"]), kind=event["kind"], facts=facts,
                                       **_numbers(event, ("duration_ms", "lock_wait_ms"))))
    return safe


def _changes(previous, current):
    for key, field in FIELDS.items():
        old, new = read_field(previous, key), read_field(current, key)
        if old == new:
            continue
        item = {"key": key}
        if field["type"] in ("number", "bool") and key != "wechat.pid":
            item.update(before=old, after=new)
        elif field["type"] == "select" and old in field["options"] and new in field["options"]:
            item.update(before=old, after=new)
        yield item
    if groups_view(previous) != groups_view(current):
        yield {"key": "groups"}
    if previous.get("persona_presets") != current.get("persona_presets"):
        yield {"key": "persona_presets"}
    for name in sorted(previous["plugins"].keys() | current["plugins"].keys()):
        old = previous["plugins"].get(name, {})
        new = current["plugins"].get(name, {})
        for key in sorted(old.keys() | new.keys()):
            if old.get(key) == new.get(key) or name in BACKGROUND and key == "enabled":
                continue
            item = {"key": key, "plugin": name}
            if (key == "enabled" or name in TITLES) and all(
                    value is None or type(value) in (int, float, bool) for value in (old.get(key), new.get(key))):
                item.update(before=old.get(key), after=new.get(key))
            yield item


class Logbook:
    def __init__(self, directory, retention, level):
        self.directory = directory / "logs"
        self.directory.mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self.recent = deque(maxlen=150)
        self.level = level
        self.retention = retention
        self.date = None
        self._rotate()
        for file in sorted(self.directory.glob("console-????-??-??.jsonl"))[-2:]:
            with file.open("r", encoding="utf-8") as stream:
                for line in deque(stream, maxlen=150):
                    try:
                        self.recent.append(json.loads(line))
                    except ValueError:
                        continue

    def configure(self, data):
        with self.lock:
            self.level = data["log_level"]
            days = data["logs"]["retention_days"]
            if self.retention != days:
                self.retention = days
                self._rotate()

    def _rotate(self):
        self.date = datetime.now().date()
        cutoff = self.date - timedelta(days=self.retention - 1)
        for file in (*self.directory.glob("console-????-??-??.jsonl"), *self.directory.glob("settings-????-??-??.jsonl")):
            try:
                day = datetime.strptime(file.stem.partition("-")[2], "%Y-%m-%d").date()
            except ValueError:
                continue
            if day < cutoff:
                file.unlink()

    def settings_written(self, previous, current):
        items = list(_changes(previous, current))
        if not items:
            return
        now = datetime.now().astimezone()
        record = {"time": now.isoformat(timespec="seconds"), "items": items}
        self._append("settings", record)

    def _append(self, kind, record):
        with self.lock:
            if kind == "console":
                self.recent.append(record)
            try:
                if datetime.now().date() != self.date:
                    self._rotate()
                with (self.directory / f"{kind}-{self.date}.jsonl").open("a", encoding="utf8") as handle:
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            except OSError:
                # 写日志失败不能回滚撤权，也不能让已保存的操作显示失败。
                label = "修改记录" if kind == "settings" else "运行日志"
                self.recent.append({"time": record["time"], "level": "ERROR", "message": label + "写入失败"})

    def settings_history(self):
        rows = []
        with self.lock:
            if datetime.now().date() != self.date:
                self._rotate()
            for path in sorted(self.directory.glob("settings-????-??-??.jsonl"), reverse=True):
                with path.open(encoding="utf8") as stream:
                    for line in reversed(deque(stream, maxlen=100 - len(rows))):
                        try:
                            rows.append(json.loads(line))
                        except ValueError:
                            continue
                if len(rows) == 100:
                    break
        return rows

    def write(self, message, level="INFO"):
        if logging.getLevelName(level) < logging.getLevelName(self.level):
            return
        record = {"time": datetime.now().astimezone().isoformat(timespec="seconds"),
                  "message": message, "level": level}
        self._append("console", record)

    def tail(self):
        with self.lock:
            return list(reversed(self.recent))

    def export(self, state, task_events):
        folder = self.directory.parent / "diagnostics"
        folder.mkdir(exist_ok=True)
        file = folder / datetime.now().strftime("Ajie-%Y%m%d-%H%M%S-%f.zip")
        snapshot = {"version": VERSION, "running": state["running"], "connected": state["connected"],
                    "metrics": _metrics(state["metrics"]),
                    "logs": [{"time": _stamp(r["time"]), "level": r["level"]} for r in state["logs"]
                             if r["level"] in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}],
                    "learning": dict(last_success=_stamp(state["learning"]["last_success"]),
                                     **_numbers(state["learning"], ("enabled", "pending", "failures"))),
                    "plugins": [{k: p[k] for k in ("state", "source", "active", "errors", "dropped", "handled")}
                                for p in state["plugins"]]}
        with zipfile.ZipFile(file, "x", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("overview.json", json.dumps(snapshot, ensure_ascii=False, indent=2))
            z.writestr("tasks.json", json.dumps([_task(t) for t in task_events], ensure_ascii=False, indent=2))
        return {"message": "已导出脱敏诊断包", "path": str(file)}
