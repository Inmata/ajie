"""按当前账号的有效诊断授权汇总，界面只接收固定词表和数字。"""
from __future__ import annotations

from datetime import datetime
from hmac import compare_digest
import json
from math import ceil
from statistics import median
import sqlite3
import time
from zoneinfo import ZoneInfo

from ..storage.diagnostic_sqlite import diagnostic_reader
from .policy import authorization, effective_grants, policy_tag
from .reader import DB, query, read_key
from .schema import identifier, token, valid
from .slots import read_slot

STAGES = {
    "ingress": "后台接收", "plugin": "插件处理", "front": "对话判断", "writer": "撰写与复核",
    "image": "图片处理", "model": "模型调用", "public": "联网查询", "history": "群聊取材",
    "reply": "回复任务", "delivery": "消息交付", "summary": "群聊总结", "song": "点歌",
    "learning": "学习", "plan": "规划", "management": "管理命令", "voice": "语音",
    "background": "后台任务", "feature": "功能调用", "status": "进度接话", "slow": "等待",
}
LABELS = {
    "intent": "理解问题", "write": "生成答复", "local_history": "查记录", "history_scope": "确认取材范围",
    "vision": "识图", "public_search": "联网查证", "started": "开始", "failed": "失败", "returned": "已返回",
    "success": "成功", "ok": "完成", "timeout": "超时", "cancelled": "已取消", "rejected": "未接受",
    "backend_submit_only": "后台已提交", "server_ack_only": "服务器已确认", "confirmation_pending": "待确认",
    "submit_unknown": "提交结果未知", "not_submitted": "未提交", "answer": "实际答复", "progress": "进度",
    "status": "状态说明", "repeat": "自动加一", "enqueued": "已入队", "queue_full": "队列已满",
    "completed": "完成", "closed": "结束", "text": "文字", "image": "图片", "voice": "语音",
    "admitted": "已受理", "accepted": "已接受", "skipped": "已跳过", "expired": "已过期",
    "invalid_reply": "答复格式异常", "superseded": "已被新任务替代", "interrupted": "已中断",
}
ACK = {"backend_submit_only", "server_ack_only"}
DELIVERIES = {"answer": "replies", "progress": "progress", "status": "status", "repeat": "repeat"}
FAILED = {"not_submitted", "timeout", "expired", "invalid_reply", "queue_expired", "model_error",
          "blocked", "interrupted", "deadline", "call_limit"}
CANCELLED = {"cancelled", "operator_cancelled", "snapshot_expired", "superseded"}
SUMMARY_EVENTS = ("ingress.received", "delivery.attempt", "model.attempt", "front.exit", "front.stop",
                  "reply.accept", "reply.closed", "reply.cancel", "image.start", "image.error",
                  "image.worker_end", "writer.failed", "background.hourly", "background.proactive")


def allowed_events(directory, path, config, start, end):
    database = directory / DB
    if not database.is_file() or not config["logs"]["trace"]:
        return []
    with read_slot() as acquired:
        if not acquired:
            raise TimeoutError
        key = read_key(directory)
        expected = policy_tag(directory, key, path)
        deadline = time.monotonic() + 0.4
        granted = effective_grants(key, authorization(key, path, deadline), database, deadline)
        rooms = {granted[ref][1]: room for room in config["groups"]
                 if (ref := token(key, "room", config["wechat_account"], room)) in granted}
        if not rooms:
            return []
        result = []
        with diagnostic_reader(database) as db:
            db.execute("BEGIN")
            tag = db.execute("SELECT tag FROM policy WHERE id=1").fetchone()
            if not tag or not compare_digest(expected, tag[0]):
                raise PermissionError
            db.set_progress_handler(lambda: time.monotonic() > deadline, 1000)
            marks = ",".join("?" for _ in SUMMARY_EVENTS)
            for row in db.execute(f"""SELECT occurred_ns,monotonic_ns,root,kind,scope,fields FROM events
                    WHERE occurred_ns BETWEEN ? AND ? AND expires_ns>? AND kind IN ({marks})
                    AND scope NOT IN (SELECT scope FROM retired) ORDER BY occurred_ns,position""",
                                  (start, end, end, *SUMMARY_EVENTS)):
                occurred, mono, root, kind, scope, fields = row
                if scope not in rooms:
                    continue
                info = json.loads(fields)
                if valid(kind, (root, None, None, scope), info):
                    result.append((occurred, mono, root, kind, rooms[scope], info))
        return result


