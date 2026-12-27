"""离线检查。按测试模块并行，完整回归仍逐个核对原有必测项。"""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from io import StringIO
import json
import os
from pathlib import Path
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
QUICK = ("test_ajie_", "test_architecture", "test_plugin_engine", "test_acceptance_gateway",
         "test_dialogue_outcomes", "test_learning_receipts", "test_mention_features", "test_notice_eval",
         "test_acceptance_scenes", "test_acceptance_replay_settings", "test_transfer_media",
         "test_voice_recognition_plugin", "test_plugin_sdk", "test_ajie_recovery_tools", "test_offline_ci", "test_plugin_services", "test_background_plugins",
         "test_eval_development", "test_settings_contracts", "test_room_plugin_options")


def test_ids(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from test_ids(item)
        else:
            yield item.id()


class RequiredResults(unittest.TextTestResult):
    def __init__(self, *args):
        super().__init__(*args)
        self.passed = Counter()
        self.timing = {}

    def startTest(self, test):
        self.begin = time.perf_counter()
        super().startTest(test)

    def stopTest(self, test):
        self.timing[test.id()] = round(time.perf_counter() - self.begin, 4)
        super().stopTest(test)

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed[test.id()] += 1


def run_module(name):
    start, cpu = time.perf_counter(), time.process_time()
    suite = unittest.defaultTestLoader.loadTestsFromName(name)
    stream = StringIO()
    result = unittest.TextTestRunner(stream=stream, resultclass=RequiredResults, buffer=True).run(suite)
    peak = None
    if sys.platform == "win32":
        from win32api import GetCurrentProcess
        from win32process import GetProcessMemoryInfo
        peak = GetProcessMemoryInfo(GetCurrentProcess())["PeakWorkingSetSize"]
    return dict(name=name, pid=os.getpid(), worker_peak_bytes=peak, tests=result.testsRun, passed=result.passed,
                skipped=[(t.id(), reason) for t, reason in result.skipped],
                failures=len(result.failures) + len(result.errors) + len(result.unexpectedSuccesses),
                ok=result.wasSuccessful(), errors=stream.getvalue() if not result.wasSuccessful() else "",
                seconds=round(time.perf_counter() - start, 3), cpu=round(time.process_time() - cpu, 3),
                timing=result.timing)


def work_groups(modules):
    # 诊断读锁在整台机器只有一份。相关验收串行执行，其他测试仍可并行。
    locked = tuple(name for name in modules if name.startswith(("test_trace_", "test_ajie_management",
                                                               "test_ajie_live", "test_ajie_capabilities",
                                                               "test_ajie_reply_trace",
                                                               "test_ajie_persona", "test_ajie_task_evidence",
                                                               "test_settings_contracts", "test_room_plugin_options")))
    groups = [locked] if locked else []
    groups.extend((name,) for name in modules if name not in locked)
    return sorted(groups, key=lambda group: sum(modules[name] for name in group), reverse=True)


def run_group(names):
    return [run_module(name) for name in names]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-directory", type=Path, default=ROOT / "tests")
    parser.add_argument("--required", type=Path, default=ROOT / "tests" / "offline-required.txt")
    parser.add_argument("--jobs", type=int, default=1, help="并行测试进程数")
    parser.add_argument("--quick", action="store_true", help="仅检查管理、插件、对话和评测核心路径")
    parser.add_argument("--timings", type=Path, help="将各测试耗时和跳过原因保存在本机 JSON")
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("并行数需要大于 0")
    started = time.perf_counter()
    lines = args.required.read_text(encoding="utf-8").splitlines()
    required = [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]
    if not required or len(set(required)) != len(required):
        parser.error("必跑清单必须非空且用例 ID 唯一")

    loader = unittest.TestLoader()
    suite = loader.discover(str(args.start_directory))
    if loader.errors:
        print("\n".join(loader.errors), file=sys.stderr)
        return 1
    found = Counter(name for name in test_ids(suite) if not args.quick or name.startswith(QUICK))
    if args.quick:
        required = [name for name in required if name.startswith(QUICK)]
    modules = Counter(name.split(".", 1)[0] for name in found)
    groups = work_groups(modules)
    if args.jobs == 1:
        results = [row for group in groups for row in run_group(group)]
    else:
        with ProcessPoolExecutor(max_workers=args.jobs) as pool:
            results = [row for group in pool.map(run_group, groups) for row in group]
    passed, ran = Counter(), Counter()
    elapsed = round(time.perf_counter() - started, 3)
    skipped = sum(len(row["skipped"]) for row in results)
    for row in results:
        passed.update(row["passed"])
        ran.update(row["timing"].keys())
        if not row["ok"]:
            print(row["errors"], file=sys.stderr)
    if not found or ran != found:
        print("实际测试和发现结果不一致，漏跑", list(found - ran)[:20], "新增", list(ran - found)[:20],
              file=sys.stderr)
        return 1
    invalid = [name for name in required if found[name] != 1 or passed[name] != 1]
    for name in invalid:
        print(f"必跑用例未通过门槛：{name}（收集 {found[name]}，通过 {passed[name]}）")
    failed = [row["name"] for row in results if not row["ok"]]
    label = "快速检查" if args.quick else "完整回归"
    status = "未通过" if invalid or failed else "通过"
    failures = sum(row["failures"] for row in results)
    print(f"{label} {ran.total()} 项，跳过 {skipped} 项，失败 {failures} 项，总结果{status}，耗时 {elapsed:.2f} 秒。"
          f"必跑用例通过 {len(required) - len(invalid)}/{len(required)}")
    print("耗时最长", "、".join(f"{r['name']} {r['seconds']:.1f} 秒"
                             for r in sorted(results, key=lambda r: -r["seconds"])[:5]))
    peak = max(row["worker_peak_bytes"] or 0 for row in results)
    print(f"测试进程 CPU 共 {sum(row['cpu'] for row in results):.1f} 秒"
          + (f"，单个进程工作集峰值 {peak / 2**20:.1f} MiB" if peak else ""))
    if args.timings:
        args.timings.parent.mkdir(parents=True, exist_ok=True)
        args.timings.write_text(json.dumps(dict(seconds=elapsed, jobs=args.jobs, tests=ran.total(),
                                                skipped=skipped, failed=failed, results=results),
                                          ensure_ascii=False, indent=2), encoding="utf-8")
    return int(bool(invalid or failed))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
