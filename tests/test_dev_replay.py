import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.dev_replay import Case, copy_answer, grade


class Probe(unittest.TestCase):
    def working(self):
        """故意保留一个能正常完成的相邻用例。"""

    def broken(self):
        with self.subTest("半修复"):
            self.fail("原故障依旧")

    def omitted(self):
        self.skipTest("缺少条件")


class DevelopmentReplay(unittest.TestCase):
    def check_pair(self, first):
        prefix = f"{__name__}.Probe."
        return grade(Case("reference", (), (prefix + first,), (prefix + "working",)))

    def test_subtest_failure_and_neighbor_are_separate(self):
        result = self.check_pair("broken")
        self.assertTrue(result["complete"])
        self.assertFalse(result["passed"])
        self.assertEqual(list(result["status"].values()), ["failed", "passed"])

    def test_skipped_missing_or_duplicate_check_cannot_pass(self):
        for name in ("omitted", "missing", "working"):
            with self.subTest(name):
                result = self.check_pair(name)
                self.assertFalse(result["passed"])
                self.assertEqual(result["complete"], name == "omitted")

    def test_only_reviewed_production_files_replace_the_fixture(self):
        case = Case("reference", ("answer.py",), (), ())
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "answer"
            source.mkdir()
            (root / "check.py").write_bytes(b"original")
            (source / "check.py").write_bytes(b"disabled")
            with self.assertRaises(ValueError):
                copy_answer(case, root, source)
            (source / "answer.py").write_bytes(b"revision")
            copy_answer(case, root, source)
            self.assertEqual((root / "answer.py").read_bytes(), b"revision")
            self.assertEqual((root / "check.py").read_bytes(), b"original")
