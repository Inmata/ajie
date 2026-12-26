"""旧虚构题的实际输入渲染和本地答卷约束。"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import evaluate_mention_planning as planning
from tools import evaluate_mention_quality as quality
from tools import evaluate_personality as personality


class LegacyOfflineEvalTests(unittest.TestCase):
    def test_three_evaluators_use_model_stubs_only(self):
        for module, count in ((quality, 20), (planning, 8), (personality, 30)):
            with (self.subTest(module=module.__name__), redirect_stdout(StringIO()) as output,
                  patch.object(socket, "getaddrinfo", side_effect=AssertionError("离线测试禁止联网")),
                  patch.object(socket.socket, "connect", side_effect=AssertionError("离线测试禁止联网"))):
                self.assertEqual(module.main([]), 0)
                result = json.loads(output.getvalue())
                self.assertEqual(result["样本"], count)
                if module is quality:
                    self.assertGreater(result["详答案例"], 0)
                if module is personality:
                    self.assertEqual(set(result["离线渲染轮次"]), personality.KINDS)
                    self.assertGreater(sum(result["离线渲染轮次"].values()), count)

    def test_old_run_switch_is_rejected(self):
        for module in (quality, planning, personality):
            with self.subTest(module=module.__name__), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as stop:
                module.main(["--run"])
            self.assertEqual(stop.exception.code, 2)

    def test_existing_answer_runs_hard_checks_and_reports_no_body(self):
        with TemporaryDirectory() as directory:
            answers = Path(directory) / "answers.json"
            answers.write_text(json.dumps({"d1-detail-01": ["被拒绝的简短替身"]}, ensure_ascii=False), "utf-8")
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(quality.main(["--cases", "d1-detail-01", "--answers", str(answers)]), 1)
            self.assertEqual(json.loads(output.getvalue())["机械约束失败"], {"d1-detail-01": ["min_chars"]})
            self.assertNotIn("被拒绝的简短替身", output.getvalue())

    def test_personality_keeps_literal_and_voice_marker_requirements(self):
        case = {"kind": "voice", "literal": "原句"}
        self.assertEqual(personality.check_reply(case, ["【语音】原句"]), [])
        self.assertEqual(personality.check_reply(case, ["别的字"]), ["literal", "voice_marker"])
