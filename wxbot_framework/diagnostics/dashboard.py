"""按当前账号的有效诊断授权汇总，界面只接收固定词表和数字。"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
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
from .recorder import LIVE
from .schema import LABELS as CODE_FIELDS, identifier, token, valid
from .slots import read_slot
from .task_evidence import (
    ACK, ACK_EVENTS, FIRST_EVENTS, PURPOSES, REASONS, TOKENS, TOOLS, Submissions, add_usage,
    evidence, model_names, observed, timestamp,
)

DASHBOARD_BUDGET = 0.4
STAGES = {
    "ingress": "后台接收", "plugin": "插件处理", "front": "对话判断", "writer": "撰写与复核",
    "image": "图片处理", "model": "模型调用", "public": "联网查询", "history": "群聊取材",
    "reply": "回复任务", "delivery": "消息交付", "summary": "群聊总结", "song": "点歌",
    "learning": "学习", "plan": "规划", "management": "管理命令", "voice": "语音",
    "background": "后台任务", "feature": "功能调用", "status": "进度接话", "slow": "等待", "vision": "识图",
}
LABELS = {
    **PURPOSES, **REASONS, **TOOLS,
    "vision": "识图", "public_search": "联网查证", "started": "开始", "failed": "失败", "returned": "已返回",
    "success": "成功", "ok": "完成", "timeout": "超时", "cancelled": "已取消", "rejected": "未接受",
    "backend_submit_only": "后台已提交", "server_ack_only": "服务器已确认", "confirmation_pending": "待确认",
    "submit_unknown": "提交结果未知", "not_submitted": "未提交", "answer": "实际答复", "progress": "进度",
    "status": "状态说明", "repeat": "自动加一", "enqueued": "已入队", "queue_full": "队列已满",
    "completed": "完成", "closed": "结束", "text": "文字", "image": "图片", "voice": "语音",
    "admitted": "已受理", "accepted": "已接受", "skipped": "已跳过", "expired": "已过期",
    "invalid_reply": "答复格式异常", "superseded": "已被新任务替代", "interrupted": "已中断",
    "result": "已取得结果", "pending": "等待结果", "obtained": "已取得图片", "cached": "复用缓存",
    "queued": "已入队", "submitted": "已提交", "complete": "已完成", "recovered": "已恢复",
    "planning": "规划", "waiting": "等待返回", "submitting": "提交中", "sending": "发送中",
    "generation": "生成", "judge": "判断", "backend": "提交到后端", "pacing": "等待发送间隔",
}
STEPS = {
    "ingress.received": "后台收到消息", "reply.accept": "对话已受理", "reply.closed": "回复结束",
    "reply.cancel": "取消任务", "reply.progress": "进度提醒", "front.stop": "停止接话", "front.exit": "本轮结束",
    "writer.begin": "组织答复", "writer.failed": "撰写失败", "model.attempt": "模型请求",
    "public.invoke": "发起联网搜索", "public.close": "搜索结果", "plan.call": "调用工具",
    "plan.result": "工具返回", "plan.cached": "沿用工具结果", "vision.attempt": "识别图片",
    "image.submit": "提交生图", "image.read": "查询成图", "image.result": "图片结果",
    "image.queued": "生图排队", "image.start": "开始处理图片", "image.error": "图片处理失败",
    "image.attempt_error": "图片请求异常", "voice.synthesis": "开始合成语音", "voice.synthesized": "语音合成结束",
    "voice.fallback": "语音回退", "delivery.request": "发送请求", "delivery.attempt": "发送回执",
    "delivery.confirmation": "迟到的提交回执", "delivery.server_ack": "微信服务器回执",
    "slow.job": "回复队列", "status.end": "进度提醒处理结束", "history.read": "读取记录",
}
DELIVERIES = {"answer": "replies", "progress": "progress", "status": "status", "repeat": "repeat"}
FAILED = {"not_submitted", "timeout", "expired", "invalid_reply", "queue_expired", "model_error",
          "blocked", "interrupted", "deadline", "call_limit"}
CANCELLED = {"cancelled", "operator_cancelled", "snapshot_expired", "superseded"}
SUMMARY_EVENTS = (*FIRST_EVENTS, "model.attempt", "front.stop",
                  "reply.accept", "reply.closed", "reply.cancel", "public.followup", "status.end", "image.start", "image.error",
                  "image.worker_end", "writer.failed", "background.hourly", "background.proactive")
# 队列拒绝补充已有回复任务，普通群消息的插件分发不单独生成任务。
SUMMARY_FILTER = f"""(kind IN ({','.join('?' * len(SUMMARY_EVENTS))}) OR
                     (kind='plugin.queue' AND json_extract(fields, '$.status')='queue_full'))"""
EVENT_FACTS = CODE_FIELDS | set(TOKENS) | {"usage_reported", "attempt", "ordinal", "count", "returned", "cached"}


READ_BUSY = "任务记录正忙，暂时无法读取，请稍后刷新"
READ_TIMEOUT = "查询任务记录超时，请稍后刷新"


def access_notice(error, fallback):
    code = getattr(error, "sqlite_errorcode", None)
    if isinstance(error, BlockingIOError) or code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return READ_BUSY
    if isinstance(error, TimeoutError):
        return READ_TIMEOUT
    if code == sqlite3.SQLITE_INTERRUPT:
        return "已达到任务记录查询上限，请稍后刷新"
    return fallback


def page_notice(page):
    if page.get("timed_out"):
        return READ_TIMEOUT
    if page["status"] == "busy":
        return READ_BUSY
    if page["status"] in {"partial", "pending_write", "unavailable"}:
        return "任务记录暂时无法读取，请稍后刷新"
    return ""


@contextmanager
def authorized_dashboard(directory, path, config):
    """共用一次只读授权和查询期限，不将未启用的群交给界面。"""
    database = directory / DB
    with read_slot(directory) as acquired:
        if not acquired:
            raise BlockingIOError
        key = read_key(directory)
        expected = policy_tag(directory, key, path)
        names = model_names(key, config)
        deadline = time.monotonic() + DASHBOARD_BUDGET
        granted = effective_grants(key, authorization(key, path, deadline), database, deadline)
        rooms = {granted[ref][1]: room for room in config["groups"]
                 if (ref := token(key, "room", config["wechat_account"], room)) in granted}
        live = LIVE.get(directory)
        if live:
            rooms = {k: v for k, v in rooms.items() if k not in live.revoked}
        with diagnostic_reader(database) as db:
            db.execute("BEGIN")
            tag = db.execute("SELECT tag FROM policy WHERE id=1").fetchone()
            if not tag or not compare_digest(expected, tag[0]):
                raise PermissionError
            db.set_progress_handler(lambda: time.monotonic() > deadline, 1000)
            yield db, rooms, names
            if live and rooms.keys() & live.revoked:
                raise PermissionError


def summary_rows(records, rooms, names, first_requests=None):
    result, pending, delivery = [], {}, {}
    for occurred, mono, root, kind, scope, fields, subject, parent, run, event in records:
        if scope not in rooms:
            continue
        info = fields.copy() if type(fields) is dict else json.loads(fields)
        if not valid(kind, (root, None, None, scope), info):
            continue
        if kind == "model.attempt":
            info["requested"] = names.get(info.get("model_ref"))
            info["actual_model"] = names.get(info.get("actual_model_ref"))
        if kind in FIRST_EVENTS:
            delivery.setdefault((scope, root), []).append(dict(kind=kind, event_id=event, subject=subject,
                parent=parent, run=run, monotonic_ns=mono, fields=info))
        if kind == "delivery.attempt" and info.get("status") == "confirmation_pending":
            pending[root, subject] = len(result)
        elif kind == "delivery.confirmation":
            slot = pending.pop((root, subject), None)
            if slot is not None:
                result[slot] = None
        result.append((occurred, mono, root, kind, rooms[scope], info))
    for (scope, root), rows in delivery.items():
        if len(rows) == 1:
            continue
        paired = Submissions(rows)
        if first_requests is not None:
            first_requests[rooms[scope], root] = paired.first_answer_request()
        for row in paired.answers:
            row["fields"]["first_boundary_ns"] = paired.first["fields"]["boundary_ns"] if paired.first else None
    return [row for row in result if row is not None]


def allowed_events(directory, path, config, start, end):
    if not (directory / DB).is_file() or not config["logs"]["trace"]:
        return [], False
    with authorized_dashboard(directory, path, config) as (db, rooms, names):
        if not rooms:
            return [], False
        incomplete = any(
            uncertain or pruned or any(gap["scope"] in rooms for gap in json.loads(gaps))
            for uncertain, pruned, gaps in db.execute(
                "SELECT coverage_unknown, pruned, gaps FROM runs WHERE started_ns<=? AND updated_ns>=?",
                (end, start)))
        scopes = ",".join("?" for _ in rooms)
        records = deque(db.execute(f"""SELECT occurred_ns,monotonic_ns,root,kind,scope,fields,subject,parent,run,event_id
                FROM events INDEXED BY e_time
                WHERE occurred_ns BETWEEN ? AND ? AND expires_ns>? AND {SUMMARY_FILTER}
                AND scope IN ({scopes}) AND scope NOT IN (SELECT scope FROM retired)
                ORDER BY occurred_ns,position""", (start, end, end, *SUMMARY_EVENTS, *rooms)))
        # 读完授权快照就释放 SQLite 读锁。解析和配对完成后仍在授权上下文内核对撤销。
        db.commit()
        rows = (records.popleft() for _ in range(len(records)))
        return summary_rows(rows, rooms, names), incomplete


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
    item.update(status="success", stage=LABELS[role])
    if "first" not in item:
        item["proof"] = LABELS[result]
        # 旧回执可能没有提交时钟。仍然保留配对，后续分段不可替代首答。
        boundary = fields.get("first_boundary_ns", fields.get("boundary_ns"))
        item["first"] = ((boundary - item["mono"]) / 1e6 if item.get("ingress")
                         and type(boundary) is int and boundary >= item["mono"] else None)


def _advance(item, kind, fields):
    reason = fields.get("reason")
    if kind == "public.followup":
        item["query_followup"] = reason != "retry"
    if kind == "status.end":
        if item.get("query_followup"):
            item["ended"] = True
        return
    if kind in {"reply.closed", "front.exit"}:
        item["ended"] = True
    elif item.get("ended") and kind == "model.attempt":
        return
    if kind == "delivery.request" and (fields.get("status") != "failed" or fields.get("role") != "answer"):
        return
    if item["status"] == "cancelled":
        return
    if kind == "reply.cancel" or reason in CANCELLED:
        status = "cancelled"
    elif (kind in {"image.error", "writer.failed", "delivery.request"} or fields.get("state") in {"failed", "interrupted"}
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


def mention_queue_full(fields, mentioned):
    return mentioned and fields.get("plugin") == "mention_chat" and fields.get("status") == "queue_full"


def summarize(rows, config, now, cancellable=()):
    zone = now.tzinfo
    first_hour, midnight = _windows(now)
    trend = [{"time": datetime.fromtimestamp(first_hour + i * 3600, zone).isoformat(),
              "messages": 0, "replies": 0} for i in range(24)]
    metrics = dict(messages=0, replies=0, tokens=None, usage={}, model_attempts=0, p50_ms=None, p95_ms=None, trend=trend,
                   paired=0, unpaired=0, progress=0, status=0, repeat=0, partial=0, unknown=0,
                   untimed=0, coarse=0, usage_missing=0, source="后台接收至首个实际答复提交确认")
    tasks = {}
    for utc, mono, root, kind, room, f in rows:
        if kind == "ingress.received" and f.get("is_self"):
            continue
        if kind == "plugin.queue":
            item = tasks.get(root)
            if item and mention_queue_full(f, item.get("mentioned")) and item["status"] in {"pending", "running"}:
                item.update(status="failed", stage="艾特对话", issue="艾特对话 · 队列已满", last=utc)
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
        if kind == "model.attempt":
            item.setdefault("models", {})
            if f.get("requested"):
                item["models"].setdefault(f["requested"], False)
            if f.get("actual_model"):
                item["models"][f["actual_model"]] = True
            if today and f.get("status") in {"failed", "returned"}:
                metrics["model_attempts"] += 1
                add_usage(metrics["usage"], f)
                if any(observed(f, key) is None for key in ("input_tokens", "output_tokens")):
                    metrics["usage_missing"] += 1
        if kind in ACK_EVENTS:
            _delivery(item, f, today, metrics, bucket)
        else:
            _advance(item, kind, f)
        if item["status"] in ("failed", "cancelled", "partial"):
            reason = f.get("reason") or f.get("status")
            if reason in REASONS and (reason not in {"model_error", "failed"} or not item.get("issue")):
                item["issue"] = STAGES.get(kind.partition(".")[0], "任务") + " · " + REASONS[reason]
    known = [v["tokens"] for k, v in metrics["usage"].items() if k in ("input_tokens", "output_tokens")]
    if known:
        metrics["tokens"] = sum(known)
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
        elif item.get("ended") and status in {"skipped", "running"}:
            status = "ended"
        elif status == "running" and now.timestamp() - item["last"] / 1e9 > 900:
            status = "pending"
        if status == "partial" and item["start"] >= midnight:
            metrics["partial"] += 1
        summary = {"running": "处理中", "ended": "已结束，未见正文提交确认", "failed": "有失败记录", "pending": "暂无交付结果",
                   "cancelled": "已取消", "skipped": "未发送正文",
                   "partial": "仅确认部分交付"}.get(status, item.get("proof", "已处理"))
        if item.get("first") is not None:
            summary += f" · 首答 {item['first'] / 1000:.2f} 秒"
        if item.get("progress_sent"):
            summary += " · 已发进度"
        if item.get("status_sent"):
            summary += " · 已发状态说明"
        model = "、".join(name if actual else "请求 " + name for name, actual in item.get("models", {}).items())
        visible.append(dict(id=ident, time=timestamp(item["start"], zone), stage=item["stage"], status=status,
                            model=model or ("未知" if "models" in item else ""),
                            issue=item.get("issue") if status in ("failed", "partial", "cancelled") else None,
                            first_answer_ms=round(item["first"]) if item.get("first") is not None else None,
                            summary=summary, duration_ms=round((item["last"] - item["start"]) / 1e6),
                            room=item["room"], cancellable=ident in cancellable))
    if first_times:
        metrics["p50_ms"] = round(median(first_times))
        metrics["p95_ms"] = round(sorted(first_times)[ceil(.95 * len(first_times)) - 1])
    return metrics, visible[::-1][:100]


def overview(store, config, cancellable):
    zone = ZoneInfo(config["display_timezone"])
    now = datetime.now(zone)
    first, midnight = _windows(now)
    rows, problem, incomplete = [], "", False
    if config["history_enabled"] and not config["daily_clear"] and config["logs"]["trace"]:
        try:
            rows, incomplete = allowed_events(store.path.parent / ".runtime/local-trace", store.path, config,
                                  min(first * 1_000_000_000, midnight), time.time_ns())
        except (sqlite3.Error, OSError, ValueError) as error:
            problem = access_notice(error, "任务记录暂时无法读取")
    else:
        problem = "当前没有启用持久任务记录"
    metrics, tasks = summarize(rows, config, now, cancellable)
    metrics["notice"] = problem
    metrics["incomplete"] = incomplete
    return metrics, tasks


def task_detail(store, data, task):
    if not identifier(task["id"]):
        raise ValueError("任务编号无效")
    zone = ZoneInfo(data["display_timezone"])
    page = query(store.path.parent / ".runtime/local-trace", view="trace", root=task["id"], limit=500,
                 account=data["wechat_account"], room=task["room"], policy_file=store.path, require_policy=True,
                 budget=DASHBOARD_BUDGET)
    if not page["rows"]:
        if problem := page_notice(page):
            raise ValueError(problem)
        raise ValueError("任务不存在、已过期或所属群已停用")
    rows = page["rows"]
    names = model_names(read_key(store.path.parent / ".runtime/local-trace"), data)
    return {"task": task, "events": event_details(rows, zone), "truncated": page["truncated"],
            "incomplete": page["status"] == "partial", "pending_write": page["status"] == "pending_write",
            **evidence(rows, names, zone)}


def event_details(rows, zone):
    events = []
    for row in rows:
        f, kind = row["fields"], row["kind"]
        stage = STAGES.get(kind.partition(".")[0], "任务")
        labels = [LABELS[v] for key in ("mode", "stage", "medium", "role", "tool", "status", "state", "reason")
                  if (v := f.get(key)) in LABELS]
        title = STEPS.get(kind, stage)
        event = {"time": timestamp(row["occurred_ns"], zone), "stage": stage, "kind": kind,
                 "key_step": kind in STEPS or f.get("status") == "failed",
                 "message": " · ".join(dict.fromkeys([title, *labels])),
                 "facts": {k: v for k, v in f.items() if k in EVENT_FACTS and v is not None}}
        if f.get("duration_ns") is not None:
            event["duration_ms"] = round(f["duration_ns"] / 1e6)
        if observed(f, "lock_wait_ns") is not None:
            event["lock_wait_ms"] = round(f["lock_wait_ns"] / 1e6)
        events.append(event)
    return events
