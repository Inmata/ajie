"""离线核对旧艾特质量题、请求渲染和已有答卷的机械约束。"""
import argparse
from datetime import datetime, time, timezone
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from plugins.mention_chat.reply_turn import wants_detail
from wxbot_framework.conversation.dialogue import Dialogue
from wxbot_framework.conversation.personality import PersonalityLLM, PersonalityState
from wxbot_framework.messaging.mentions import strip_at_labels
from wxbot_framework.timeutil import describe_local

FIXTURES = ROOT / "tests" / "fixtures" / "mention_quality_cases.json"
DEFECTS = {f"D{n}" for n in range(1, 11)}
LEGACY_IDS = {"complex06", "complex09", "normal07", "normal10"}
SECRET_PATTERN = re.compile(r"sk-[A-Za-z0-9]{8,}|api[_-]?key|Bearer\s", re.I)
MARKDOWN = re.compile(r"\*\*|__|^\s*#{1,6}\s|^\s*\|.*\|\s*$|\x60{3}", re.M)
SENTENCE_END = re.compile(r"[。！？!?]+")


class Capture:
    def __init__(self):
        self.calls = []

    def complete_text(self, system, user, **options):
        self.calls.append((system, user, options))
        return "离线占位"

    def complete_json(self, system, user, **options):
        self.calls.append((system, user, options))
        return {"speak": True, "text": "离线占位"}


def dialogue(capture, clock):
    model = PersonalityLLM(capture, PersonalityState("eval@chatroom"), current=lambda: True, for_reply=True)
    return Dialogue(model, display_timezone="Asia/Shanghai", clock=lambda: clock)


def check_render(case, snapshot, clock, **kwargs):
    capture = Capture()
    detail = wants_detail(snapshot.current)
    dialogue(capture, clock).reply(snapshot, detail=detail, **kwargs)
    if len(capture.calls) != 1:
        raise ValueError(f"{case['id']}：预期渲染一次主答")
    system, prompt, options = capture.calls[0]
    presented = strip_at_labels(snapshot.current)
    now = describe_local(clock, "Asia/Shanghai")
    if not system or not presented or presented not in prompt or now not in prompt or bool(options.get("detail")) != detail:
        raise ValueError(f"{case['id']}：请求正文、时间或详答档未保留")
    return detail


def selected_cases(cases, ids):
    selected = [row for row in cases if not ids or row["id"] in ids]
    if not selected or set(ids or ()) - {row["id"] for row in selected}:
        raise ValueError("选题为空或存在未知编号")
    return selected


def local_answers(path, cases, rounds):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    expected = {row["id"]: rounds(row) for row in cases}
    if not isinstance(data, dict) or set(data) != expected.keys():
        raise ValueError("答卷应逐题提供已选择的全部题号")
    for identifier, replies in data.items():
        if (not isinstance(replies, list) or len(replies) != expected[identifier]
                or any(not isinstance(value, str) or not value.strip() for value in replies)):
            raise ValueError(f"{identifier}：答卷轮次数不符或正文为空")
    return data


def load_cases(path=FIXTURES):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def validate_cases(data):
    """返回问题列表；空列表表示样本可用。"""
    problems = []
    cases = data.get("cases") or []
    people = set(data.get("fictional_people") or [])
    if not 16 <= len(cases) <= 20:
        problems.append(f"样本数应为16—20，实际{len(cases)}")
    ids = [case.get("id") for case in cases]
    if len(set(ids)) != len(ids):
        problems.append("样本 id 重复")
    if not LEGACY_IDS <= set(ids):
        problems.append(f"缺少旧反例 id：{sorted(LEGACY_IDS - set(ids))}")
    covered = {case.get("defect") for case in cases}
    if not DEFECTS <= covered:
        problems.append(f"未覆盖缺陷：{sorted(DEFECTS - covered)}")
    if not isinstance(data.get("group_lore"), str):
        problems.append("缺少虚构 group_lore")
    for case in cases:
        cid = case.get("id")
        if not case.get("current") or not case.get("expected"):
            problems.append(f"{cid}：缺 current 或 expected")
        if cid in LEGACY_IDS and "非旧原题" not in case.get("variant_note", ""):
            problems.append(f"{cid}：旧反例改写需注明“同类改写，非旧原题”")
        names = [case.get("speaker")]
        names += [row.get("name") for row in case.get("group_recent", [])]
        names += [row.get("name") for row in case.get("history", []) if row.get("role") == "user"]
        names += [row.get("name") for row in case.get("knowledge", [])]
        if case.get("speaker_profile"):
            names.append(case["speaker_profile"].get("name"))
        for name in names:
            if name not in people:
                problems.append(f"{cid}：人物“{name}”不在虚构名单")
    if SECRET_PATTERN.search(json.dumps(data, ensure_ascii=False)):
        problems.append("样本中出现疑似密钥字段")
    return problems


