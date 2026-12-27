"""逐条冻结本机评测材料，标注与收件观察可独立更新。"""
from __future__ import annotations

import json
import time
import zipfile
from datetime import datetime

from wxbot_framework.diagnostics.dashboard import event_details
from wxbot_framework.diagnostics.reply_archive import FILE, archive, excerpts, seal, unseal
from wxbot_framework.diagnostics.task_evidence import Submissions
from wxbot_framework.storage.diagnostic_sqlite import diagnostic_reader
from .logbook import _task


EMPTY = {"frozen_at": None, "version": None, "label": None, "todo": None, "note": "", "observation": None}
LABELS = {"good": "已收入本机优秀评测集", "issue": "已收入本机问题评测集", "freeze": "已冻结本条现场",
          "todo": "已关联待办", "done": "待办已完成", "forget": "已移除本条收藏、现场快照和标注"}


def display_time(at, zone):
    return datetime.fromisoformat(at).astimezone(zone).isoformat(timespec="milliseconds")


def read_saved(directory, scope, root, reveal, zone):
    if (directory / FILE).is_file():
        with diagnostic_reader(directory / FILE) as db:
            scene = "scene" if reveal else "NULL"
            row = db.execute(f"SELECT body,snapshot,expires,{scene},scene IS NOT NULL FROM saved WHERE scope=? AND root=? AND expires>?",
                             (scope, root, time.time_ns())).fetchone()
        if row:
            snapshot = unseal(row[1]) if row[1] else None
            if snapshot:
                task, flow = snapshot["task"], snapshot["flow"]
                task["time"] = display_time(task["time"], zone)
                for event in (*flow["nodes"], *flow["markers"]):
                    if event.get("at"):
                        event["at"] = display_time(event["at"], zone)
                if row[3]:
                    snapshot["scene"] = unseal(row[3])["scene"]
                elif not row[4]:
                    snapshot["scene"] = dict(items=[], state="missing", partial=False)
            return unseal(row[0])["record"], snapshot, row[2]
    return EMPTY.copy(), None, None


def saved_page(directory, rooms, before, limit, window, reveal, zone):
    if not rooms or not (directory / FILE).is_file():
        return [], None
    with diagnostic_reader(directory / FILE) as db:
        marks = ",".join("?" * len(rooms))
        scene = "scene" if reveal else "NULL"
        page = db.execute(f"""SELECT pos,body,{scene} FROM saved
                            WHERE scope IN ({marks}) AND expires>? AND pos<? AND started>=? AND started<?
                            ORDER BY pos DESC LIMIT ?""",
                          (*rooms, time.time_ns(), before, *window, limit + 1)).fetchall()
    tasks = []
    for _, body, scene in page[:limit]:
        saved = unseal(body)
        task = saved["task"]
        task["time"] = display_time(task["time"], zone)
        if scene:
            task.update(unseal(scene)["clips"])
        task.update({k: saved["record"][k] for k in ("label", "todo", "frozen_at")})
        tasks.append(task)
    return tasks, page[limit - 1][0] if len(page) > limit else None


def _observed(data):
    if data is None:
        return None
    precision = {"minute": "minutes", "second": "seconds", "millisecond": "milliseconds"}
    if (not isinstance(data, dict) or type(data.get("no_answer")) is not bool
            or data.get("precision") not in tuple(precision)):
        raise ValueError("请注明微信记录的精度和收件情况")
    result = {"precision": data["precision"], "no_answer": data["no_answer"]}
    previous = None
    for name in ("sent", "progress", "first", "complete"):
        value = data.get(name)
        if value is None and name != "sent" and (name != "first" or data["no_answer"]):
            result[name] = None
            continue
        if data["no_answer"] and name in ("first", "complete"):
            raise ValueError("未收到正文时请留空首答和收齐时间")
        try:
            stamp = datetime.fromisoformat(value)
        except (TypeError, ValueError):
            raise ValueError("请填写发起人微信实际显示的时间") from None
        if stamp.tzinfo is None or (previous and stamp.utcoffset() != previous.utcoffset()):
            raise ValueError("请使用同一时区的微信记录")
        if previous and stamp < previous:
            raise ValueError("请按发出、进度、首答、收齐的先后填写")
        previous = stamp
        result[name] = stamp.isoformat(timespec=precision[data["precision"]])
    return result


