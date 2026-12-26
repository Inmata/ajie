"""用离线替身核对旧人格题各场景入口，并可检查本地答卷的机械约束。"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from plugins.cold_reply.policy import SYSTEM as COLD_SYSTEM
from plugins._shared.voice import VOICE_PROMPT, voice_reply_format
from tools.evaluate_mention_quality import Capture, local_answers
from wxbot_framework.conversation.dialogue import Dialogue, SYSTEM
from wxbot_framework.conversation.members import ConversationSnapshot
from wxbot_framework.conversation.personality import PersonalityLLM, PersonalityState
from wxbot_framework.conversation.planner import generate_proactive
from wxbot_framework.memory.hourly import SYSTEM as HOURLY_SYSTEM

CASES = ROOT / "tests/fixtures/personality_cases.json"
NOW = datetime(2026, 11, 12, 13, tzinfo=timezone.utc)
KINDS = {"chat", "voice", "tools", "catch_up", "cold", "proactive", "hourly"}


def check_reply(case, replies):
    errors = []
    if not replies or not all(replies):
        return ["empty"]
    last, preference = voice_reply_format(replies[-1])
    if case.get("literal") and last != case["literal"]:
        errors.append("literal")
    if case["kind"] == "voice" and preference is not True:
        errors.append("voice_marker")
    if case.get("one_of") and last not in case["one_of"]:
        errors.append("exact_format")
    limit = case.get("max_chars") or (60 if case["kind"] == "chat" and not case.get("detail") else None)
    if limit and any(len(voice_reply_format(reply)[0]) > limit for reply in replies):
        errors.append("length")
    if any(piece not in last for piece in case.get("required", ())):
        errors.append("missing_fact")
    if any(piece not in last for piece in case.get("contains", ())):
        errors.append("missing_content")
    if case["kind"] in ("proactive", "hourly") and any(c in last for c in "@＠\r\n"):
        errors.append("proactive_format")
    return errors


def render(case, client):
    model = PersonalityLLM(client, PersonalityState("fictional@chatroom",
        supplement="口头禅：兄弟、急了、真的假的。群里经常互相调侃。"), current=lambda: True, for_reply=True)
    history = [{"role": role, "text": text} for role, text in case["context"]]
    replies = []
    for query in case["turns"]:
        rows = tuple({"received_at": NOW.isoformat(), "text": row["text"],
                      "speaker": "bot" if row["role"] == "assistant" else "P2" if row["role"] == "other" else "P1",
                      "speaker_name": "机器人" if row["role"] == "assistant" else "另一位群友" if row["role"] == "other" else "小栗",
                      "bot_generated": row["role"] == "assistant"} for row in history)
        if case["kind"] == "proactive":
            lines = tuple((len(rows) - i, row["speaker_name"], row["text"]) for i, row in enumerate(rows))
            reply = generate_proactive(model, lines, intent="reply_banter", target=len(lines) - 1,
                                       local_time="11-12 21:00（晚上）")
        elif case["kind"] == "hourly":
            recent = [{"time": row["received_at"], "name": row["speaker_name"],
                       "speaker": row["speaker"], "text": row["text"]} for row in rows]
            payload = {"recent": recent, "knowledge": [], "recent_topics": []}
            result = model.complete_json(HOURLY_SYSTEM, json.dumps(payload, ensure_ascii=False), max_tokens=1024)
            reply = result.get("text", "") if result.get("speak") else ""
        elif case["kind"] == "catch_up":
            reply = Dialogue(model, clock=lambda: NOW).catch_up(rows, query)
        elif case["kind"] == "cold":
            reply = model.complete_text(COLD_SYSTEM, "对方刚说：" + query, brief_persona=True, max_tokens=128)
        else:
            snapshot = ConversationSnapshot("fictional@chatroom", "2026-11-12", 0, "小栗", (), query,
                tuple(row for row in rows if not row["bot_generated"]), 0, rows, "P1", ())
            options = {}
            if case["kind"] in ("chat", "voice") and not case.get("detail"):
                options["system"] = SYSTEM + VOICE_PROMPT
            if case.get("evidence"):
                options["tool_results"] = [{"tool": "search", "ok": True, "text": case["evidence"]}]
            reply = Dialogue(model, clock=lambda: NOW).reply(snapshot, detail=case.get("detail", False), **options)
        replies.append(reply)
        history.extend([{"role": "user", "text": query}, {"role": "assistant", "text": reply}])
    return replies

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("all", "development", "holdout"), default="all")
    parser.add_argument("--answers", type=Path, help="本地答卷 JSON，键为题号，值为按轮次排列的正文数组")
    args = parser.parse_args(argv)
    try:
        cases = json.loads(CASES.read_text(encoding="utf-8"))["cases"]
        ids = {case["id"] for case in cases}
        if len(ids) != len(cases) or not all(ids):
            raise ValueError("人格题缺少编号或编号重复")
        if any(case["kind"] not in KINDS or case["split"] not in ("development", "holdout")
               or not case["expectation"] or not case["turns"] or not all(case["turns"]) for case in cases):
            raise ValueError("人格题缺少场景、分组、轮次或人工判据")
        cases = [case for case in cases if args.split == "all" or case["split"] == args.split]
        counts = Counter()
        for case in cases:
            capture = Capture()
            rendered = render(case, capture)
            if len(capture.calls) != len(case["turns"]) or not all(rendered):
                raise ValueError(f"{case['id']}：人格输入轮次未完成")
            counts[case["kind"]] += len(capture.calls)
        failures = {}
        if args.answers:
            answers = local_answers(args.answers, cases, lambda case: len(case["turns"]))
            failures = {case["id"]: errors for case in cases if (errors := check_reply(case, answers[case["id"]]))}
        print(json.dumps({"样本": len(cases), "离线渲染轮次": counts,
                          "机械约束失败": failures if args.answers else None, "语义": "待人工评阅"},
                         ensure_ascii=False))
        return int(bool(failures))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
