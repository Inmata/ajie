"""Helium low 仅生成合成题的接话文案。执行 python -m tools.acceptance.notices --helium-low。"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from threading import Event
from time import monotonic, monotonic_ns

from tools.acceptance.gateway import HELIUM_LOW, configured_ports, monitor_gateway, reconcile_billing
from tools.acceptance.report import quantiles
from tools.acceptance.run import billing_rows, route_audit, write_json
from tools.notice_eval import BOT, ROOM, USER, Boundary, Turn
from wxbot_framework.conversation.status_replies import STATUS_SECONDS, StatusReplies
from wxbot_framework.integrations.llm import LLMClient, LLMError
from wxbot_framework.integrations.reply_budget import ReplyBudget
from wxbot_framework.sdk import Message, PluginContext

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / ".runtime/eval-inputs/helium.json"
OUTPUT = ROOT / ".runtime/ack-real1"
MAX_CALLS = 16
CURRENT_CASE = ContextVar("notice_case", default=None)


@dataclass(frozen=True)
class Case:
    name: str
    task: str
    question: str
    facts: dict


# 只传入虚构的问题和程序能确认的状态。近期短句由前面各轮实际返回的文案构成。
WEB = {"公开查询进度": "本次公开搜索已经发起，正在等待结果"}
HISTORY = {"本群取材受理": "已收到问题，正在翻本群历史记录"}
IMAGE = {"生图受理": "已收到本次绘图要求"}
CASES = (
    Case("gallery", "web", "雾桥天文馆周四还开夜场吗？你帮我看眼新公告。", WEB),
    Case("ferry", "web", "外面说桃壳岛的蓝线渡船改到六点收班了，能查下有没有这回事吗？", WEB),
    Case("picnic", "history", "野餐到底定的榆树坡还是石榴亭，往群里翻翻最后怎么说的。", HISTORY),
    Case("prop", "history", "谁上回说能借出一只纸龙头？我找不到那条消息了。", HISTORY),
    Case("kite", "edit", "把风筝尾巴改成橘红，别动屋檐上那只麻雀。", IMAGE),
    Case("title", "edit", "海报下面那行小字去掉，标题跟日期就留原样。", IMAGE),
    Case("garden", "create", "想看一只穿雨靴的河狸在屋顶种薄荷，画成铅笔画行吗？", IMAGE),
    Case("waiting", "queue", "给我画张下雪天的车票，票上别写站名。", {"生图受理": "已接单，前面还有生图任务"}),
    Case("rendering", "render", "做张小刺猬捧着一颗大梨的贴纸。", {"生图受理": "生图服务已接单，正在生成"}),
    Case("no-verdict", "failure", "那蓝线渡船到底几点收班？", {
        "结果": "这轮等待模型回复超时，未取得可发送的正文；最后阶段为写回复",
        "联网": "本机能检索公开资料。这轮已发起检索，现已结束，没有可交付的核实结论。"}),
    Case("no-image", "failure", "刚才那张车票画出来了吗？", {"结果": "等待生图超时，已停止等待；远端结果未知"}),
)


def millis(start):
    return round((monotonic_ns() - start) / 1_000_000)


class Calls:
    """接现有网关计量。只保留响应编号用于内存对账，不导出配置、会话和账号。"""
    capture_http = False
    gateway_name = "Magpie"
    gateway_usage = "live"

    def __init__(self, client):
        self.client = client
        self.events = []
        self.attempts = []
        self.finished = Event()
        self.finished.set()
        self.blocked = False

    def block(self, key, reason):
        self.blocked = True

    def emit(self, key, kind, *, start_ns, **fields):
        fields.pop("_request_session", None)
        self.events.append(dict(case_id=key, kind=kind, duration_ms=millis(start_ns), **fields))

    def complete_text(self, system, user, **options):
        if self.blocked or len(self.attempts) >= MAX_CALLS:
            raise LLMError("达到试验上限或发现路由异常")
        self.finished.clear()
        start = monotonic_ns()
        call = {"case_id": CURRENT_CASE.get()}
        self.attempts.append(call)
        try:
            call["draft"] = self.client.complete_text(system, user, **options)
            return call["draft"]
        except LLMError as error:
            call["error"] = type(error).__name__
            raise
        finally:
            call["elapsed_ms"] = millis(start)
            self.finished.set()


def compose_case(case, writer, ctx, calls, recent):
    """只计从进入 compose 到返回候选的时间。未进入微信发送路径。"""
    token = CURRENT_CASE.set(case.name)
    message = Message(case.question, ROOM, sender_id=USER, receiver_id=BOT, is_group=True)
    judge_events = []
    ctx._jev = Boundary(lambda kind, **fields: judge_events.append(kind), None)
    ctx._jev.start(Turn(case.question, ""))
    image = "生图受理" in case.facts
    final = case.task == "failure"
    count = len(calls.attempts)
    start = monotonic_ns()
    budget = ReplyBudget(monotonic(), STATUS_SECONDS)
    if final:
        budget = ReplyBudget(budget.arrived, budget.answer_until - budget.arrived)
    try:
        text = writer.compose(message, ctx, case.facts, question=case.question,
                              personality=ctx.personality(message), guard=nullcontext,
                              budget=budget, recent=() if final else recent,
                              receipt_deadline=budget.deadline if image else None)
        elapsed = millis(start)
        # 翻群记录的口吻生成独立限时。过时的 HTTP 仍须结束、对账，不能和下一题重叠。
        calls.finished.wait()
    finally:
        CURRENT_CASE.reset(token)
    attempts = calls.attempts[count:]
    return dict(id=case.name, task=case.task, question=case.question, facts=case.facts,
                purpose="status" if final else "progress", candidate=text,
                compose_ms=elapsed, first_candidate_ms=elapsed if text else None,
                deadline_ms=round((budget.deadline - budget.arrived) * 1000),
                attempts=attempts, extra_calls=max(0, len(attempts) - 1),
                offline_reviews=len(judge_events), sent=False)


def reconcile(cases, calls, ledger):
    measured = list(reconcile_billing(calls.events, ledger))
    audit = route_audit({"notices": measured}, HELIUM_LOW)
    safe = []
    for call in measured:
        key = call.get("response_id")
        event = {field: call.get(field) for field in (
            "case_id", "duration_ms", "request_sha256", "pinned_route", "status", "model", "served_model",
            "provider", "reasoning_effort", "tier_sent", "tier_served", "gateway_tries", "usage", "cost_usd")}
        event["response_sha256"] = sha256(key.encode()).hexdigest() if key else None
        event["bill_matched"] = "cost_source" in call
        event["route_verified"] = call.get("status") == "ok" and HELIUM_LOW.verified(call)
        safe.append(event)
    for case in cases:
        model = [e for e in safe if e["case_id"] == case["id"]]
        case["http_calls"] = len(model)
        case["verified"] = (len(model) == len(case["attempts"]) > 0
                            and all(e["route_verified"] and e["bill_matched"] for e in model))
        if not case["candidate"]:
            case["outcome"] = "late" if any(a.get("draft") and a["elapsed_ms"] > case["compose_ms"]
                                            for a in case["attempts"]) else "no_candidate"
        elif not case["verified"]:
            case["outcome"] = "unverified"
        else:
            case["outcome"] = "composed"
    complete = (len(cases) == len(CASES) and audit["valid"]
                and 0 < len(safe) == len(calls.attempts) <= MAX_CALLS
                and all(case["outcome"] == "composed" for case in cases))
    progress = [c for c in cases if c["purpose"] == "progress"]
    return dict(measurement="进入接话生成至返回候选，包含离线判断。未发送微信，未运行外部任务。", complete=complete,
                calls=len(safe), extra_calls=sum(c["extra_calls"] for c in cases), route_audit=audit,
                progress_cases=len(progress), progress_ms=quantiles([c["first_candidate_ms"] for c in progress]),
                cost_usd=sum(e["cost_usd"] for e in safe) if all(e["cost_usd"] is not None for e in safe) else None,
                cases=cases, gateway=safe)


def run():
    configured_ports(CONFIG)
    client = LLMClient.from_file(CONFIG)
    if client.model != HELIUM_LOW.model or client.chat_reasoning_effort != HELIUM_LOW.effort:
        raise ValueError("本机专用配置未固定为 Helium low")
    OUTPUT.mkdir(exist_ok=False)
    calls = Calls(client)
    ctx = PluginContext("notice_check", {}, None, ())
    ctx._llm = calls
    rows, recent = [], []
    started = monotonic()
    with ExitStack() as stack, (OUTPUT / "candidates.jsonl").open("x", encoding="utf-8") as stream:
        monitor_gateway(stack, calls, CURRENT_CASE, {}, route=HELIUM_LOW)
        writer = StatusReplies(ctx.logger)
        stack.callback(writer.close)
        for case in CASES:
            if calls.blocked or len(calls.attempts) >= MAX_CALLS:
                break
            row = compose_case(case, writer, ctx, calls, tuple(recent[-2:]))
            rows.append(row)
            if row["candidate"]:
                recent.append(row["candidate"])
            print(json.dumps(row, ensure_ascii=False), file=stream, flush=True)
            print(case.name, row["compose_ms"], "ms", len(row["attempts"]), "次", flush=True)
    try:
        ledger = billing_rows(monotonic() - started)
        ledger_error = None
    except (OSError, subprocess.SubprocessError) as error:
        ledger, ledger_error = [], type(error).__name__
    result = reconcile(rows, calls, ledger)
    if ledger_error:
        result["ledger_error"] = ledger_error
    write_json(OUTPUT / "result.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--helium-low", action="store_true", required=True, help="仅用已批准的固定网关和脚本内虚构题")
    parser.add_argument("--out", type=Path, default=OUTPUT, help="新建的本机验收目录")
    OUTPUT = parser.parse_args().out
    report = run()
    print("主模型调用", report["calls"], "路由核对", report["route_audit"]["valid"])
    raise SystemExit(0 if report["complete"] else 1)
