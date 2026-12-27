"""用冻结的输入逐段重算。只调用框架里的确定性规则，不创建机器人或发送端。"""
import json
from collections import defaultdict
from contextvars import Context
from types import SimpleNamespace

from wxbot_framework.conversation.answer_material import ROUTING, material_needs
from wxbot_framework.conversation.dialogue import Dialogue
from wxbot_framework.conversation.evidence_answer import extract_references
from wxbot_framework.conversation.mention_tools import strip_links
from wxbot_framework.conversation.public_search import web_blocked
from wxbot_framework.conversation.utterance import CHAT, DETAIL, QA, classify_tier, plan_utterance
from wxbot_framework.diagnostics.task_evidence import ACK, REASONS
from wxbot_framework.integrations.jev import JevClient
from wxbot_framework.integrations.llm import LLMFormatError

from . import VERSION


TIERS = {CHAT: "闲聊", QA: "普通问答", DETAIL: "详细答复"}
ROUTES = {"recent": "近期点评", "profile": "人物详析", "fact": "定向查找", "research": "群内取材", "on_demand": "按需"}
HISTORY = {"topic": "群内话题", "person": "成员原话", "bot": "机器人原话", "none": "不查原话", "": "不查原话"}


def _step(title, before, after, *, fixed=False):
    return {"title": title, "before": before, "after": after, "fixed": fixed}


def _one(rows):
    return rows[0] if len(rows) == 1 else None


def _intent_label(route, history, public):
    return " · ".join((route, HISTORY[history], "需核实公开资料" if public else "不查公开资料"))


def _intent(state, criteria, scores, generation):
    """仅当框架根据原请求重建出相同判断题时，才能原样代入当时的分数。"""
    def recorded(request, questions, *, timeout):
        if request != state or criteria != {k: dict(type="choice", instructions=q, criteria=c)
                                            for k, (q, c) in questions.items()}:
            raise ValueError("判据或输入已变化")
        answers = {k: {"probabilities": v} for k, v in scores.items()}
        return {k: JevClient._choice_result(answers, k, c) for k, (_, c) in questions.items()}

    history = [{"speaker_name": item["发言人"], "text": item["内容"]} for item in state["提问前的群聊"]]
    snapshot = SimpleNamespace(history=history, speaker_name=state["当前请求人"], generation=generation)
    prior = state.get("同一人的上一轮")
    previous = SimpleNamespace(question=prior["问题"], text=prior["已发回答"], quote_generation=generation,
                               quote=state.get("同人上一条已回复消息当时的明确引用"),
                               research_scope=state.get("上轮实际取材范围")) if prior else None
    # 不继承当前请求的诊断上下文，避免 material_needs 把回放写成新事件。
    result = Context().run(material_needs, SimpleNamespace(choices=recorded),
                           state["这轮要回答的问题"], snapshot, state.get("明确引用"), previous)
    if result.route == "未判定":
        return None
    if result.source_ready:
        return "沿用上一条引用" if result.previous_quote else "仅用眼前材料"
    return _intent_label(result.route, result.history, result.public)


def _routing(events, limits):
    front = _one(events["front.snapshot"])
    if not front:
        return
    data = front["data"]
    query = data.get("当前提问")
    if query:
        yield _step("当前提问（固定）", query, query, fixed=True)
    if data.get("引用原文"):
        quote = "：".join(filter(None, (data.get("引用作者"), data["引用原文"])))
        yield _step("引用原文（固定）", quote, quote, fixed=True)
    setting = data.get("联网")
    if setting:
        yield _step("联网工具开关（固定）", setting, setting, fixed=True)
    # public.bind 在应用工具开关之前采集；引用中的请求也可能没有本轮授权。
    bound = _one([r for r in events["public.bind"] if not r.get("parent")])
    authorized = not web_blocked(query) if query else None
    if bound and "allowed" in bound["fields"] and authorized is not None:
        yield _step("本条提问的联网授权", "通过" if bound["fields"]["allowed"] else "未通过",
                    "通过" if authorized else "未通过")
    route = _one(events["front.route"])
    if route and "allowed" in route["fields"] and setting in ("开启", "关闭"):
        blocked = "工具已关闭" if setting == "关闭" else "本条未获准联网"
        before = "具备联网条件" if route["fields"]["allowed"] else blocked
        after = blocked
        if setting == "开启":
            after = {True: "具备联网条件", False: blocked, None: None}[authorized]
        yield _step("本轮联网条件", before, after)

    intent = _one(events["front.intent"])
    if not intent:
        return
    fields = intent["fields"]
    before = {"prior_quote": "沿用上一条引用", "given": "仅用眼前材料"}.get(fields.get("reason"))
    if fields.get("route") in ROUTES and fields.get("phase") in HISTORY:
        before = _intent_label(ROUTES[fields["route"]], fields["phase"], fields["selected"])
    if before is None:
        return
    calls = events["model.attempt"]
    starts = {r["subject"]: r["data"] for r in calls if r["fields"].get("status") == "started" and r.get("subject")}
    matches = []
    for call in calls:
        data = starts.get(call.get("subject"), {})
        if call["fields"].get("status") != "returned" or not call["data"].get("判断分数"):
            continue
        try:
            scores = json.loads(call["data"]["判断分数"])
            if ROUTING.keys() <= scores.keys():
                matches.append((json.loads(data["判断输入"]), json.loads(data["判据"]), scores))
        except (KeyError, json.JSONDecodeError):
            continue
    after = None
    match = _one(matches)
    if match and match[0].get("这轮要回答的问题") == query:
        after = _intent(*match, front["fields"].get("version"))
    if after is None:
        limits.append("取材判断缺少可配对的原始输入、判据或分数，或当前判据已变化。")
    yield _step("取材意图（应用权限前）", before, after)


