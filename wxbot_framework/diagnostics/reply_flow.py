"""已授权的单条任务事件 → 后台处理流程。提交回执和发起人微信记录分开。"""
from __future__ import annotations

from collections import defaultdict

from .dashboard import CANCELLED, FAILED, LABELS, STAGES, STEPS, mention_queue_full
from .search_trace import lookup_summary
from .speech_trace import LANGUAGE, speech_summary
from .task_evidence import (
    ACK, ACK_EVENTS, PURPOSES, TOKENS, TOOLS, Submissions, observed, request_key, timestamp,
)


_TITLES = {
    **STEPS, "ingress.decision": "接收处理", "plugin.queue": "插件排队", "plugin.callback": "执行插件",
    "delivery.observation": "核对收发方向", "delivery.link": "匹配本机提交", "delivery.link_set": "核对提交记录",
    "front.snapshot": "提问与引用", "writer.context": "上下文、档案和记忆", "writer.memory_input": "带入的记忆",
    "writer.memory_item": "读取记忆条目", "public.bind": "绑定可公开查询的主题", "public.anchor": "确定查询主题",
    "front.address": "识别点名", "front.quote": "核对引用", "front.vote": "判断选项",
    "front.reference": "引用判据", "front.audience": "判断对谁说", "front.decision": "选择回应方式",
    "front.intent": "判断取材需求", "front.history_vote": "群内取材判据", "front.public_vote": "判断是否联网",
    "front.plan": "拟定回复方式", "front.adopt": "采用回复方式", "front.override": "调整回复方式",
    "front.route": "确定取材范围", "front.addition": "判断补充消息", "front.merged": "合并新要求",
    "front.coverage": "核对记录范围", "front.provenance": "记录达到上限", "front.recovery": "判断补发意图",
    "reply.interrupt": "回复中断", "reply.research": "申请深查名额", "reply.saved": "保留未确认分段",
    "reply.recovery": "核对补发条件", "reply.recovered": "补发检查结束", "reply.tail": "核对剩余分段",
    "reply.fallback": "取用备用答复", "reply.closed": "结束本轮处理", "reply.cancel": "请求取消",
    "plan.begin": "安排工具调用", "plan.available": "可用工具", "plan.item": "计划调用",
    "plan.checked": "核对调用计划", "plan.close": "工具规划结束", "public.project": "核对外发查询",
    "public.invoke": "发起联网搜索", "public.close": "搜索结果",
    "public.skip": "跳过联网查询", "public.followup": "关联本次追问",
    "public.authorized": "联网授权", "public.review": "复核公开资料", "history.row": "候选记录",
    "history.chosen": "选用的记录", "history.scope": "查找范围", "history.query": "查询群聊",
    "history.stats": "群聊统计", "writer.attempt": "开始撰写", "writer.message": "带入的消息",
    "writer.source": "带入的资料", "writer.checked": "核对依据", "writer.draft": "生成候选答复",
    "writer.claim": "核对陈述", "writer.completeness": "核对完整性", "writer.review": "复核答复",
    "writer.rejection": "答复未通过", "writer.citation": "引用资料", "writer.selected": "选定答复",
    "writer.delivery_plan": "投递前整理", "writer.remaining": "语音回退后待发文字",
    "writer.part": "发送文字分段", "writer.submission": "文字分段返回", "voice.plan": "安排语音分段",
    "voice.reserve": "判断是否用语音", "voice.part": "语音分段结果", "voice.submit": "语音提交结果",
    "voice.worker": "本机合成进程", "voice.sample": "语音片段尝试", "voice.fallback": "语音回退",
    "voice.encode": "转换语音格式", "voice.encoded": "语音编码完成", "image.dispatch": "安排图片请求",
    "image.delivery": "图片提交结果", "image.worker_end": "图片任务结束", "image.accept": "受理图片任务",
    "status.candidate": "拟定状态说明", "status.review": "复核状态说明", "status.discard": "放弃状态说明",
}
_WORDS = {
    "sender_excluded": "发言人不在插件可用范围内",
    "speaker_label": "候选答复带有内部发言编号", "fabrication_claim": "缺少指责他人编造的依据",
    **LABELS, "plugins": "分发到插件", "cold_plugins": "分发到冷处理插件", "maintenance_group": "维护群处理",
    "no_plugin_dispatch": "未分发给插件", "history_inserted": "已记入历史", "history_failed": "历史写入失败",
    "history_not_inserted": "未写入历史", "learn_notified": "已通知学习", "revoke": "撤回消息",
    "silent": "决定不接话", "unknown": "未知", "inactive": "插件未启用", "full": "队列已满",
    "following": "同一发言者排队", "exhausted": "本轮执行结束", "ready": "准备就绪", "ended": "结束",
    "unconsumed": "停止排队，未执行", "stopped": "服务已停止",
    "cold": "转冷处理", "claimed": "相同提问仍在处理中", "expired_at_accept": "受理时已超时",
    "withdrawn": "原消息已撤回", "new_input": "收到新要求", "snapshot": "上下文已更新",
    "shutdown": "服务停止", "call_budget": "调用次数已用完", "answered_early": "提前答复",
    "initial": "首次撰写", "rewrite": "改写", "retry": "重试", "approved": "复核通过",
    "same_draft": "沿用原稿", "other_or_modified": "另选或修改", "no_calls": "本轮未调用工具",
    "booked": "调用已登记", "unavailable": "不可用", "invalid_result": "结果无效", "allowed": "允许",
    "not_projected": "未发起外部查询", "web_blocked": "联网受限", "resumed": "已补发剩余内容",
    "no_new_copy": "未新增副本", "unverified": "尚未核实", "text_tail": "余下内容转文字",
    "validation": "参数校验", "ledger": "登记发送结果", "session": "连接核对", "guard": "发送条件核对",
    "send_lock": "等待发送锁", "prepare": "提交准备", "interval": "发送间隔未到", "random": "随机抽取",
    "observation_unverified": "来源未核实", "bridge_observation": "收到微信回调", "server_ack_derived": "来自服务器回执",
    "structural": "消息中的艾特", "current": "本轮提问", "complete": "完成", "new": "新消息",
    "disabled": "已关闭", "busy": "正在忙", "warmup": "正在预热", "attempt": "尝试", "incomplete": "不完整",
    "delivery_unknown": "提交结果未知", "identified": "取得消息编号", "needs_input": "等待补充信息",
    "next": "下一步", "source": "来源", "scope": "取材范围", "public": "联网查询", "history": "群内取材",
    "available_source": "已有材料", "continue_history": "继续取材", "quote_audience": "引用对象",
    "ref": "引用消息", "authority": "权限", "handoff": "转交", "amend": "补充", "correction": "纠正",
    "yes": "是", "no": "否", "none": "无", "use": "采用", "bot": "机器人", "row": "消息",
    "recent": "近期点评", "profile": "人物详析", "research": "群内取材", "fact": "定向查找",
    "on_demand": "按需", "given": "已提供材料", "prior_quote": "前文引用", "lookup": "另行查找",
    "direct": "直接点名", "votes": "选项得分", "questions": "判据", "messages": "消息", "sources": "资料",
    "other": "其他", "topic": "话题", "person": "人物", "material": "材料", "ambient": "群内闲聊",
    "clarify": "追问", "create": "生成图片", "edit": "编辑图片", "song": "点歌", "same": "同一话题",
    "independent": "独立话题", "restricted": "受限回复", "mixed": "综合取材", "ordinary": "普通答复",
    "song_any": "随机点歌", "song_list": "查看歌单", "ask_song": "询问曲名", "ask_asset": "询问素材",
    "ask_region": "询问区域", "ask_spec": "询问要求", "paused": "暂停", "legacy": "沿用原流程",
    "image_input": "图片输入", "text_input": "文字输入", "field_input": "指定字段", "safe_text": "文字回应",
    "picture_relation": "图片关联", "image_detail": "图片细节", "image_resume": "续办图片任务",
    "present": "当前内容", "asset": "素材", "image_picture": "图片本身", "image_words": "图中文字",
    "image_provide": "提供图片", "image_delegate": "代选图片", "image_revise_sources": "调整图片来源",
    "image_status": "图片进度", "image_cancel": "取消图片", "image_new": "新建图片", "image_replace": "替换图片",
    "delegate": "代选", "provide": "提供", "confirm": "确认", "other_option": "未记录具体选项",
    "delivery_status": "核对分段发送记录", "search_status": "询问搜索进度", "wait_status": "追问等待时间",
    "topic_missing": "缺少可公开查询的主题", "planned": "准备查询", "running": "查询中",
}
_PLUGINS = {
    "mention_chat": "艾特对话", "chat_records": "聊天记录", "chat_summary": "群聊总结",
    "stickers": "表情", "repeat": "自动加一", "voice_reply": "语音回复", "voice_recognition": "语音识别",
    "vision": "识图", "web_search": "联网搜索", "image_generation": "图片生成", "song_request": "点歌",
    "memory_recall": "记忆检索", "memory_learning": "记忆学习", "personality": "群人格", "cold_reply": "冷处理",
    "scheduled_chat": "定时消息", "proactive_chat": "主动发言", "member_identity": "成员身份",
    "knowledge": "知识库", "id_responder": "查询编号", "echo": "回声", "idiom_chain": "成语接龙",
    "fixture": "测试插件",
}
_FACTS = {
    "stage": "环节", "role": "用途", "medium": "形式", "mode": "模式", "phase": "阶段",
    "action": "动作", "route": "取材方式", "choice": "选项", "reason": "原因", "state": "结果", "status": "状态",
    "score": "得分", "probability": "概率", "threshold": "阈值", "gap": "分差", "margin": "分差门槛",
    "selected": "选中", "allowed": "允许", "accepted": "接受", "automatic": "自动", "fallback": "回退",
    "submitted": "提交标记", "confirmed": "已确认", "ready": "就绪", "cached": "使用缓存",
    "is_self": "发自本账号", "mentioned": "艾特", "quoted": "含引用", "directed": "明确指向", "competing": "另有指向",
    "complete": "完整", "truncated": "已截断", "attempt": "尝试序号", "batch": "批次",
    "revision": "修订号", "chars": "字数", "count": "数量", "total": "总数", "kept": "保留数",
    "returned": "返回数", "actual": "实际调用数", "limit": "上限", "timeout_ms": "超时设置（毫秒）",
    "delay_ms": "设定等待（毫秒）", "byte_size": "字节数", "duration_ms": "媒体时长（毫秒）",
}
_TOKEN_LABELS = dict(zip(TOKENS, ("输入用量", "输出用量", "缓存读取", "缓存写入")))
_CANCEL = CANCELLED | {"snapshot", "new_input", "withdrawn", "requested_cancel", "cancel"}
_FAIL = FAILED | {"failed", "error", "full", "queue_full", "interrupted", "shutdown", "queue_stopped",
                  "queue_expired", "expired_at_accept", "call_budget", "judge_error", "invalid_result",
                  "invalid", "no_answer", "no_result", "no_material", "empty", "history_failed", "connection"}
