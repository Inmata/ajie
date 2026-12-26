"""本机运维日志只接受固定事件，不保存提示词、微信 ID、群聊或模型响应。"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
import json
import logging
import threading
import zipfile

from . import VERSION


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
                    "metrics": state["metrics"], "logs": state["logs"],
                    "learning": {k: state["learning"][k] for k in ("enabled", "pending", "failures", "last_success")},
                    "plugins": [{k: p[k] for k in ("state", "source", "active", "errors", "dropped", "handled")}
                                for p in state["plugins"]]}
        with zipfile.ZipFile(file, "x", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("overview.json", json.dumps(snapshot, ensure_ascii=False, indent=2))
            z.writestr("tasks.json", json.dumps(task_events, ensure_ascii=False, indent=2))
        return {"message": "已导出脱敏诊断包", "path": str(file)}