def _drafts(events, begins, limits):
    returns = {}
    for call in events["model.attempt"]:
        fields = call["fields"]
        if (call.get("parent") and fields.get("mode") == "generation" and fields.get("stage") == "write"
                and fields.get("status") == "returned"):
            returns[call["parent"]] = call["data"].get("模型返回")
    for number, row in enumerate(events["writer.draft"], 1):
        begin = begins.get(row["subject"])
        raw = returns.get(row["subject"])
        before = row["data"].get("候选答复")
        after = None
        if raw and begin:
            try:
                text = Dialogue._reply_text(raw)
                if begin["fields"].get("selected"):
                    text, _ = extract_references(text)
                if begin["data"].get("允许语音") == "开启" and text.startswith(("【语音】", "[语音]", "【文字】", "[文字]")):
                    limits.append("候选含语音插件标记，后续沿用冻结时的处理结果。")
                elif text:
                    after = text
                else:
                    limits.append("当前规则清理依据标记后没有正文。")
            except LLMFormatError:
                limits.append("当前规则拒绝了格式异常的模型返回。")
        else:
            limits.append("缺少与候选对应的撰写现场或模型返回，未推测新候选。")
        yield _step(f"第 {number} 稿候选答复", before, after)


def _part(text, mentioned):
    prefix = "艾特" if mentioned else "普通文字"
    return f"{prefix} · 正文 {len(text)} 字 · {len(text.encode('utf-8'))} 字节\n{text}"


def _segments(parts, plan, mention, remaining):
    # 原序号包含此前已交付的语音段。普通文字缺段时保留缺口，不能把后续段往前挪。
    offset = remaining["fields"].get("ordinal", 0) if remaining else 0
    recorded = {part["fields"].get("ordinal", offset + i) - offset: part for i, part in enumerate(parts)}
    planned = dict(enumerate(plan.parts)) if plan else {}
    if recorded or planned:
        yield _step("记录到的文字分段 / 当前计划", f"{len(recorded)} 段" if recorded else None,
                    f"{len(planned)} 段" if plan else None)
    for index in sorted(recorded.keys() | planned.keys()):
        before = after = None
        part = recorded.get(index)
        if part and (content := part["data"].get("本段文字")):
            before = _part(content, part["fields"]["mentioned"])
        if index in planned:
            after = _part(planned[index], mention and (index == 0 or plan.at_all))
        yield _step(f"第 {index + 1} 段正文", before, after)


