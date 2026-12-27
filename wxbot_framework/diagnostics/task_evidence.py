"""把同一任务内的匿名事件配对，只展示已记录的调用、结果和时间。"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime

from .schema import token


ACK = {"backend_submit_only", "server_ack_only"}
TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
PURPOSES = {"intent": "理解问题", "write": "生成答复", "local_history": "查记录",
            "history_scope": "判断取材范围", "vision": "识图", "public_search": "联网查证"}
TOOLS = {
    "history_stats": "群聊统计", "search_messages": "搜索消息", "read_profile": "查询档案",
    "summarize_person": "人物总结", "read_corrections": "读取纠正记录", "search_public": "联网搜索",
    "read_memory": "读取记忆", "find_people": "查找成员", "read_context": "查询上下文",
}
REASONS = {
    "timeout": "请求超时", "authorization": "授权失败", "format": "返回格式错误", "connection": "连接失败",
    "deadline": "本轮时间已用完", "invalid_reply": "答复格式异常", "blocked": "内容被拦截",
    "call_limit": "调用次数已用完", "queue_expired": "排队超时", "queue_full": "队列已满",
    "queue_stopped": "队列已关闭", "model_error": "模型调用失败", "judge_error": "判断模型出错",
    "snapshot_expired": "上下文已更新", "superseded": "已被新任务替代", "requested_cancel": "群友要求取消",
    "operator_cancelled": "管理员取消", "cancelled": "已取消", "interrupted": "处理中断",
    "not_submitted": "未提交", "submit_unknown": "提交结果未知", "confirmation_pending": "等待确认",
    "unconfirmed": "尚未确认", "expired": "已过期", "empty": "未返回内容", "invalid": "参数无效",
    "failed": "调用失败", "error": "发生错误", "no_answer": "未生成答复", "no_material": "未取得资料",
    "no_result": "未取得结果", "stopped": "任务已停止", "wall": "检索时间已用完", "budget": "检索预算已用完",
    "not_projected": "未发起外部查询", "not_installed": "缺少本地资源", "worker_failed": "后台处理失败",
    "requested_silence": "群友要求安静", "silent": "决定不接话", "duplicate": "重复请求",
}
OUTCOMES = {"result": "已取得结果", "obtained": "已取得图片", "pending": "等待生成",
            "cached": "已复用缓存", "returned": "调用已返回，内容未知", "started": "未见返回记录", **REASONS}


def timestamp(ns, zone):
    return datetime.fromtimestamp(ns / 1e9, zone).isoformat(timespec="milliseconds")


def model_names(key, config):
    """原模型名不落诊断库。只匹配本机配置中有相同匿名标识的名字。"""
    llm = config.get("llm", {})
    mention = config.get("plugins", {}).get("mention_chat", {})
    names = [llm.get("model"), llm.get("learning", {}).get("model"),
             llm.get("jev", {}).get("model"), mention.get("contextual_model")]
    return {token(key, "ref", f"{prefix}:{name}"): name for name in names
            if type(name) is str and 0 < len(name) <= 192 for prefix in ("requested-model", "observed-model")}


def observed(fields, key):
    value = fields.get(key)
    return value if type(value) is int and value >= 0 else None


def add_usage(usage, fields):
    for key in TOKENS:
        amount = observed(fields, key)
        if amount is not None:
            entry = usage.setdefault(key, {"tokens": 0, "reports": 0})
            entry["reports"] += 1
            entry["tokens"] += amount


ACK_EVENTS = {"delivery.attempt", "delivery.confirmation"}
FIRST_EVENTS = ("ingress.received", "delivery.request", "delivery.attempt", "delivery.confirmation",
                "writer.part", "writer.submission", "voice.part", "reply.saved", "reply.tail",
                "reply.recovered", "front.exit")


def request_key(row):
    ref = row.get("subject") if row["kind"] == "delivery.request" else row.get("parent") or row.get("subject")
    return row.get("run"), row["fields"].get("role"), ref or id(row)


def _prior_piece(row):
    """这些事件只有在先前至少一段已提交时才出现。提交时间早于它们的记录时间。"""
    kind, f = row["kind"], row["fields"]
    if kind in {"writer.part", "voice.part", "reply.saved", "reply.tail"} and observed(f, "ordinal"):
        return True
    return (kind == "writer.submission" and f.get("submitted") or
            kind == "voice.part" and f.get("status") == "submitted" or
            kind == "reply.tail" and f.get("confirmed") or
            kind == "front.exit" and observed(f, "count"))


class Submissions:
    """回执按请求去重。日志可能迟于后台的实际提交边界，首答只用后者计时。"""

    def __init__(self, rows):
        self.receipt = next((r for r in rows if r["kind"] == "ingress.received" and not r["fields"].get("is_self")), None)
        self.requests, self.acks = {}, {}
        for row in rows:
            if self.receipt and row.get("run") != self.receipt.get("run"):
                continue
            if row["kind"] == "delivery.request":
                self.requests[request_key(row)] = row
            elif row["kind"] in ACK_EVENTS and row["fields"].get("status") in ACK:
                self.acks.setdefault(request_key(row), row)
        self.answers = [r for (_, role, _), r in self.acks.items() if role == "answer"]
        self.first = None
        self.missing_first = False
        if not self.receipt or not self.answers:
            return
        origin = self.receipt["monotonic_ns"]
        if all((ns := observed(r["fields"], "boundary_ns")) is not None and ns >= origin for r in self.answers):
            self.answers.sort(key=lambda r: r["fields"]["boundary_ns"])
        head = self.answers[0]
        boundary = observed(head["fields"], "boundary_ns")
        if boundary is None or boundary < origin:
            return
        request = self.requests.get(request_key(head))
        part = request and request.get("parent")
        self.missing_first = bool(request and observed(request["fields"], "index")) or any(
            r.get("run") == head.get("run") and _prior_piece(r) and
            (origin <= r["monotonic_ns"] < boundary or
             part and r["kind"] == "writer.part" and r.get("subject") == part)
            for r in rows)
        if not self.missing_first:
            self.first = head

    def piece(self, key):
        """补发会更换请求编号，同一物理分段沿用操作编号和序号。"""
        request = self.requests.get(key)
        if request:
            f = request["fields"]
            if f.get("link_ref") and observed(f, "index") is not None:
                return *key[:2], f["link_ref"], f["index"]
        return key

    def first_answer_request(self):
        """只取首答对应的文字请求，不用后续段、状态说明或候选填空。"""
        if self.first and self.first.get("parent"):
            request = self.requests.get(request_key(self.first))
            if request and request["fields"].get("medium") == "text":
                return request["event_id"]
        return None


def _breakdown(start, end, spans):
    """首答前按实际时钟切片。并发时间只计一次，未覆盖的部分明确列出。"""
    changes = defaultdict(Counter, {start: Counter(), end: Counter()})
    for name, left, right in spans:
        if left is None or right is None or right <= start or left >= end or right <= left:
            continue
        changes[max(start, left)][name] += 1
        changes[min(end, right)][name] -= 1
    totals, active = Counter(), Counter()
    last = 0
    for now, delta in sorted(changes.items()):
        elapsed = round((now - start) / 1e6)
        if elapsed > last:
            label = "未定位" if not active else next(iter(active)) if len(active) == 1 else "并行处理"
            totals[label] += elapsed - last
        active += delta
        last = elapsed
    return [{"name": name, "duration_ms": value} for name, value in totals.items()]


def _interval(begin, end):
    if end:
        fields = end["fields"]
        start, duration = observed(fields, "start_ns"), observed(fields, "duration_ns")
        if start is not None and duration is not None:
            return start, start + duration, round(duration / 1e6)
        if begin:
            start = begin["monotonic_ns"]
            stop = end["monotonic_ns"]
            if stop >= start:
                return start, stop, round((duration if duration is not None else stop - start) / 1e6)
        return None, None, round(duration / 1e6) if duration is not None else None
    return None, None, None


def _model(begin, end, names, zone):
    row = begin or end
    f = (end or begin)["fields"]
    phase = "判断" if f.get("mode") == "judge" else "生成" if f.get("mode") == "generation" else "模型调用"
    return dict(time=timestamp(row["occurred_ns"], zone), requested=names.get(f.get("model_ref")),
                actual=names.get(f.get("actual_model_ref")), purpose=PURPOSES.get(f.get("stage"), phase),
                status=OUTCOMES.get(f.get("reason")) or ("已返回" if f.get("status") == "returned" else
                       "失败" if f.get("status") == "failed" else "未见返回记录"),
                **{k: observed(f, k) for k in TOKENS})


def _tool_event(row):
    """只将真正进入工具的动作计为尝试，计划和调度事件不重复计数。"""
    kind, f = row["kind"], row["fields"]
    subject, parent = row.get("subject"), row.get("parent")
    if kind == "public.invoke":
        return "联网搜索", parent
    if kind == "vision.attempt" and f.get("status") != "cached":
        return "识图", subject
    if kind == "plan.call" and f.get("tool") != "search_public":
        return TOOLS.get(f.get("tool"), "查资料"), subject
    if kind in ("image.submit", "image.read"):
        return ("生成图片" if kind == "image.submit" else "查询成图"), f.get("link_ref")
    if kind == "voice.synthesis":
        return "语音合成", subject
    return None


def evidence(rows, names, zone):
    models, tools, usage, spans = [], [], {}, []
    starts, ends, queue, history = {}, {}, {}, {}
    delivery = Submissions(rows)
    ingress = None
    for i, row in enumerate(rows):
        kind, f = row["kind"], row["fields"]
        mono, ref, parent = row["monotonic_ns"], row.get("subject"), row.get("parent")
        status = f.get("status")
        if kind == "ingress.received":
            ingress = row
        elif kind == "ingress.decision" and ingress and f.get("reason") in ("plugins", "cold_plugins", "maintenance_group"):
            spans.append(("接收至分发", ingress["monotonic_ns"], mono))
        elif kind == "delivery.request":
            spans.append(("提交消息", *_interval(None, row)[:2]))
        elif kind == "slow.job" and ref:
            if f.get("state") == "queued":
                queue[ref] = mono
            elif f.get("state") == "started":
                spans.append(("队列等待", queue.pop(ref, None), mono))
        elif kind == "image.queued" and ref:
            queue[ref] = mono
        elif kind == "image.start" and ref:
            spans.append(("队列等待", queue.pop(ref, None), mono))
        elif kind == "plugin.queue" and f.get("plugin") == "mention_chat" and status == "enqueued":
            queue["mention"] = mono
        elif kind == "plugin.callback" and f.get("plugin") == "mention_chat" and status == "started":
            spans.append(("队列等待", queue.pop("mention", None), mono))
            queue["accept"] = mono
        elif kind == "reply.accept":
            spans.append(("受理准备", queue.pop("accept", None), mono))
        elif kind in ("model.attempt", "vision.attempt") and status != "cached":
            key = ref or i
            if status == "started":
                starts[key] = row
            else:
                ends[key] = row
                starts.setdefault(key, None)
        elif kind == "history.read" and parent:
            history[parent] = f
        elif kind == "public.close" and not f.get("cached"):
            ends[ref] = row
        elif kind == "plan.result":
            ends[parent] = row
        elif kind in ("image.result", "image.attempt_error"):
            ends[f.get("link_ref")] = row
        elif kind == "voice.synthesized":
            ends[ref] = row
        elif kind == "plan.cached" or kind == "vision.attempt" or (kind == "public.close" and f.get("cached")):
            starts[i] = row
        elif event := _tool_event(row):
            starts[event[1] or i] = row

    for key, begin in starts.items():
        end = ends.get(key)
        row = begin or end
        kind, f = row["kind"], row["fields"]
        left, right, duration = _interval(begin, end)
        if kind == "model.attempt":
            model = _model(begin, end, names, zone)
            add_usage(usage, model)
            models.append({**model, "duration_ms": duration})
            spans.append(("模型调用", left, right))
            continue
        cached = kind in ("plan.cached", "public.close") or (kind == "vision.attempt" and f.get("status") == "cached")
        if cached:
            name = ("识图" if kind == "vision.attempt" else "联网搜索" if kind == "public.close" else
                    TOOLS.get(f.get("tool"), "查资料"))
            result = OUTCOMES["cached"]
        else:
            name, _ = _tool_event(row)
            final = end["fields"] if end else {}
            state = final.get("reason") or final.get("state") or final.get("status")
            if end and end["kind"] == "image.attempt_error":
                state = state or "failed"
            if end and end["kind"] == "voice.synthesized":
                state = "result" if final.get("ready") else "failed"
            result = OUTCOMES.get(state, "未见返回记录")
            if state == "returned" and key in history and observed(history[key], "returned") is not None:
                result = f"返回 {history[key]['returned']} 条消息"
            spans.append((name if name in {"语音合成", "生成图片", "查询成图", "联网搜索", "识图"} else "读资料",
                          left, right))
        tools.append(dict(name=name, result=result, cached=cached, duration_ms=duration,
                          time=timestamp(row["occurred_ns"], zone)))

    timing, first_at = [], None
    ingress, first = delivery.receipt, delivery.first
    if ingress and first:
        start, end = ingress["monotonic_ns"], observed(first["fields"], "boundary_ns")
        if end is not None and end >= start:
            first_at = timestamp(ingress["occurred_ns"] + end - start, zone)
            timing = _breakdown(start, end, spans)
    return dict(models=models, tools=tools, usage=usage, timing=timing, first_at=first_at)
