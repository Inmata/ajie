"""从命令行执行，避免必跑项被跳过、漏发现或只在父进程通过。"""
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import TestCase


class TestOfflineCI(TestCase):
    def test_required_test_must_run_once_in_worker(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            module = folder / "test_trial.py"
            module.write_text("from unittest import TestCase, skip\n"
                              "class Sample(TestCase):\n"
                              "    def test_ok(self): pass\n"
                              "    @skip('unavailable')\n"
                              "    def test_skipped(self): pass\n", encoding="utf8")
            required = folder / "mandatory.txt"
            for jobs, name, success in [(2, "ok", True), (2, "skipped", False), (1, "missing", False)]:
                with self.subTest(jobs=jobs, name=name):
                    required.write_text(f"test_trial.Sample.test_{name}\n", encoding="utf8")
                    result = subprocess.run(
                        [sys.executable, "-B", "-X", "utf8", "-m", "tools.offline_ci", "--jobs", str(jobs),
                         "--start-directory", temp, "--required", str(required)],
                        capture_output=True, encoding="utf8", timeout=30)
                    self.assertEqual(result.returncode, 0 if success else 1, result.stdout + result.stderr)
                    self.assertIn("完整回归 2 项，跳过 1 项", result.stdout)
                    if not success:
                        self.assertIn(f"未通过门槛：test_trial.Sample.test_{name}", result.stdout)
