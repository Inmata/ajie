"""从任意一条后台任务打开回复追踪。只向经过授权的本机管理会话提供现场。"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import sqlite3
import time
from zoneinfo import ZoneInfo

from wxbot_framework.diagnostics.dashboard import (
    DASHBOARD_BUDGET, STEPS, SUMMARY_EVENTS, SUMMARY_FILTER, access_notice, authorized_dashboard, page_notice, summarize, summary_rows,
)
from wxbot_framework.diagnostics.reader import DB, query
from wxbot_framework.diagnostics.recorder import LIVE
from wxbot_framework.diagnostics.reply_archive import add_excerpts, read_fragments
from wxbot_framework.diagnostics.reply_flow import build_flow
from wxbot_framework.diagnostics.schema import identifier
from wxbot_framework.diagnostics.task_evidence import timestamp
from . import trace_cases


PAGE = 40
TITLE = {
    **STEPS, "front.snapshot": "当前提问、引用和能力", "writer.begin": "本次使用的人格和资料",
    "writer.context": "写答复时的上下文", "writer.draft": "模型答复整理后", "writer.delivery_plan": "发送前整理", "writer.selected": "选用的答复",
    "writer.remaining": "语音转文字剩余内容", "writer.part": "分段正文", "image.generate": "生成图片",
    "delivery.request": "提交给微信的内容",
}
ACTIONS = {"trace_catalog", "trace_detail", "trace_mark", "trace_observe", "trace_export", "trace_replay", "trace_evaluate"}


def _recent(db, rooms, names, data, zone, before, window, first_requests):
    if not rooms:
        return [], None
    now = time.time_ns()
    scopes = ",".join("?" * len(rooms))
    kinds = ",".join("?" * len(SUMMARY_EVENTS))
    visible = f"""expires_ns>? AND scope IN ({scopes}) AND kind IN ({kinds})
                  AND scope NOT IN (SELECT scope FROM retired)
                  AND (kind!='ingress.received' OR (json_extract(fields,'$.mentioned')=1
                       AND coalesce(json_extract(fields,'$.is_self'),0)=0))"""
    filters = (now, *rooms, *SUMMARY_EVENTS)
    if window:
        roots = db.execute(f"""SELECT root,min(position) AS first FROM events WHERE {visible}
                         GROUP BY root HAVING first<? AND min(occurred_ns)>=? AND min(occurred_ns)<?
                         ORDER BY first DESC LIMIT ?""", (*filters, before, *window, PAGE + 1)).fetchall()
    else:
        # 从游标向前找够一页。只认每条回复首个可见事件，长回复的后续分段不会占据前页。
        roots = db.execute(f"""SELECT root,position FROM events AS e NOT INDEXED
                         WHERE position<? AND {visible}
                         AND NOT EXISTS (SELECT 1 FROM events INDEXED BY e_root
                                         WHERE root=e.root AND position<e.position AND {visible})
                         ORDER BY position DESC LIMIT ?""", (before, *filters, *filters, PAGE + 1)).fetchall()
    if not roots:
        return [], None
    selected = [root for root, _ in roots[:PAGE]]
    marks = ",".join("?" * len(selected))
    records = db.execute(f"""SELECT occurred_ns,monotonic_ns,root,kind,scope,fields,subject,parent,run,event_id
                           FROM events INDEXED BY e_root WHERE root IN ({marks}) AND {SUMMARY_FILTER}
                           AND expires_ns>? ORDER BY position""", (*selected, *SUMMARY_EVENTS, now))
    _, tasks = summarize(summary_rows(records, rooms, names, first_requests), data, datetime.now(zone))
    order = {root: i for i, root in enumerate(selected)}
    return sorted(tasks, key=lambda t: order[t["id"]]), roots[PAGE-1][1] if len(roots) > PAGE else None


def _catalog(db, directory, rooms, names, data, zone, body):
    before = body.get("before") or 2**63 - 1
    if type(before) is not int or not 0 < before < 2**63:
        raise ValueError("无效的翻页位置")
    room = body.get("room")
    if room:
        rooms = {scope: name for scope, name in rooms.items() if name == room}
    window = None
    if body.get("day"):
        try:
            selected = date.fromisoformat(body["day"])
            midnight = datetime.combine(selected, datetime.min.time(), zone)
            window = tuple(int(d.timestamp()) * 10**9 for d in (midnight, midnight + timedelta(days=1)))
            if not 0 <= window[0] < window[1] < 2**63:
                raise ValueError
        except (TypeError, ValueError, OverflowError, OSError):
            raise ValueError("请选择可用的追踪日期") from None
    reveal = body.get("reveal") is True and data["logs"].get("capture_scene", False)
    if body.get("saved") is True:
        tasks, cursor = trace_cases.saved_page(
            directory, rooms, before, PAGE, window or (0, 2**63 - 1), reveal, zone)
    else:
        first_requests = {} if reveal else None
        tasks, cursor = _recent(db, rooms, names, data, zone, before, window, first_requests)
        if reveal:
            add_excerpts(directory, tasks, rooms, first_requests)
    incomplete = bool(db.execute("SELECT 1 FROM runs WHERE pruned OR coverage_unknown LIMIT 1").fetchone())
    return {"tasks": tasks, "next_before": cursor, "notice": "", "incomplete": incomplete}


def _scene(directory, rows, enabled, reveal):
    items, partial, state = [], False, "off"
    if enabled:
        items, partial = read_fragments(directory, rows, reveal=reveal)
        state = "missing" if not items else "visible" if reveal else "hidden"
        live = LIVE.get(directory)
        if live and live.scene_problem:
            partial = True
    if not reveal:
        items = []
    for item in items:
        item["title"] = TITLE.get(item["kind"], "现场记录")
    return {"items": items, "state": state, "partial": partial}


def _live(store, directory, data, room, scope, root, zone, names, reveal, fallback):
    cursor, rows, version = None, [], "未知版本"
    incomplete = pending = False
    while True:
        page = query(directory, view="trace", root=root, limit=500, scope=scope, cursor=cursor,
                     account=data["wechat_account"], room=room, policy_file=store.path,
                     require_policy=True, budget=DASHBOARD_BUDGET)
        if not page["rows"]:
            if problem := page_notice(page):
                raise ValueError(problem)
            if fallback:
                return fallback
            raise ValueError("这条回复已过期或不在当前群的记录中")
        rows.extend(page["rows"])
        for run in page["watermarks"]:
            if run["run"] == rows[0]["run"] and run["build"] != "unknown":
                version = run["build"]
            incomplete |= bool(run["coverage_unknown"] or run["tail"] == "unknown" or run.get("problem"))
            pending |= run["tail"] == "pending_write"
        incomplete |= page["status"] == "partial" or bool(page["gaps"] or page["coverage_limits"])
        cursor = page.get("next_cursor")
        if not cursor or len(rows) >= 2500:
            incomplete |= page["truncated"]
            break
    summary = ((r["occurred_ns"], r["monotonic_ns"], r["root"], r["kind"], r["scope"],
                r["fields"], r["subject"], r["parent"], r["run"], r["event_id"]) for r in rows
               if r["kind"] in SUMMARY_EVENTS or r["kind"] == "plugin.queue")
    _, tasks = summarize(summary_rows(summary, {scope: room}, names), data, datetime.now(zone))
    if not tasks:
        raise ValueError("这条记录没有可查看的回复任务")
    task = tasks[0]
    flow = build_flow(rows, names, zone)
    scene = _scene(directory, rows, data["logs"].get("capture_scene", False), reveal)
    if not any(row["kind"] == "ingress.received" for row in rows):
        incomplete = True
    return dict(task=task, rows=rows, flow=flow, scene=scene, version=version,
                incomplete=incomplete, pending_write=pending)


def _related(db, scope, root, zone):
    """只认同一授权范围内的消息引用。时间只限制读取量，不能用来推断两轮有关。"""
    now = time.time_ns()
    kinds = "('reply.accept','public.followup','front.adopt')"
    active = db.execute(f"""SELECT occurred_ns,json_extract(fields,'$.target_ref') FROM events INDEXED BY e_root
                            WHERE root=? AND scope=? AND expires_ns>? AND kind IN {kinds}""",
                        (root, scope, now)).fetchall()
    refs = {target for _, target in active if identifier(target)}
    if not refs:
        return []
    window = 300 * 10**9
    marks = ",".join("?" * len(refs))
    rows = db.execute(f"""SELECT root,occurred_ns,kind,json_extract(fields,'$.reason'),json_extract(fields,'$.action')
                          FROM events INDEXED BY e_time
                          WHERE occurred_ns BETWEEN ? AND ? AND scope=? AND expires_ns>?
                          AND kind IN {kinds} AND json_extract(fields,'$.target_ref') IN ({marks})
                          ORDER BY occurred_ns,position""",
                      (min(v[0] for v in active)-window, max(v[0] for v in active)+window, scope, now, *refs))
    links = {}
    for task, at, kind, reason, action in rows:
        if not identifier(task):
            continue
        if kind == "front.adopt":
            if action not in ("delivery_status", "other_option"):
                continue
            title = "核对发送" if action == "delivery_status" else "关联回复"
        elif kind == "public.followup":
            title = {"retry": "要求重搜", "wait_status": "追问等待", "search_status": "询问进度"}.get(reason, "关联查询")
        else:
            title = "原提问"
        if kind != "reply.accept" or task not in links:
            links[task] = dict(id=task, time=timestamp(at, zone), title=title)
    return list(links.values()) if root in links and len(links) > 1 else []


def _detail(snapshot, record, reveal, note, related):
    scene = snapshot["scene"]
    if not reveal and scene["state"] == "visible":
        scene = {**scene, "state": "hidden", "items": []}
    task = {**snapshot["task"], **{k: record[k] for k in ("label", "todo", "frozen_at")}}
    return dict(task=task, related=related, record=record if note else {**record, "note": ""},
                flow=snapshot["flow"], scene=scene, incomplete=snapshot["incomplete"],
                pending_write=snapshot["pending_write"])


def _operate(store, action, body):
    data = store.load()
    directory = store.path.parent / ".runtime" / "local-trace"
    zone = ZoneInfo(data["display_timezone"])
    allowed = data["history_enabled"] and not data["daily_clear"] and data["logs"]["trace"]
    if not allowed or not (directory / DB).is_file():
        if action == "trace_catalog":
            return dict(tasks=[], next_before=None, incomplete=False,
                        notice="" if allowed else "请启用持久聊天记录和脱敏任务详情，并关闭每日清空")
        raise ValueError("当前没有可用的持久任务记录")
    room, root = body.get("room"), body.get("id")
    with authorized_dashboard(directory, store.path, data) as (db, rooms, names):
        if action == "trace_catalog":
            return _catalog(db, directory, rooms, names, data, zone, body)
        scope = next((s for s, name in rooms.items() if name == room), None)
        if not scope or not identifier(root):
            raise ValueError("请选择当前群的有效回复")
        reveal = data["logs"].get("capture_scene", False) and (
            action in {"trace_replay", "trace_evaluate"} or action == "trace_detail" and body.get("reveal") is True)
        record, snapshot, expires = trace_cases.read_saved(directory, scope, root, reveal, zone)
        if action == "trace_detail":
            related = _related(db, scope, root, zone)
    if action == "trace_evaluate":
        if record["label"] not in ("good", "issue") or not snapshot:
            raise ValueError("请选择已标为优秀或问题的冻结回复")
        if not reveal or not snapshot["scene"]["items"]:
            return dict(compared=0, changed=0, missing=0, incomplete=True)
        from .trace_replay import evaluate
        return evaluate(snapshot)
    if not record["frozen_at"]:
        capture = action == "trace_mark" and body.get("op") != "forget"
        snapshot = _live(store, directory, data, room, scope, root, zone, names, reveal or capture, snapshot)
        expires = min(r["expires_ns"] for r in snapshot["rows"])
    if not data["logs"].get("capture_scene", False):
        snapshot["scene"] = dict(items=[], state="off", partial=False)
    if action == "trace_detail":
        if "speech" not in snapshot["flow"]:
            snapshot["flow"] = build_flow(snapshot["rows"], names, zone)
        return _detail(snapshot, record, reveal, body.get("show_note") is True, related)
    if action == "trace_export":
        return trace_cases.export(directory, snapshot, record, zone)
    if action == "trace_replay":
        if not record["frozen_at"] or not snapshot["scene"]["items"]:
            raise ValueError("隔离回放需要已冻结的本机原文现场")
        from .trace_replay import replay
        return replay(snapshot)
    return trace_cases.annotate(directory, scope, root, record, snapshot, expires, action, body, zone)


def operate(runtime, action, body):
    try:
        with runtime.lock:
            return _operate(runtime.store, action, body)
    except (sqlite3.Error, OSError) as error:
        raise ValueError(access_notice(error, "回复记录暂时无法读写，请检查本机日志空间或稍后刷新")) from None
