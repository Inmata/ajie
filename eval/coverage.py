"""汇总开发题的离线行为证据，可以按题执行或读取离线检查的时长报告。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

from .coverage_plan import PLAN
from .run import catalog, read


UNRUN = "未观测"
PASSED = "通过"
FAILED = "失败"
SKIPPED = "跳过"
UNKNOWN = "有计时但缺少通过记录"


def observations(report, selected):
    """接受 offline_ci 的结构化结果。测试耗时本身不构成通过。"""
    result = {}
    for module in report["results"]:
        timings, passed = module["timing"], module["passed"]
        skipped = {identifier for identifier, _ in module["skipped"]}
        for identifier in selected.intersection(timings.keys() | passed.keys() | skipped):
            if identifier in result:
                raise ValueError("离线报告重复记录测试 " + identifier)
            if identifier in skipped:
                state = SKIPPED
            elif passed.get(identifier) == 1 and identifier in timings:
                state = PASSED
            elif identifier in timings and module.get("ok") is False:
                state = FAILED
            else:
                state = UNKNOWN
            result[identifier] = {"状态": state, "秒": timings.get(identifier)}
    return result


def summarize(cases, evidence):
    rows = []
    for case in cases:
        identifier = case["id"]
        plan = PLAN.get(identifier)
        tests = {name: evidence.get(name, {"状态": UNRUN, "秒": None}) for name in plan.tests} if plan else {}
        statuses = {test["状态"] for test in tests.values()}
        if not tests:
            state = "未关联"
        elif statuses == {PASSED}:
            state = PASSED
        else:
            state = next(label for label in (FAILED, UNKNOWN, SKIPPED, UNRUN) if label in statuses)
        remaining = plan.remaining if plan else {
            "events": "尚缺对应离线事件与行为断言",
            "media": "尚缺原题素材、交付和成品核验",
            "audio": "尚缺合成音频和人工听验",
        }.get(case["kind"], "仍需生成或回放对应回答并人工评审")
        rows.append({"题号": identifier, "待办": case["issue"], "题型": case["kind"],
                     "证据级别": ("原题输入" if plan.original_input else "机制回归") if plan else "尚无证据",
                     "状态": state, "离线核对范围": plan.scope if plan else "",
                     "尚待": remaining, "测试": tests})
    totals = Counter((row["证据级别"], row["状态"]) for row in rows)
    return {"题数": len(rows), "状态统计": {f"{level} · {state}": count for (level, state), count in sorted(totals.items())},
            "题目": rows}


def execute(test_ids):
    from tools.offline_ci import run_module

    test_directory = str(Path(__file__).resolve().parents[1] / "tests")
    sys.path.insert(0, test_directory)
    try:
        return {"results": [run_module(identifier) for identifier in sorted(test_ids)]}
    finally:
        sys.path.remove(test_directory)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--case", action="append", help="只看指定开发题，可重复")
    target.add_argument("--issue", help="只看一个待办")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--run", action="store_true", help="串行执行选题关联的测试，仅运行所需测试方法")
    source.add_argument("--timings", type=Path, help="读取 tools.offline_ci --timings 的 JSON")
    parser.add_argument("--details", action="store_true", help="逐题显示执行范围和仍待核验项")
    parser.add_argument("--json", action="store_true", help="返回逐题结构化汇总")
    args = parser.parse_args(argv)

    cases = [row for row in catalog() if row["split"] == "development"]
    valid = {row["id"] for row in cases}
    if set(PLAN) - valid:
        parser.error("离线计划引用了开发集之外的题号")
    if args.case:
        if set(args.case) - valid:
            parser.error("只能选择已有开发题")
        cases = [row for row in cases if row["id"] in args.case]
    if args.issue:
        cases = [row for row in cases if row["issue"] == args.issue]
        if not cases:
            parser.error("待办没有开发题")

    test_ids = {name for row in cases if (plan := PLAN.get(row["id"])) for name in plan.tests}
    try:
        source_data = execute(test_ids) if args.run else read(args.timings) if args.timings else {"results": []}
        evidence = observations(source_data, test_ids)
    except (OSError, TypeError, KeyError, ValueError, AttributeError):
        parser.error("离线证据无法读取或不符合时长报告格式")
    result = summarize(cases, evidence)
    result["来源"] = "本次执行" if args.run else "给定时长报告" if args.timings else "仅计划"
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"开发题 {result['题数']} 道 · {result['来源']}")
        for label, count in result["状态统计"].items():
            print(f"{label}　{count}")
        if args.details or args.case or args.issue:
            for row in result["题目"]:
                print(f"{row['题号']}　{row['证据级别']} · {row['状态']}")
                if row["离线核对范围"]:
                    print("  核对 " + row["离线核对范围"])
                print("  待核 " + row["尚待"])
                for name, item in row["测试"].items():
                    print(f"  {item['状态']}　{name}")
    if args.run:
        for module in source_data["results"]:
            if not module["ok"]:
                print(module["errors"], file=sys.stderr)
    return int(any(row["状态"] == FAILED for row in result["题目"]))


if __name__ == "__main__":
    raise SystemExit(main())