def snapshot_for(case, day):
    return SimpleNamespace(
        room="eval@chatroom", speaker_name=case["speaker"], day=day, current=case["current"],
        messages=[{"received_at": row["t"], "text": row["text"]} for row in case.get("previous", [])],
        group_messages=[{"received_at": row["t"], "speaker": "wxid_fake_" + str(index),
                         "speaker_name": row["name"], "text": row["text"]}
                        for index, row in enumerate(case.get("group_recent", []))],
        history=[{"bot_generated": row["role"] == "assistant", "text": row["text"],
                  "speaker_name": row.get("name")} for row in case.get("history", [])])


def knowledge_for(case):
    return [{"id": f"k{index}", "name": item["name"], "kind": item["kind"], "scope": item.get("scope", "person"),
             "content": item["content"], "updated_at": item["date"] + "T00:00:00Z" if item.get("date") else None}
            for index, item in enumerate(case.get("knowledge", []))]


def format_checks(case, reply):
    checks = case.get("checks", {})
    result = {"markdown": not MARKDOWN.search(reply)}
    if "forbidden" in checks:
        hits = [word for word in checks["forbidden"] if word in reply]
        result["forbidden"] = not hits
        if hits:
            result["forbidden_hits"] = hits
    if "max_chars" in checks:
        result["max_chars"] = len(reply) <= checks["max_chars"]
    if "min_chars" in checks:
        result["min_chars"] = len(reply) >= checks["min_chars"]
    if checks.get("no_newline"):
        result["no_newline"] = "\n" not in reply
    if "max_sentences" in checks:
        count = len([part for part in SENTENCE_END.split(reply.strip()) if part.strip()])
        result["max_sentences"] = count <= checks["max_sentences"]
    result["all_pass"] = all(value for key, value in result.items() if key != "forbidden_hits")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", help="逗号分隔的虚构题号")
    parser.add_argument("--answers", type=Path, help="本地答卷 JSON，键为题号，值为按轮次排列的正文数组")
    args = parser.parse_args(argv)
    try:
        data = load_cases()
        if problems := validate_cases(data):
            raise ValueError("；".join(problems))
        cases = selected_cases(data["cases"], args.cases.split(",") if args.cases else ())
        clock = datetime.combine(datetime.fromisoformat(data["day"]).date(), time(4), timezone.utc)
        detailed = 0
        for case in cases:
            detailed += check_render(case, snapshot_for(case, data["day"]), clock, knowledge=knowledge_for(case),
                                     speaker_profile=case.get("speaker_profile"))
        failures = {}
        if args.answers:
            answers = local_answers(args.answers, cases, lambda case: 1)
            for case in cases:
                checked = format_checks(case, answers[case["id"]][0])
                if not checked["all_pass"]:
                    failures[case["id"]] = [name for name, passed in checked.items() if passed is False and name != "all_pass"]
        print(json.dumps({"样本": len(cases), "离线渲染": len(cases), "详答案例": detailed,
                          "机械约束失败": failures if args.answers else None, "语义": "待人工评阅"},
                         ensure_ascii=False))
        return int(bool(failures))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