_SKIP = {"sender_excluded", "silent", "duplicate", "claimed", "requested_silence", "inactive", "skipped", "not_projected",
         "no_plugin_dispatch", "no_calls", "interval", "rejected", "disabled", "discarded"}
_WAIT = {"enqueued", "queued", "pending", "confirmation_pending", "unconfirmed", "sending", "waiting"}
_UNCERTAIN = {"unknown", "submit_unknown", "unverified", "delivery_unknown", "unavailable"}
_DISPATCH = {"plugins", "cold_plugins", "maintenance_group"}
_VOLUMES = {"writer.message", "writer.source", "writer.memory_item", "history.row", "history.chosen",
            "writer.citation", "public.chosen", "plan.available", "plan.item", "front.vote"}


def _pair(row):
    """仅用生产者明确携带的调用、分段或排队标识。相邻事件不一定属于同一次操作。"""
    kind, f, ref = row["kind"], row["fields"], row.get("subject")
    if kind in {"model.attempt", "vision.attempt", "plugin.callback"}:
        if f.get("status") != "cached":
            return kind, f.get("plugin") if kind == "plugin.callback" else ref, f.get("status") == "started"
    elif kind == "slow.job" and f.get("state") in {"queued", "started", "unconsumed"}:
        return kind, ref, f["state"] == "queued"
    elif kind in {"image.queued", "image.start"}:
        return "image.queued", ref, kind == "image.queued"
    elif kind in {"image.submit", "image.read", "image.result", "image.attempt_error"}:
        return "image.request", f.get("link_ref"), kind in {"image.submit", "image.read"}
    elif kind in {"writer.begin", "writer.draft", "writer.failed"}:
        return "writer.begin", row.get("parent") if kind == "writer.failed" else ref, kind == "writer.begin"
    elif kind in {"voice.synthesis", "voice.synthesized"}:
        return "voice.synthesis", ref, kind == "voice.synthesis"
    elif kind in {"writer.part", "writer.submission", "plan.call", "plan.result"}:
        start = "plan.call" if kind.startswith("plan.") else "writer.part"
        return start, ref if kind == start else row.get("parent"), kind == start
    elif kind in {"public.invoke", "public.close"}:
        return "public.invoke", row.get("parent") if kind == "public.invoke" else ref, kind == "public.invoke"


