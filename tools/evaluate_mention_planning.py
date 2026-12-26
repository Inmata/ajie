"""离线核对旧艾特规划题的请求正文、案例时钟与详答标识。"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from tools.evaluate_mention_quality import check_render, selected_cases

CASES = ROOT / "tests/fixtures/mention_planning_quality_cases.json"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", help="虚构题号，可重复")
    args = parser.parse_args(argv)
    try:
        rows = json.loads(CASES.read_text(encoding="utf-8"))
        ids = [case["id"] for case in rows]
        if not all(ids) or len(set(ids)) != len(ids):
            raise ValueError("规划题缺少编号或编号重复")
        selected = selected_cases(rows, args.case)
        details = 0
        for case in selected:
            clock = datetime.fromisoformat(case["now"])
            if clock.utcoffset() is None or not case["question"].strip() or not (
                isinstance(case["checks"], list) and case["checks"] and all(
                    isinstance(item, str) and item.strip() for item in case["checks"])
            ):
                raise ValueError(f"{case['id']}：缺少带时区的时间、问题或人工判据")
            snapshot = SimpleNamespace(
                room="eval@chatroom", speaker_name="小舟", day=clock.date().isoformat(),
                messages=(), group_messages=(), history=(), current=case["question"])
            details += check_render(case, snapshot, clock)
        print(json.dumps({"样本": len(selected), "离线渲染": len(selected), "详答案例": details,
                          "语义": "假设、安排与时限按题库判据人工评阅"}, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
