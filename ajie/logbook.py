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
        for file in self.directory.glob("console-????-??-??.jsonl"):
            try:
                day = datetime.strptime(file.stem, "console-%Y-%m-%d").date()
            except ValueError:
                continue
            if day < cutoff:
                file.unlink()

    def write(self, message, level="INFO"):
        if logging.getLevelName(level) < logging.getLevelName(self.level):
            return
        record = {"time": datetime.now().astimezone().isoformat(timespec="seconds"),
                  "message": message, "level": level}
        with self.lock:
            if datetime.now().date() != self.date:
                self._rotate()
            self.recent.append(record)
            with (self.directory / f"console-{self.date}.jsonl").open("a", encoding="utf8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")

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
