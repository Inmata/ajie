"""在独立源码副本上验收已审阅的开发答卷。仅手动运行，不调用外部模型。"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Case:
    reference: str
    allowed: tuple[str, ...]
    reproduce: tuple[str, ...]
    preserve: tuple[str, ...]
    strengthened: tuple[str, ...] = ()


# 校准中发现的漏判单独固定在加强后的测试上，保留原始故障与参考实现。
CHECK_REVISION = "9408ad639afeb8ef67b35840a264ede686fff473"
CASES = {
    "D01": Case(
        "74f10a70eb6b8610ce9c4dc5124dc9dba945f7dc",
        ("tools/acceptance/gateway.py",
         "tools/acceptance/run.py",),
        ("test_acceptance_run.AcceptanceRunTest.test_reported_service_tier_must_match_the_pin_and_the_other_leg",),
        ("test_acceptance_run.AcceptanceRunTest.test_success_without_a_matching_route_cannot_qualify_a_comparison",),
        ("test_acceptance_run",),
    ),
    "D02": Case(
        "fdc9de57158f8d60fb42234ce57bd81817ccb22a",
        ("wxbot_framework/integrations/jev.py",),
        ("test_settings_contracts.SettingsContracts.test_contextual_quote_is_counted_by_the_plugin_owning_the_judge",),
        ("test_ajie_management.ManagementTest.test_current_only_text_from_real_plugin_loop_and_restart",
         "test_settings_contracts.SettingsContracts.test_contextual_routing_requires_explicit_in_scope_rooms_and_can_be_disabled",),
        ("test_settings_contracts", "support/__init__"),
    ),
    "D03": Case(
        "e2e20f6f87e6524d56104a1565e0df9b8f05337c",
        ("ajie/settings.py",),
        ("test_ajie_live_changes.LiveChanges.test_judge_secret_follows_its_explicit_or_inherited_host",),
        ("test_ajie_live_changes.LiveChanges.test_provider_default_effort_reaches_active_writer",),
    ),
    "D04": Case(
        "7cc612313c70f1881214c8f58d76839413407daf",
        ("wxbot_framework/conversation/dialogue.py",
         "plugins/mention_chat/reply_writer.py",
         "plugins/mention_chat/reply_delivery.py",
         "plugins/mention_chat/__init__.py",),
        ("test_trace_foreground.ForegroundTrace.test_clearing_history_during_initial_draft_prevents_resending_it_for_rewrite",
         "test_trace_foreground.ForegroundTrace.test_revoking_quoted_message_during_draft_blocks_another_model_request",
         "test_reply_resolution.CurrentMessageTests.test_withdrawal_during_writing_stops_answer_and_timeout_notice",),
        ("test_trace_foreground.ForegroundTrace.test_internal_label_rejection_is_visible_but_only_corrected_answer_is_sent",),
    ),
    "D05": Case(
        "a9c2f33d89893cb0b59f4fb6b6d9a7a5f1958db0",
        ("eval/from_replay.py",
         "eval/gaps.py",
         "tools/acceptance/replay.py",
         "tools/acceptance/report.py",),
        ("test_acceptance_replay.AcceptanceReplayTest.test_restricted_answer_starts_writing_before_review",
         "test_ajie_review_import.ReviewImport.test_direct_reply_accepts_verified_restricted_writing_only_when_purposes_match",),
        ("test_acceptance_replay.AcceptanceReplayTest.test_identical_bodies_keep_delivery_roles_and_only_verified_writing_advances_series",
         "test_ajie_review_import.ReviewImport.test_public_answer_uses_received_pieces_and_includes_history",),
        ("test_ajie_review_import",),
    ),
    "D06": Case(
        "1553507081a4a0ec479b7d7ce09e9106450c8668",
        ("ajie/settings.py",),
        ("test_ajie_management.ManagementTest.test_unconfigured_backup_is_editable_after_a_saved_scene",),
        ("test_ajie_reply_trace.ReplyTraceTest.test_disabling_one_group_removes_its_copies_when_reenabled",),
    ),
}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def copy_answer(case, directory, answer):
    changed = [name for name in case.allowed if (answer / name).is_file()]
    if not changed:
        raise ValueError("答卷中没有本题允许的源码文件")
    for name in changed:
        (directory / name).write_bytes((answer / name).read_bytes())


def prepare(case, directory, version, answer):
    base = git("rev-parse", case.reference + "^").decode().strip()
    with ZipFile(BytesIO(git("archive", "--format=zip", base))) as files:
        files.extractall(directory)
    if version == "reference":
        for name in case.allowed:
            (directory / name).write_bytes(git("show", f"{case.reference}:{name}"))
    elif version == "answer":
        copy_answer(case, directory, answer)
    modules = {test.split(".")[0] for test in case.reproduce + case.preserve}
    for module in sorted(modules.union(case.strengthened)):
        revision = CHECK_REVISION if module in case.strengthened else case.reference
        name = f"tests/{module}.py"
        (directory / name).write_bytes(git("show", f"{revision}:{name}"))
    return base


class Results(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.status = {}

    def addSuccess(self, test):
        self.status[test.id()] = "passed"

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.status[test.id()] = "failed"

    def addError(self, test, err):
        super().addError(test, err)
        self.status[test.id()] = "error:" + err[0].__name__

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.status[test.id()] = "skipped"

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err:
            self.status[test.id()] = "failed" if issubclass(err[0], AssertionError) else "error:" + err[0].__name__


def grade(case):
    checks = case.reproduce + case.preserve
    result = Results()
    unittest.defaultTestLoader.loadTestsFromNames(checks).run(result)
    complete = result.testsRun == len(checks) == len(result.status) and set(result.status) == set(checks)
    return dict(status=result.status, complete=complete,
                passed=complete and result.wasSuccessful() and not result.skipped)


def evaluate(key, version, answer=None):
    case = CASES[key]
    with TemporaryDirectory(prefix="ajie-dev-") as tmp:
        root = Path(tmp)
        directory = root / "checkout"
        output = root / "result.json"
        base = prepare(case, directory, version, answer)
        started = time.perf_counter()
        try:
            worker = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), "--grade", key, str(output)],
                cwd=directory, capture_output=True, timeout=120)
            code = worker.returncode
        except subprocess.TimeoutExpired:
            code = "timeout"
        elapsed = round(time.perf_counter() - started, 3)
        summary = json.loads(output.read_bytes()) if code == 0 and output.is_file() else {}
        rows = summary.get("status", {})
        return dict(case=key, version=version, base=base, reference=case.reference, seconds=elapsed,
                    reproduce={t: rows.get(t, "missing") for t in case.reproduce},
                    preserve={t: rows.get(t, "missing") for t in case.preserve},
                    complete=summary.get("complete", False), passed=summary.get("passed", False), exit_code=code)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=CASES)
    parser.add_argument("version", choices=("before", "reference", "answer"))
    parser.add_argument("--answer", type=Path, help="已人工审阅的源码目录，按原路径存放修改的文件")
    args = parser.parse_args()
    if (args.version == "answer") != bool(args.answer):
        parser.error("只有 answer 需要指定 --answer 目录")
    try:
        result = evaluate(args.case, args.version, args.answer)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not result["passed"])


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--grade":
        sys.path[:0] = [str(Path.cwd() / "tests"), str(Path.cwd())]
        Path(sys.argv[3]).write_text(json.dumps(grade(CASES[sys.argv[2]])), encoding="utf8")
    else:
        raise SystemExit(main())