def _groups(rows):
    groups, opening, details = [], {}, {}
    for row in rows:
        kind, f, run = row["kind"], row["fields"], row.get("run")
        if kind in _VOLUMES and row.get("parent"):
            key = run, kind, row["parent"], f.get("position") if kind == "front.vote" else None, f.get("phase")
            if key in details:
                details[key].append(row)
                continue
            details[key] = [row]
            groups.append(details[key])
            continue
        group = [row]
        link = _pair(row)
        if link and link[1]:
            key = run, *link[:2]
            if link[2]:
                opening[key] = group
            elif begin := opening.pop(key, None):
                begin.append(row)
                continue
        groups.append(group)
    return groups


def _status(end, pending):
    kind, f = end["kind"], end["fields"]
    codes = {f.get(key) for key in ("status", "state", "reason")}
    if kind == "image.worker_end":
        codes.add(f.get("stage"))
    if codes & _CANCEL or kind == "reply.cancel" or kind == "slow.job" and codes & {"stopped", "unconsumed"}:
        return "cancelled"
    if kind == "voice.fallback" or kind in {"voice.reserve", "reply.research"} and f.get("accepted") is False:
        return "skipped"
    if (codes & _FAIL or kind in {"image.error", "image.attempt_error", "writer.failed", "reply.interrupt"}
            or kind == "voice.synthesized" and f.get("ready") is False
            or kind == "plan.close" and f.get("complete") is False):
        return "failed"
    if codes & _SKIP or kind in {"front.stop", "status.discard", "writer.rejection"}:
        return "skipped"
    if codes & _WAIT:
        return "pending"
    if (codes & _UNCERTAIN or pending or kind == "writer.submission" and f.get("submitted") is False
            or kind in ACK_EVENTS and not codes & ACK):
        return "unknown"
    return "ok"