def _selection(row, events, begins, limits):
    data, fields = row["data"], row["fields"]
    selected = data.get("选用答复")
    plan = next((r for r in events["writer.delivery_plan"] if r["event_id"] == fields.get("link_ref")), None)
    rules = plan["data"] if plan else {}
    original = rules.get("清理前内容")
    if original and rules.get("清理链接") in ("开启", "关闭"):
        text = (strip_links(original) or original) if rules["清理链接"] == "开启" else original
        yield _step("选用答复（清理链接后）" if rules["清理链接"] == "开启" else "选用答复（保留链接）", selected, text)
    else:
        text = selected
        if selected:
            yield _step("选用答复（固定）", selected, selected, fixed=True)
    ref = row["subject"]
    parts = [r for r in events["writer.part"] if r.get("parent") == ref]
    remaining = _one([r for r in events["writer.remaining"] if r.get("parent") == ref])
    if remaining:
        text = remaining["data"].get("剩余文字")
        yield _step("语音回退后的剩余文字（固定）", text, text, fixed=True)
    elif not parts and events["voice.synthesis"]:
        limits.append("语音未见转文字的记录，未生成文字分段。")
        return
    tier = data.get("分段档位")
    if rules.get("按提问分档") == "开启":
        front = _one([r for r in events["front.snapshot"] if r["fields"].get("revision") == fields.get("revision")])
        begin = begins.get(plan.get("parent"))
        detail = begin and begin["data"].get("详细答复")
        query = front and front["data"].get("当前提问")
        if query and detail in ("开启", "关闭"):
            tier = classify_tier(query, detail=detail == "开启")
        else:
            limits.append("缺少对应轮次的提问或详细答复设置，沿用当时分档。")
    budget = data.get("正文字节预算")
    if not text or tier not in TIERS or not budget or data.get("艾特") not in ("开启", "关闭"):
        limits.append("缺少选用正文、分档、艾特设置或正文字节预算，未重算分段。")
        plan = None
    else:
        plan = plan_utterance(text, tier, byte_budget=int(budget))
        yield _step(f"文字分档 · 正文预算 {budget} 字节", TIERS.get(data.get("分段档位")), TIERS[tier])
        if plan.gated:
            limits.append("当前闲聊分段会检查插话，离线计划列出全部段落，不模拟群友插话。")
    yield from _segments(parts, plan, data.get("艾特") == "开启", remaining)


def _deliveries(events):
    receipts = defaultdict(list)
    for kind in ("delivery.attempt", "delivery.confirmation", "delivery.server_ack"):
        for row in events[kind]:
            if row.get("parent") and row["fields"].get("role") == "answer":
                receipts[row["parent"]].append(row["fields"].get("status"))
    for row in events["delivery.request"]:
        fields = row["fields"]
        if fields.get("role") != "answer":
            continue
        statuses = receipts[row["subject"]]
        if "server_ack_only" in statuses:
            status = "服务端已确认"
        elif ACK.intersection(statuses):
            status = "后台已确认提交"
        elif statuses:
            status = REASONS.get(statuses[-1], "提交结果未知")
        else:
            status = "提交请求失败" if fields.get("status") == "failed" else "未见提交回执"
        medium = {"text": "文字", "voice": "语音", "image": "图片"}.get(fields.get("medium"), "消息")
        if fields.get("byte_size") is not None:
            status += f" · 整条 {fields['byte_size']} 字节"
        content = row["data"].get("提交内容")
        yield _step(f"{medium}答复的提交记录", status + ("\n" + content if content else ""), None, fixed=True)


def replay(snapshot):
    """左列只读冻结证据，右列按各步骤当时的输入重算，缺证据保留空值。"""
    scene = snapshot["scene"]
    sections = {(item["event"], item["kind"]): {s["label"]: s["value"] for s in item["sections"]}
                for item in scene["items"] if scene["state"] == "visible"}
    events = defaultdict(list)
    for row in snapshot["rows"]:
        kind = row["kind"]
        events[kind].append({**row, "data": sections.get((row["event_id"], kind), {})})
    limits = ["逐步复用冻结输入、模型返回、判断分数和工具结果。未调用外部模型、工具或插件，未连接微信。",
              "右侧文字仅为离线计划。左侧提交确认来自后台，收件方收到的时间另看微信记录。"]
    if scene["partial"]:
        limits.append("冻结现场有截断或缺项，仅对照保留下来的内容。")
    begins = {r["subject"]: r for r in events["writer.begin"]}
    steps = list(_routing(events, limits))
    steps.extend(_drafts(events, begins, limits))
    for row in events["writer.selected"]:
        steps.extend(_selection(row, events, begins, limits))
    steps.extend(_deliveries(events))
    if not sections:
        limits.append("没有可用的冻结原文，无法重算正文。")
    if not events["writer.selected"]:
        limits.append("未记录选用答复，未将候选稿或提交内容代作定稿。")
    if snapshot["flow"].get("outcome"):
        steps.append(_step("任务结果", snapshot["flow"]["outcome"], None, fixed=True))
    return dict(baseline=snapshot["version"], candidate=VERSION, steps=steps, limits=list(dict.fromkeys(limits)))

def evaluate(snapshot):
    """批量回归只返回可复算项的计数，原文、备注和判断输入不进入目录。"""
    steps = [s for s in replay(snapshot)["steps"] if not s["fixed"]]
    paired = [s for s in steps if s["before"] is not None and s["after"] is not None]
    return dict(compared=len(paired), changed=sum(s["before"] != s["after"] for s in paired),
                missing=len(steps) - len(paired), incomplete=snapshot["scene"]["partial"] or snapshot["incomplete"])