def timestamp(ns, zone):
    return datetime.fromtimestamp(ns / 1e9, zone).isoformat(timespec="milliseconds")


def _windows(now):
    # 取连续 24 个实际小时。夏令时切换日可能有两个同名小时，或今天已有 25 个小时。
    hour = int(now.replace(minute=0, second=0, microsecond=0).timestamp())
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    return hour - 23 * 3600, int(midnight.timestamp()) * 1_000_000_000


def _delivery(item, fields, today, metrics, bucket):
    role, result = fields.get("role"), fields.get("status")
    if role not in DELIVERIES or result not in ACK:
        if result not in {"not_submitted", "failed"} and today:
            metrics["unknown"] += 1
        if role == "answer":
            item["stage"] = "消息交付"
            item["status"] = ("partial" if "first" in item else "failed"
                              if result in {"not_submitted", "failed"} else "pending")
        return
    if today:
        metrics[DELIVERIES[role]] += 1
    if role in {"progress", "status"}:
        item[role + "_sent"] = True
        return
    if role == "repeat":
        if not item.get("mentioned") and "first" not in item:
            item.update(status="success", stage=LABELS[role], proof=LABELS[result])
        return
    if bucket:
        bucket["replies"] += 1
    item.update(status="success", stage=LABELS[role], proof=LABELS[result])
    if "first" not in item:
        # 旧回执可能没有提交时钟。仍然保留配对，后续分段不可替代首答。
        boundary = fields.get("boundary_ns")
        item["first"] = ((boundary - item["mono"]) / 1e6 if item.get("ingress")
                         and type(boundary) is int and boundary >= item["mono"] else None)


def _advance(item, kind, fields):
    reason = fields.get("reason")
    if kind == "reply.cancel" or reason in CANCELLED:
        status = "cancelled"
    elif (kind in {"image.error", "writer.failed"} or fields.get("state") in {"failed", "interrupted"}
          or (kind == "model.attempt" and fields.get("status") == "failed" and "first" not in item)
          or (kind in {"reply.closed", "front.exit"} and reason in FAILED)):
        status = "failed"
    elif item["status"] in {"success", "partial", "failed", "cancelled"}:
        return
    elif kind in {"front.stop", "reply.closed", "front.exit"}:
        if reason in {"sending", "submitted", "unconfirmed", "complete"}:
            status = "pending"
        else:
            status = "failed" if item.get("progress_sent") else "skipped"
    else:
        status = "running"
    item["stage"] = STAGES.get(kind.partition(".")[0], "任务")
    item["status"] = "partial" if "first" in item and status in {"failed", "cancelled"} else status