def _describe(group, names):
    row, end = group[0], group[-1]
    kind, f = row["kind"], {**row["fields"], **end["fields"]}
    lane = STAGES.get(kind.partition(".")[0], "任务")
    title = _TITLES.get(kind, lane)
    pair = _pair(row)
    open_call = len(group) == 1 and pair and pair[2]
    status = _status(end, open_call)
    facts = []

    def add(label, value):
        if value is not None:
            facts.append({"label": label, "value": str(value)})

    if kind == "ingress.decision":
        title = _WORDS.get(f.get("reason"), title)
    elif kind == "delivery.observation":
        lane = "后台接收"
    elif kind == "writer.context":
        add("可见发言条数", f.get("count"))
        add("记忆条数", f.get("total"))
    if kind == "model.attempt":
        purpose = PURPOSES.get(f.get("stage")) or _WORDS.get(f.get("mode"), "模型调用")
        title = "模型 · " + purpose
        add("请求模型", names.get(f.get("model_ref"), "未识别" if f.get("model_ref") else "未记录"))
        add("返回模型", names.get(f.get("actual_model_ref"), "未识别" if f.get("actual_model_ref") else "未记录"))
        for key, label in _TOKEN_LABELS.items():
            count = observed(f, key)
            add(label, count if count is not None else "未记录")
    if plugin := _PLUGINS.get(f.get("plugin")):
        title += " · " + plugin
        add("插件", plugin)
    if kind in _VOLUMES:
        if kind == "front.vote":
            title += " · " + _WORDS.get(f.get("phase"), "其他判据")
            for i, item in enumerate(group, 1):
                option = item["fields"]
                choice = _WORDS.get(option.get("choice"), "选项")
                score = option.get("score")
                add(f"{i}. {choice}", score if score is not None else "未记录")
        elif kind in {"plan.available", "plan.item"}:
            add("工具", "、".join(TOOLS.get(r["fields"].get("tool"), "其他工具") for r in group))
        else:
            add("本次记录数", len(group))
        add("总数", f.get("total"))
        return lane, title, status, "已记录" if status == "ok" else "记录不全", facts

    if tool := TOOLS.get(f.get("tool")):
        title += " · " + tool
        add("工具", tool)
    if kind in ACK_EVENTS | {"delivery.request", "delivery.server_ack"}:
        title += " · " + _WORDS.get(f.get("role"), "用途未知")
        if observed(f, "ordinal") is not None:
            add("提交尝试", f["ordinal"])
            add("重试", "是" if f["ordinal"] > 1 else "否")
        wait = observed(f, "lock_wait_ns")
        if wait is not None:
            add("等待发送锁（毫秒）", round(wait / 1e6))
    elif kind == "voice.sample":
        ordinal = observed(f, "ordinal")
        if ordinal is not None:
            title += f" · 第 {ordinal} 段" if ordinal else " · 整句重读"
        add("读法", LANGUAGE.get(f.get("mode"), "未记录"))
        add("采样种子", f.get("position"))
        add("裁剪后采样数", f.get("kept"))
    elif observed(f, "ordinal") is not None and kind.startswith(("writer.", "voice.", "reply.")):
        add("分段序号", f["ordinal"] + 1)
        if kind == "writer.part":
            title += f" · 第 {f['ordinal'] + 1} 段"
    if f.get("reason") in {"retry", "initial", "rewrite"} or f.get("edge") == "retries":
        add("重试", "是" if f.get("reason") == "retry" or f.get("edge") == "retries" else "否")
    if kind in {"front.route", "front.intent"}:
        add("选择联网", _boolean(f.get("selected")))
    for key, label in _FACTS.items():
        value = f.get(key)
        if (value is None or key == "selected" and kind in {"front.route", "front.intent"}
                or kind == "writer.context" and key in {"count", "total"}):
            continue
        if isinstance(value, str):
            value = _WORDS.get(value)
        elif type(value) is bool:
            value = _boolean(value)
        elif type(value) is float:
            value = f"{value:g}"
        add(label, value)
    if kind == "voice.worker":
        detail = {"warmup": "音色已就绪" if f.get("ready") else "开始等待预热",
                  "sent": "已交给本机合成", "timeout": "等待合成超时",
                  "returned": "收到合成音频" if f.get("ready") else "未获得音频"}.get(f.get("stage"), "合成进程记录")
    elif kind == "voice.sample":
        detail = {"candidate": "生成候选音频" if f.get("kept") else "未保留可听片段",
                  "failed": "片段合成失败", "retry": "未自然结束", "too_long": "音频过长"}.get(f.get("status"), "结果未记录")
    elif kind == "public.bind" and f.get("chars") == 0:
        detail = "没有提取到可公开查询的主题"
    elif kind == "plan.begin" and f.get("count") == 0:
        detail = "没有可用工具"
    elif kind == "front.coverage" and f.get("complete") is True:
        status, detail = "ok", "记录齐全"
    elif kind == "voice.synthesis" and "ready" in f:
        detail = "已合成" if f["ready"] else "没有生成音频"
    elif kind == "slow.job" and len(group) > 1 and f.get("state") == "started":
        detail = "排队结束，开始处理"
    elif kind == "image.queued" and len(group) > 1:
        detail = "排队结束，开始处理图片"
    elif open_call:
        detail = "仅有开始记录，未见结束"
    elif f.get("cached") is True:
        detail = "已复用缓存"
    else:
        parts = [_WORDS.get(f.get(key)) for key in ("action", "route", "reason", "state", "status")]
        detail = " · ".join(dict.fromkeys(p for p in parts if p)) or {
            "ok": "已记录", "failed": "失败", "skipped": "已跳过", "cancelled": "已取消",
            "pending": "等待结果", "unknown": "结果未知",
        }[status]
    return lane, title, status, detail, facts


