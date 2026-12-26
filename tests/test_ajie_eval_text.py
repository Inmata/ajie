"""正文严格对照、句读复核和尾句校验只用改写的合成文本。"""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from eval.answers import inspect_turn, measure_side
from eval.compare import main
from eval.textdiff import text_comparison


class TextComparisonTests(unittest.TestCase):
    def test_matching_body_resplit_and_legacy_verdict_remain_separate(self):
        original = ["一号气泡。", "二号气泡。"]
        same = text_comparison({"reference": original, "actual": original})
        self.assertEqual(same["category"], "identical")
        self.assertTrue(same["strict_match"])
        self.assertIsNone(same["text_matches_fixture"])
        self.assertEqual(same["changes"], [])
        merged = text_comparison({"reference": original, "actual": ["".join(original)], "text_matches_fixture": False})
        self.assertTrue(merged["strict_match"])
        self.assertFalse(merged["text_matches_fixture"])
        self.assertEqual(merged["category"], "split_only")
        self.assertEqual((merged["reference_parts"], merged["actual_parts"]), (2, 1))
        report = measure_side({"text_check": {"text_matches_fixture": False, "raw": "私密文字"}})
        self.assertFalse(report["text_check"]["text_matches_fixture"])
        self.assertNotIn("私密文字", str(report))

    def test_punctuation_remains_strict_failure_with_positions_and_pending_semantic_review(self):
        result = text_comparison({"reference": ["先算面积。", "结果 37 J。"], "actual": ["先算面积结果 37 J"],
                                  "text_matches_fixture": False})
        self.assertFalse(result["strict_match"])
        self.assertFalse(result["whitespace_ignored_match"])
        self.assertFalse(result["text_matches_fixture"])
        self.assertEqual(result["category"], "layout_only")
        self.assertEqual(result["review"], ["meaning"])
        self.assertEqual(result["tail"], "matched")
        self.assertEqual(result["changes"][0]["reference"], {"part": 1, "char": 5, "length": 1})
        self.assertEqual(result["changes"][1]["reference"], {"part": 2, "char": 8, "length": 1})
        self.assertTrue(all(edit["op"] == "delete" for edit in result["changes"]))

    def test_whitespace_can_differ_under_strict_and_replay_rules(self):
        result = text_comparison({"reference": ["1.5 - 2.0 = -0.5。"], "actual": ["1.5-2.0=-0.5。"],
                                  "text_matches_fixture": True})
        self.assertTrue(result["whitespace_ignored_match"])
        self.assertTrue(result["text_matches_fixture"])
        self.assertFalse(result["strict_match"])
        self.assertEqual(result["category"], "layout_only")
        self.assertTrue(result["numbers_match"])
        self.assertTrue(result["operators_match"])

    def test_decimal_point_sign_operator_word_boundary_and_numeric_tokens_are_not_layout(self):
        for source, target, flag in [
            ("温度是 3.14 度", "温度是 314 度", "numbers"),
            ("温度是 .5 度", "温度是 5 度", "numbers"),
            ("温度是 -7 度", "温度是 7 度", "operators"),
            ("结果为 −2.05", "结果为 2.05", "operators"),
            ("甲 = 乙 + 丙", "甲 = 乙 × 丙", "operators"),
            ("甲 ≥ 乙", "甲 > 乙", "operators"),
            ("订单 12 34", "订单 1234", "numbers"),
            ("数值 1,500", "数值 1500", "numbers"),
            ("联系 a.b", "联系 ab", "meaning"),
        ]:
            with self.subTest(source=source, target=target):
                result = text_comparison({"reference": [source], "actual": [target]})
                self.assertEqual(result["category"], "content_changed")
                self.assertIn(flag, result["review"])

    def test_missing_short_changed_and_retained_tail_are_distinct_from_middle_edits(self):
        original = ["开头是 8。", "代入后结果 = 26 J。"]
        for answer, expected in [
            ("开头是 8。", "missing_or_short"),
            ("开头是 8。代入后结果 =", "missing_or_short"),
            ("开头是 8。代入后结果 = 27 J。", "changed"),
            ("开头是 9。代入后结果 = 26 J。", "matched"),
        ]:
            with self.subTest(answer=answer):
                result = text_comparison({"reference": original, "actual": [answer]})
                self.assertEqual(result["tail"], expected)
                self.assertEqual("tail" in result["review"], expected != "matched")
                self.assertIn("meaning", result["review"])

    def test_unavailable_complete_body_is_missing_evidence_even_if_a_summary_exists(self):
        value = {"kind": "text_compare", "reference": ["独立示例"], "actual": None, "text": "预览"}
        public, checks = inspect_turn({"kind": "events"}, {"outputs": [value]}, 0, None, True)
        self.assertEqual(checks["gap"], "missing_text")
        self.assertIsNone(public["events"][0]["comparison"]["strict_match"])
        self.assertNotIn("独立示例", str(public))

    def test_cli_outputs_coordinates_without_copying_input_and_supports_review_events(self):
        sample = {"id": "T1", "reference": ["私密测试甲。", "私密测试乙。"], "actual": ["私密测试甲。"]}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "data.jsonl"
            path.write_text(json.dumps(sample), encoding="utf8")
            with redirect_stdout(StringIO()) as output:
                main(["text", "--input", str(path)])
        self.assertNotIn("私密测试", output.getvalue())
        payload = json.loads(output.getvalue())
        self.assertEqual(payload.pop("id"), "T1")
        public, checks = inspect_turn({"kind": "events"}, {"outputs": [dict(sample, kind="text_compare")]},
                                      0, None, True)
        self.assertIsNone(checks["gap"])
        self.assertNotIn("delivery", checks)
        self.assertEqual(public["events"][0]["ref"], "T1")
        self.assertEqual(payload, public["events"][0]["comparison"])
        self.assertEqual(payload["changes"][0]["reference"]["part"], 2)