def summarize(rows, config, now, cancellable=()):
    zone = now.tzinfo
    first_hour, midnight = _windows(now)
    trend = [{"time": datetime.fromtimestamp(first_hour + i * 3600, zone).isoformat(),
              "messages": 0, "replies": 0} for i in range(24)]
    metrics = dict(messages=0, replies=0, tokens=0, p50_ms=None, p95_ms=None, trend=trend,
                   paired=0, unpaired=0, progress=0, status=0, repeat=0, partial=0, unknown=0,
                   untimed=0, coarse=0, usage_missing=0, source="后台接收至首个实际答复提交确认")
    tasks = {}
    for utc, mono, root, kind, room, f in rows:
        if kind == "ingress.received" and f.get("is_self"):
            continue
        index = (utc // 1_000_000_000 - first_hour) // 3600
        bucket = trend[index] if 0 <= index < 24 else None
        today = utc >= midnight
        item = tasks.setdefault(root, {"room": room, "start": utc, "mono": mono, "last": utc,
                                       "status": "pending", "stage": "后台接收", "events": 0})
        item["last"] = utc
        item["events"] += 1
        if kind == "ingress.received":
            item.update(ingress=True, mentioned=f.get("mentioned", False), start=utc, mono=mono)
            if today:
                metrics["messages"] += 1
                if type(f.get("mentioned")) is not bool:
                    metrics["coarse"] += 1
            if bucket:
                bucket["messages"] += 1
            continue
        if kind == "model.attempt" and today and f.get("status") in {"failed", "returned"}:
            counts = [f.get(key) for key in ("input_tokens", "output_tokens")]
            metrics["tokens"] += sum(v for v in counts if type(v) is int and v >= 0)
            if any(type(v) is not int or v < 0 for v in counts):
                metrics["usage_missing"] += 1
        if kind == "delivery.attempt":
            _delivery(item, f, today, metrics, bucket)
        else:
            _advance(item, kind, f)
    visible = []
    first_times = []
    for ident, item in tasks.items():
        if item.get("mentioned") and item["start"] >= midnight:
            if "first" in item:
                metrics["paired"] += 1
                if item["first"] is None:
                    metrics["untimed"] += 1
                else:
                    first_times.append(item["first"])
            else:
                metrics["unpaired"] += 1
        if item["events"] == 1 and not item.get("mentioned") and item.get("ingress"):
            continue
        status = item["status"]
        if ident in cancellable:
            status = "running"
        elif status == "running" and now.timestamp() - item["last"] / 1e9 > 900:
            status = "pending"
        if status == "partial" and item["start"] >= midnight:
            metrics["partial"] += 1
        summary = {"running": "处理中", "failed": "有失败记录", "pending": "暂无交付结果",
                   "cancelled": "已取消", "skipped": "未发送正文",
                   "partial": "仅确认部分交付"}.get(status, item.get("proof", "已处理"))
        if item.get("first") is not None:
            summary += f" · 首答 {item['first'] / 1000:.2f} 秒"
        if item.get("progress_sent"):
            summary += " · 已发进度"
        if item.get("status_sent"):
            summary += " · 已发状态说明"
        visible.append(dict(id=ident, time=timestamp(item["start"], zone), stage=item["stage"], status=status,
                            first_answer_ms=round(item["first"]) if item.get("first") is not None else None,
                            summary=summary, duration_ms=round((item["last"] - item["start"]) / 1e6),
                            room=config["group_names"].get(item["room"], item["room"]), cancellable=ident in cancellable))
    if first_times:
        metrics["p50_ms"] = round(median(first_times))
        metrics["p95_ms"] = round(sorted(first_times)[ceil(.95 * len(first_times)) - 1])
    return metrics, visible[::-1][:100]


def overview(store, config, cancellable):
    zone = ZoneInfo(config["display_timezone"])
    now = datetime.now(zone)
    first, midnight = _windows(now)
    rows, problem = [], ""
    if config["history_enabled"] and not config["daily_clear"] and config["logs"]["trace"]:
        try:
            rows = allowed_events(store.path.parent / ".runtime/local-trace", store.path, config,
                                  min(first * 1_000_000_000, midnight), time.time_ns())
        except (sqlite3.Error, OSError, ValueError, TimeoutError):
            problem = "任务记录暂时无法读取"
    else:
        problem = "当前没有启用持久任务记录"
    metrics, tasks = summarize(rows, config, now, cancellable)
    metrics["notice"] = problem
    return metrics, tasks


def task_detail(store, data, task):
    if not identifier(task["id"]):
        raise ValueError("任务编号无效")
    zone = ZoneInfo(data["display_timezone"])
    for room in data["groups"]:
        page = query(store.path.parent / ".runtime/local-trace", view="trace", root=task["id"], limit=500,
                     account=data["wechat_account"], room=room, policy_file=store.path, require_policy=True)
        if not page["rows"]:
            continue
        events = []
        for row in page["rows"]:
            f, kind = row["fields"], row["kind"]
            stage = STAGES.get(kind.partition(".")[0], "任务")
            labels = [LABELS[v] for key in ("stage", "medium", "role", "status", "reason")
                      if (v := f.get(key)) in LABELS]
            event = {"time": timestamp(row["occurred_ns"], zone), "stage": stage,
                     "message": " · ".join(labels or [stage]) + "  " + kind}
            if f.get("duration_ns") is not None:
                event["duration_ms"] = round(f["duration_ns"] / 1e6)
            events.append(event)
        return {"task": task, "events": events, "truncated": page.get("truncated", False)}
    raise ValueError("任务不存在、已过期或所属群已停用")