def _boolean(value):
    if type(value) is bool:
        return "是" if value else "否"


def _interval(group):
    """起止均来自同一运行期的单调时钟。语音时长、超时设置和预设等待均非实际耗时。"""
    row, end = group[0], group[-1]
    kind, f = row["kind"], end["fields"]
    start = observed(f, "start_ns")
    duration = observed(f, "duration_ns")
    if kind in ACK_EVENTS:
        return observed(f, "boundary_ns"), None
    if start is not None:
        return start, duration
    if len(group) > 1 and kind not in _VOLUMES:
        left, right = row["monotonic_ns"], end["monotonic_ns"]
        if right >= left:
            return left, duration if duration is not None else right - left
    if duration is not None:
        return None, duration
    if kind in {"plugin.callback", "model.attempt", "vision.attempt"} and f.get("status") not in {"started", "cached"}:
        return None, None
    return row["monotonic_ns"], None


def _gaps(nodes, elapsed):
    if elapsed is None:
        return []
    intervals = sorted((n["start_ms"], n["duration_ms"]) for n in nodes
                       if n["start_ms"] is not None and n["duration_ms"])
    covered, gaps = 0, []
    for start, duration in intervals + [(elapsed, 0)]:
        if start > covered:
            gaps.append(dict(start_ms=covered, duration_ms=start-covered))
        covered = max(covered, start + duration)
    return gaps


