"""管理台导出的匿名偏好按每轮私有映射核对，使用纯合成题目。"""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from eval.compare import main, prepare, score
from eval.run import read


class PreferenceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "pair"
        cases = [dict(id=f"DEMO{index}", issue="DEMO", split="development", kind="dialogue",
                      context="匿名评审演练", turns=["先问", "再问"], expect="回答", avoid="偏题")
                 for index in range(6)]
        old, new = [{c["id"]: dict(outputs=[answer, answer]) for c in cases} for answer in ("原答案", "新答案")]
        prepare(cases, old, new, self.out, {}, recorded=True)
        self.keys = read(self.out / "key.json")["cases"]

    def ballot(self, order, choices, filename=None):
        data = []
        for case, preference in zip(self.keys, choices):
            key = case["rounds"][order]
            labels = {key[side]: side for side in ("A", "B")}
            data.append(dict(ticket=key["ticket"], choice=labels.get(preference, preference)))
        path = self.root / (filename or f"preferences-{order}.json")
        self.save(path, dict(format="ajie-preferences/1", current=data[0]["ticket"],
                             saved_at="2026-01-23T12:34:56.789Z", votes=list(reversed(data))))
        return path

    @staticmethod
    def save(path, data):
        path.write_text(json.dumps(data), encoding="utf8")

    def test_single_sheet_keeps_five_choices_and_pending_separate_from_absolute_scores(self):
        first = self.ballot(0, ["candidate", "baseline", "both_good", "both_bad", "skip", None])
        with redirect_stdout(StringIO()) as stream:
            main(["score", "--dir", str(self.out), "--votes", str(first), "--json"])
        summary = json.loads(stream.getvalue())
        self.assertEqual(summary["overall"]["pending"], 6)
        self.assertEqual(summary["overall"]["paired"], 0)
        poll = summary["preferences"]
        self.assertEqual(poll["rounds"], [1])
        self.assertEqual(poll["topics"]["DEMO"], dict(total=6, candidate=1, baseline=1, both_good=1,
                                                    both_bad=1, skipped=1, pending=1, single=4, confirmed=0, dispute=0))
        self.assertEqual(poll["overall"], poll["topics"]["DEMO"])
        for hidden in ("原答案", "新答案", "ticket", "saved_at"):
            self.assertNotIn(hidden, stream.getvalue())

    def test_reverse_order_uses_ticket_not_position_flags_disagreements_and_does_not_double_count(self):
        first = self.ballot(0, ["candidate", "baseline", "both_good", "both_bad", "skip", None])
        second = self.ballot(1, ["candidate", "candidate", "both_good", "skip", None, "baseline"])
        result = score(self.out, votes=[second, first])["preferences"]
        self.assertEqual(result["rounds"], [1, 2])
        self.assertEqual(result["overall"], dict(total=6, candidate=1, baseline=1, both_good=1,
                                                both_bad=1, skipped=1, pending=0, single=2, confirmed=2, dispute=1))
        self.assertEqual(result["cases"][1]["votes"], ["baseline", "candidate"])
        self.assertEqual(result["cases"][1]["result"], "dispute")
        self.assertTrue(result["cases"][0]["confirmed"])
        with redirect_stdout(StringIO()) as text:
            main(["score", "--dir", str(self.out), "--votes", str(second), "--votes", str(first)])
        self.assertIn("偏好分歧 DEMO1", text.getvalue())

    def test_vote_file_must_be_anonymous_and_cover_one_whole_round_with_valid_datetime(self):
        good = self.ballot(0, [None] * 6)
        bad = self.root / "invalid.json"
        progress = read(good)
        records = progress["votes"]
        for changes in [
            {"saved_at": "2026-02-29T01:02:03.456Z"}, {"saved_at": "2026-01-01"}, {"saved_at": None},
            {"saved_at": "2026-01-01T00:00:00.000+08:00"}, {"saved_at": "2026-01-01T00:00:00.000"},
            {"current": "0000000000000000"}, {"format": "another"}, {"baseline": "leak"},
            {"votes": records[:-1]}, {"votes": records + [records[0]]},
            {"votes": [dict(records[0], choice="invalid"), *records[1:]]},
            {"votes": [dict(records[0], text="private"), *records[1:]]},
            {"votes": [dict(records[0], ticket=self.keys[0]["rounds"][1]["ticket"]), *records[1:]]},
        ]:
            with self.subTest(changes=list(changes)):
                self.save(bad, progress | changes)
                with self.assertRaises(ValueError):
                    score(self.out, votes=[bad])
        with self.assertRaisesRegex(ValueError, "同一轮"):
            score(self.out, votes=[good, good])