def annotate(directory, scope, root, record, snapshot, expires, action, body, zone):
    op = "observe" if action == "trace_observe" else body.get("op")
    if action == "trace_mark" and op not in tuple(LABELS):
        raise ValueError("请选择标注操作")
    if op == "forget":
        with archive(directory) as db:
            db.execute("DELETE FROM saved WHERE scope=? AND root=?", (scope, root))
        return {"message": LABELS[op]}
    if op == "observe":
        if "observation" not in body:
            raise ValueError("请提交本条微信记录")
        record["observation"] = _observed(body["observation"])
    elif op in ("freeze", "issue", "good"):
        if op != "freeze":
            record["label"] = op
    elif op == "todo":
        note = body.get("note", record["note"])
        if not isinstance(note, str) or len(note) > 200:
            raise ValueError("请将待办控制在 200 字内")
        record.update(todo="open", note=note.strip())
    elif op == "done":
        if not record["todo"]:
            raise ValueError("请先关联待办")
        record["todo"] = "done"

    frozen = private = None
    if not record["frozen_at"] and op != "observe":
        record["frozen_at"] = datetime.now(zone).isoformat(timespec="seconds")
        record["version"] = snapshot["version"]
        scene = snapshot["scene"]
        if scene["items"]:
            rows = snapshot["rows"]
            private = seal({"scene": scene, "clips": excerpts(scene["items"], Submissions(rows).first_answer_request())})
            scene = {**scene, "state": "hidden", "items": []}
        frozen = seal({**snapshot, "scene": scene})
    elif not record["frozen_at"] and record["observation"]:
        # 实收登记只保留匿名证据。日后原日志被容量轮换，仍能复核或移除登记。
        frozen = seal({**snapshot, "scene": dict(state="missing", items=[], partial=False)})
    with archive(directory) as db:
        if record == EMPTY:
            db.execute("DELETE FROM saved WHERE scope=? AND root=?", (scope, root))
        else:
            summary = {**snapshot["task"], "cancellable": False}
            meta = seal({"record": record, "task": summary})
            started = int(datetime.fromisoformat(summary["time"]).timestamp() * 1e9)
            db.execute("""INSERT INTO saved(scope,root,started,expires,body,snapshot,scene) VALUES(?,?,?,?,?,?,?)
                         ON CONFLICT(scope,root) DO UPDATE SET body=excluded.body,
                         snapshot=coalesce(excluded.snapshot,saved.snapshot),
                         scene=coalesce(saved.scene,excluded.scene)""",
                       (scope, root, started, expires, meta, frozen, private))
    message = "已登记微信实收记录" if record["observation"] else "已清除微信实收记录"
    return {"message": LABELS.get(op, message)}


def _wechat_intervals(observation):
    if not observation:
        return None
    start = datetime.fromisoformat(observation["sent"])
    result = {k: observation[k] for k in ("precision", "no_answer")}
    for key in ("progress", "first", "complete"):
        end = observation[key]
        result[key + "_ms"] = round((datetime.fromisoformat(end) - start).total_seconds() * 1000) if end else None
    return result


def export(directory, snapshot, record, zone):
    folder = directory.parent.parent / "diagnostics"
    folder.mkdir(exist_ok=True)
    target = folder / datetime.now().strftime("Ajie-Trace-%Y%m%d-%H%M%S-%f.zip")
    public = _task(dict(snapshot["task"], events=event_details(snapshot["rows"], zone),
                        truncated=snapshot["incomplete"]))
    public.pop("id")
    flow = snapshot["flow"]
    public["backend"] = {k: flow[k] for k in ("elapsed_ms", "first_ms", "complete_ms", "gaps")}
    public["wechat"] = _wechat_intervals(record["observation"])
    with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("trace.json", json.dumps(public, ensure_ascii=False, indent=2))
    return {"path": str(target), "message": "已导出本条脱敏诊断"}