def _nodes(rows, names, zone, relative, receipt):
    nodes, index, refs, votes = [], {}, {}, defaultdict(list)
    queues, callbacks = {}, {}
    ingress = dispatch = None
    for group in _groups(rows):
        row, end = group[0], group[-1]
        run, kind, f = row.get("run"), row["kind"], row["fields"]
        subject, parent = row.get("subject"), row.get("parent")
        lane, title, status, detail, facts = _describe(group, names)
        start, duration = _interval(group)
        parents = []
        for ref in (parent, f.get("link_ref") if kind == "writer.selected" or f.get("edge") in {"consumes", "retries"} else None):
            if ref and (run, ref) in refs:
                parents.append(refs[run, ref])
        if kind in {"front.intent", "front.decision"} and subject:
            parents.extend(votes.pop((run, subject), ()))
        if subject and kind in {"reply.closed", "writer.begin", "voice.submit", "voice.part", "plan.checked",
                                "plan.close", "image.worker_end", "delivery.server_ack", "delivery.confirmation"}:
            if (run, subject) in refs:
                parents.append(refs[run, subject])
        position = len(nodes)
        ident = f"n{position + 1}"
        plugin = f.get("plugin")
        if row is receipt:
            ingress = ident
        elif kind in {"ingress.decision", "delivery.observation"} and ingress and receipt.get("run") == run:
            parents.append(ingress)
            if f.get("reason") in _DISPATCH:
                start, duration = _interval([receipt, row])
                dispatch = ident
        elif kind == "plugin.queue" and plugin and f.get("status") == "enqueued":
            queues[run, plugin] = position
            if dispatch and receipt.get("run") == run:
                parents.append(dispatch)
        elif kind == "plugin.callback" and plugin and f.get("status") == "started":
            callbacks[run, plugin] = row, ident
            queued = queues.pop((run, plugin), None)
            if queued is not None:
                wait = nodes[queued]
                parents.append(wait["id"])
                stop = relative(row, start)
                if wait["start_ms"] is not None and stop is not None and stop >= wait["start_ms"]:
                    wait.update(duration_ms=stop-wait["start_ms"], status="ok", detail="已出队")
        elif kind == "reply.accept" and (run, "mention_chat") in callbacks:
            callback, source = callbacks.pop((run, "mention_chat"))
            parents.append(source)
            start, duration = _interval([callback, row])

        offset = relative(row, start)
        length = None
        if duration is not None:
            length = round(duration / 1e6) if offset is None else relative(row, start+duration) - offset
        anchor = receipt if offset is not None else row
        wall = anchor["occurred_ns"]
        if start is not None:
            wall += start - anchor["monotonic_ns"]
        events = [r["event_id"] for r in group if r.get("event_id")]
        node = dict(id=ident, events=events, parents=list(dict.fromkeys(parents)), lane=lane, title=title,
                    status=status, detail=detail, facts=facts, at=timestamp(wall, zone),
                    start_ms=offset, duration_ms=length)
        nodes.append(node)
        for event in group:
            index[id(event)] = node
            if event.get("event_id"):
                refs[run, event["event_id"]] = ident
        if kind in {"front.vote", "front.history_vote", "front.public_vote", "front.audience", "front.reference"} and parent:
            votes[run, parent].append(ident)
        if subject:
            refs[run, subject] = ident
        if kind == "image.dispatch" and f.get("link_ref"):
            refs[run, f["link_ref"]] = ident
        if kind in {"image.submit", "image.read"} and (run, f.get("link_ref")) in refs:
            node["parents"].append(refs[run, f["link_ref"]])

    # 同一类请求也能并行，按实际重叠分道，不用时间先后来推断父子关系。
    lanes = defaultdict(list)
    timed = (n for n in nodes if n["start_ms"] is not None and n["duration_ms"])
    for node in sorted(timed, key=lambda n: n["start_ms"]):
        ends = lanes[node["lane"]]
        track = next((i for i, end in enumerate(ends) if end <= node["start_ms"]), len(ends))
        if track == len(ends):
            ends.append(0)
        ends[track] = node["start_ms"] + node["duration_ms"]
        if track:
            node["lane"] += f" · {track + 1}"
    return nodes, index


def _deliveries(rows, index, submissions):
    """同一请求的重试共用一个分段。迟到的确认修正待确认状态，服务端回执不重复算正文。"""
    acks, requests = submissions.acks, {}
    expected, closed, interrupted, saved = 0, False, False, 0
    voice_left, spoken = {}, 0
    retry, retried = None, False
    running, senders, returned = set(), set(), set()
    foreground = False
    stopped, failure, cancelled, dispatch = "", "", "", ""
    refused = ""
    for row in rows:
        if submissions.receipt and row.get("run") != submissions.receipt.get("run"):
            continue
        kind, f = row["kind"], row["fields"]
        subject = row.get("subject")
        role, state, reason = f.get("role"), f.get("state"), f.get("reason")
        node = index[id(row)]
        run = row.get("run")
        if kind == "plugin.callback" and f.get("plugin"):
            callback = run, f["plugin"]
            if f.get("status") == "started":
                running.add(callback)
            else:
                running.discard(callback)
                if f.get("status") == "returned":
                    returned.add(callback)
        if kind in {"delivery.request", "delivery.attempt"} and role == "answer":
            senders.update(c for c in running if c[0] == run)
        if kind in ACK_EVENTS and role == "answer":
            key = request_key(row)
            requests[key] = f.get("status")
            if retry and key != retry and f.get("status") in ACK and f.get("medium") == "text":
                retried = True
        elif kind == "delivery.request" and role == "answer" and subject:
            requests[request_key(row)] = "failed" if node["status"] == "failed" else "unknown"
        if kind in {"reply.accept", "slow.job", "image.queued", "front.exit", "reply.closed"}:
            foreground = True
        if kind in {"reply.interrupt", "reply.closed", "front.exit", "image.worker_end"} and node["status"] == "cancelled":
            cancelled = node["detail"]
        if kind == "front.exit":
            expected = max(expected, observed(f, "count") or 0)
            interrupted = state in {"interrupted", "failed"}
            closed = not interrupted and reason in {"complete", "answered_early"}
        elif kind == "reply.closed" and reason in {"submitted", "complete"}:
            closed = True
        elif kind == "image.worker_end" and f.get("stage") in {"submitted", "complete"}:
            closed = True
        elif kind == "reply.saved":
            saved = observed(f, "count") or 1
            expected = max(expected, spoken + (observed(f, "ordinal") or 0) + saved)
        elif kind == "reply.tail" and f.get("offset") == 0 and saved:
            # 旧记录没有分段标识。只有明确未投递的唯一请求，才可由这次从原段开始的补发消解。
            failed = [key for key, status in requests.items() if status == "not_submitted" and key not in acks
                      and submissions.piece(key) == key]
            retry = failed[0] if len(failed) == 1 else None
            retried = False
        elif kind == "reply.recovered" and state in {"resumed", "no_new_copy"}:
            if retried and state == "resumed":
                requests.pop(retry, None)
            closed = True
            interrupted, saved = False, 0
        elif kind == "writer.remaining":
            spoken = observed(f, "ordinal") or 0
        elif kind == "voice.plan" and observed(f, "count"):
            voice_left[run, subject] = f["count"]
        elif kind == "voice.part" and observed(f, "count"):
            if f.get("status") == "text_tail":
                voice_left.pop((run, subject), None)
                spoken = observed(f, "ordinal") or 0
                expected = max(expected, spoken + 1)
            elif f.get("status") == "submitted" and f.get("ordinal") == f["count"]-1:
                voice_left.pop((run, subject), None)
                expected, closed = max(expected, f["count"]), True
            else:
                voice_left[run, subject] = f["count"]
        if kind in {"plugin.queue", "plugin.callback", "ingress.decision"}:
            if node["status"] in {"skipped", "failed", "cancelled"}:
                dispatch = f"{node['title']} · {node['detail']}"
                if kind == "plugin.queue" and submissions.receipt and mention_queue_full(
                        f, submissions.receipt["fields"].get("mentioned")):
                    refused = dispatch
            continue
        if kind in {"front.stop", "reply.cancel", "reply.interrupt", "front.exit", "reply.closed", "slow.job",
                    "image.worker_end"} and node["status"] in {"skipped", "failed", "cancelled"}:
            stopped = node["detail"] if node["detail"] != "已记录" else node["title"]
            if state == "interrupted":
                stopped = "分段发送中断"
        if node["status"] == "failed":
            failure = f"{node['title']} · {node['detail']}"

    answers = submissions.answers
    progress = [row for (_, role, _), row in acks.items() if role == "progress"]
    confirmed = {submissions.piece(key) for key in acks}
    pending = [status for key, status in requests.items() if submissions.piece(key) not in confirmed]
    expected = max(expected, max(voice_left.values(), default=0))
    if answers:
        direct = bool(senders) and senders <= returned and not foreground
        complete = ((closed or direct) and not submissions.missing_first and not interrupted and not saved and not pending and not cancelled
                    and len(answers) >= expected)
        result = f"正文已确认提交 {len(answers)} 段"
        if complete:
            result += "，已见收尾记录"
        elif cancelled:
            result += "，" + cancelled
        elif interrupted:
            result += "，后续分段中断" if stopped == "分段发送中断" else "，后续处理失败"
        elif pending or saved or expected > len(answers) or submissions.missing_first:
            result += "，其余分段未确认"
        else:
            result += "，完整性未知"
        return answers, progress, complete, result
    roles = {role for _, role, _ in acks}
    sent = [label for role, label in (("progress", "进度"), ("status", "状态说明"), ("repeat", "自动加一"))
            if role in roles]
    prefix = "已提交" + "、".join(sent) + "，" if sent else ""
    if cancelled:
        # 取消后返回的旧结果会被发送前检查挡下，保留原先的取消原因。
        return [], progress, False, prefix + cancelled + "，未见正文提交确认"
    if pending:
        reason = "正文提交失败" if all(state in {"failed", "not_submitted"} for state in pending) else "正文提交待核实"
    else:
        reason = "未见正文提交确认"
    if cause := stopped or failure or refused or dispatch:
        reason += " · " + cause
    return [], progress, False, prefix + reason


def build_flow(rows, names, zone):
    """从 query 的单任务结果构建 TraceFlow；绝对标记时间锚定在后台收件时刻。"""
    submissions = Submissions(rows)
    receipt = submissions.receipt
    markers, warnings = [], []
    origin = receipt["monotonic_ns"] if receipt else None

    def relative(row, ns):
        if receipt and row.get("run") == receipt.get("run") and ns is not None and ns >= origin:
            return round((ns-origin)/1e6)

    nodes, index = _nodes(rows, names, zone, relative, receipt)
    answers, progress, complete, outcome = _deliveries(rows, index, submissions)

    def mark(row, kind, title, *, boundary=False):
        ns = observed(row["fields"], "boundary_ns") if boundary else row["monotonic_ns"]
        ms = relative(row, ns)
        if ms is not None:
            at = timestamp(receipt["occurred_ns"] + ns - origin, zone)
            markers.append(dict(kind=kind, title=title, at=at, ms=ms, node=index[id(row)]["id"]))
        elif boundary:
            warnings.append(title + "缺少可配对的提交时刻")
        return ms

    first_ms = complete_ms = elapsed = None
    if not receipt:
        warnings.append("缺少后台接收记录，无法计算相对时间")
    else:
        mark(receipt, "start", "后台接收")
        same = [r for r in rows if relative(r, r["monotonic_ns"]) is not None]
        if len(same) < len(rows):
            warnings.append("存在其他运行期或早于收件的记录，未跨时钟计算耗时")
        if len(same) > 1:
            last = max(reversed(same), key=lambda r: r["monotonic_ns"])
            elapsed = mark(last, "last", "最后记录")
    for notice in progress:
        mark(notice, "progress", "进度提交确认", boundary=True)
    if answers:
        if submissions.first:
            first_ms = mark(submissions.first, "first", "首答提交确认", boundary=True)
        elif submissions.missing_first:
            warnings.append("已有更早的正文分段，缺少首答提交回执")
        else:
            warnings.append("首答提交确认缺少可配对的提交时刻")
        if complete:
            complete_ms = mark(answers[-1], "complete", "全部正文提交确认", boundary=True)
        elif len(answers) > 1 or submissions.missing_first:
            mark(answers[-1], "last", "末次正文提交确认", boundary=True)
    if any(n["detail"] == "仅有开始记录，未见结束" for n in nodes):
        warnings.append("有调用只记录了开始，耗时未知")
    if any(r["fields"].get("truncated") or r["kind"] == "front.coverage" and r["fields"].get("complete") is False
           for r in rows):
        warnings.append("部分判据或资料记录不完整")
    gaps = _gaps(nodes, elapsed)
    if gaps:
        warnings.append(f"有 {sum(g['duration_ms'] for g in gaps)} 毫秒未定位")
    markers.sort(key=lambda m: (m["ms"], m["kind"] == "last"))
    return dict(nodes=nodes, gaps=gaps, markers=markers, elapsed_ms=elapsed, first_ms=first_ms,
                diagnosis=lookup_summary(rows, index, submissions), speech=speech_summary(rows, index, submissions),
                complete_ms=complete_ms, outcome=outcome, warnings=list(dict.fromkeys(warnings)))
