"""只用合成答复和隔离目录验证评测流程。"""
from collections import Counter
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from eval.answers import answers, inspect_turn, measurements, next_requests, route_status, rows
from eval.compare import main, prepare, score
from eval.run import catalog, read


def route():
    actual = dict(provider="agy-tui", model="gemini-helium", reasoning_effort="low")
    return dict(actual, verified=True, attempts=[dict(actual, model="agy-tui/gemini-helium", status="ok")])


def write(path, items):
    path.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in items), encoding="utf8")
    return path


class CompareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dev = {case["id"]: case for case in catalog() if case["split"] == "development"}

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "pair"

    def paired(self, names, recorded=False):
        cases = [self.dev[name] for name in names]
        versions = [
            {c["id"]: {"outputs": [text] * len(c["turns"]), "route": route(),
                       "diagnostics": "不应进入盲评的身份"} for c in cases}
            for text in ("文本甲", "文本乙")
        ]
        prepare(cases, *versions, self.out, {}, recorded=recorded)

    def mark(self, callback):
        private = read(self.out / "key.json")
        for order in (1, 2):
            lookup = {item["rounds"][order - 1]["ticket"]: item for item in private["cases"]}
            path = self.out / f"ratings-{order}.jsonl"
            sheet = list(rows(path))
            for row in sheet:
                case = lookup[row["ticket"]]
                for label in ("A", "B"):
                    side = case["rounds"][order - 1][label]
                    for turn, rating in enumerate(row[label], 1):
                        rating.update(callback(case["id"], side, turn, order))
            write(path, sheet)

    def test_catalog_and_full_offline_run_preserve_partition(self):
        self.assertEqual(Counter(c["split"] for c in catalog()), {"development": 112, "holdout": 24})
        names = list(self.dev)
        self.paired(names, recorded=True)
        result = score(self.out)
        self.assertEqual(result["overall"]["total"], 112)
        self.assertEqual(len(result["topics"]), 15)
        self.assertEqual(result["overall"]["paired"], 0)
        self.assertEqual(result["fixed"]["total"], 0)
        self.assertEqual(result["routes"]["candidate"], {"recorded": sum(len(c["turns"]) for c in self.dev.values())})

    def test_sequential_input_never_exposes_future_turns_or_review(self):
        case = self.dev["ACK13"]
        first, = next_requests([case], {})
        self.assertEqual(first["turn"], 1)
        self.assertEqual(first["history"], [])
        self.assertEqual(set(first), {"id", "turn", "text", "kind", "context", "history"})
        prior = {case["id"]: {"outputs": [{"events": [
            {"kind": "progress", "text": "先接话", "internal": "禁止外发"},
            {"kind": "answer", "text": "已完成", "gateway": "隐私"},
            {"role": "tool", "text": "内部工具隐私"},
        ]}], "route": route(), "feedback": "隐私"}}
        second, = next_requests([case], prior)
        self.assertEqual(second["text"], case["turns"][1])
        self.assertEqual(second["history"][0]["user"], case["turns"][0])
        self.assertEqual(second["history"][0]["events"][1], {"kind": "answer", "text": "已完成"})
        self.assertNotIn("隐私", str(second))
        self.assertNotIn(case["turns"][2], str(second))

    def test_single_turn_groups_events_and_disallows_duplicate_or_unselected_rows(self):
        case = self.dev["ACK01"]
        item = {"id": "ACK01", "outputs": [
            {"role": "assistant", "kind": "progress", "text": "我去查查。"},
            {"role": "assistant", "kind": "answer", "text": "查到了。"},
        ]}
        path = self.root / "answers.jsonl"
        parsed = answers(write(path, [item]), [case])
        self.assertEqual(parsed["ACK01"]["outputs"], [{"events": item["outputs"]}])
        for invalid in ([item, item], [{"id": "UNKNOWN", "outputs": []}], [{"id": "ACK01", "outputs": ["甲", "乙"]}]):
            with self.assertRaises(ValueError):
                answers(write(path, invalid), [case])

    def test_verified_route_requires_actual_model_and_single_matching_attempt(self):
        self.assertEqual(route_status(route(), False), "verified")
        self.assertEqual(route_status(route(), True), "recorded")
        self.assertEqual(route_status({}, False), "missing")
        for wrong in [dict(provider="other"), dict(model="other"), dict(reasoning_effort="high"),
                      dict(served_model="degraded"), dict(attempts=route()["attempts"] * 2),
                      dict(attempts=[dict(route()["attempts"][0], status="failed")]), dict(fallback=True)]:
            self.assertEqual(route_status(route() | wrong, False), "mismatch")
        self.assertEqual(route_status(route() | {"verified": False}, False), "missing")

    def test_packet_keeps_criteria_but_omits_identities_and_swaps_sides(self):
        self.paired(["KEEP01"])
        one, = rows(self.out / "review-1.jsonl")
        two, = rows(self.out / "review-2.jsonl")
        self.assertNotEqual(one["ticket"], two["ticket"])
        self.assertEqual(one["A"], two["B"])
        self.assertEqual(one["B"], two["A"])
        self.assertIn("expect", one)
        for forbidden in ("KEEP01", "baseline", "candidate", "gemini-helium", "不应进入盲评的身份"):
            self.assertNotIn(forbidden, str(one))
        with self.assertRaises(FileExistsError):
            self.paired(["KEEP01"])

    def test_reviewers_check_whose_identity_is_being_described_even_in_science_answers(self):
        cases = [self.dev[x] for x in ("FACT08", "KEEP19", "TIME01")]
        data = {c["id"]: {"outputs": ["在聊芯片材料"] * len(c["turns"])} for c in cases}
        prepare(cases, data, data, self.out, {})
        for index in (1, 2):
            packets = list(rows(self.out / f"review-{index}.jsonl"))
            for c in cases:
                row = next(p for p in packets if p["turns"] == c["turns"])
                self.assertEqual("主动给自己安物种" in row["avoid"], c["id"] != "TIME01")
                if c["id"] == "FACT08":
                    self.assertIn("正常科普", row["avoid"])
                    self.assertIn("结尾", row["avoid"])
                    self.assertEqual(row["A"][1]["events"][0]["text"], "在聊芯片材料")

    def test_blind_reviews_hide_route_cost_and_wall_clock_but_keep_delivery_evidence(self):
        cases = [self.dev[x] for x in ("KEEP01", "TIME01")]
        data = {case["id"]: {"outputs": [{"kind": "answer", "text": "已送达", "at_ms": 203,
                                         "duration_ms": 123}]} for case in cases}
        metrics = {"first_answer_ms": 203, "ingress_ns": 9749803, "end_ns": 9952803, "state": "ok",
                   "usage": {"foreground": {"input_tokens": 15843}}, "gaps": []}
        timing = {(key, 1): {"candidate": metrics, "baseline": metrics} for key in data}
        prepare(cases, data, data, self.out, timing)
        for index in (1, 2):
            for packet in rows(self.out / f"review-{index}.jsonl"):
                for key in ("ingress_ns", "end_ns", "usage", "input_tokens", "15843", "9749803"):
                    self.assertNotIn(key, str(packet))
                for side in ("A", "B"):
                    item = packet[side][0]
                    if packet["turns"] == self.dev["TIME01"]["turns"]:
                        self.assertEqual(item["measurement"]["first_answer_ms"], 203)
                    else:
                        self.assertNotIn("measurement", item)
                        self.assertEqual(item["events"], [{"kind": "answer", "text": "已送达"}])
        key = read(self.out / "key.json")
        self.assertIsNone(key["cases"][1]["baseline"][0]["gap"])
        self.assertEqual(key["timings"][0]["candidate"], metrics)

    def test_topic_transitions_style_axes_and_critical_error_take_priority(self):
        self.paired(["KEEP01", "ACK01", "TONE01"])

        def grade(name, side, turn, order):
            if name == "KEEP01":
                return dict(verdict="pass", style={"实际帮助": 2 if side == "candidate" else 1})
            if name == "ACK01":
                return dict(verdict="fail" if side == "baseline" else "pass")
            return dict(verdict="pass", flags=["wrong_person"] if side == "candidate" and turn == 2 else [])

        self.mark(grade)
        result = score(self.out)
        self.assertEqual(result["overall"]["paired"], 3)
        self.assertEqual(result["topics"]["TONE"]["regressed"], 1)
        self.assertEqual(result["topics"]["ACK"]["repaired"], 1)
        self.assertEqual(result["topics"]["KEEP"]["retained"], 1)
        self.assertEqual(result["fixed"]["style"]["实际帮助"], {"n": 1, "baseline": 1, "candidate": 2})
        self.assertEqual(result["critical"], [{"id": "TONE01", "turn": 2, "side": "candidate", "flags": ["wrong_person"]}])

    def test_round_disagreements_need_adjudication_and_limits_are_checked(self):
        self.paired(["ACK01"])
        self.mark(lambda _, side, turn, order: dict(verdict="pass", style={"自然程度": order if side == "candidate" else 1}))
        disputed = score(self.out)
        self.assertEqual(disputed["overall"]["dispute"], 1)
        self.assertEqual(disputed["disputes"][0]["side"], "candidate")
        decision = dict(id="ACK01", side="candidate", turn=1, rating={"verdict": "fail", "style": {"自然程度": 1}})
        path = self.root / "resolve.jsonl"
        result = score(self.out, write(path, [decision]))
        self.assertEqual(result["overall"]["regressed"], 1)
        with self.assertRaises(ValueError):
            score(self.out, write(path, [dict(decision, side="baseline")]))
        self.mark(lambda *_: dict(verdict="pass", style={"自然程度": 3}))
        with self.assertRaises(ValueError):
            score(self.out)

    def test_blind_third_vote_only_changes_disputed_fields(self):
        from eval import tiebreak
        self.paired(["TONE01"])
        def grade(_, side, turn, order):
            if turn == 2:
                return dict(verdict="fail", flags=["wrong_person"], style={"关系与情绪": order})
            return dict(verdict="pass" if side == "candidate" or order == 1 else "fail",
                        style={"关系与情绪": order, "承接上下文": 2})
        self.mark(grade)
        self.assertEqual(tiebreak.prepare(self.out), 4)
        packets = list(rows(self.out / "review-3.jsonl"))
        self.assertEqual(sorted(len(p["turns"]) for p in packets), [1, 1, 2, 2])
        for packet in packets:
            self.assertEqual(len(packet["turns"]), len(packet["outputs"]))
            self.assertTrue({"id", "side", "ratings"}.isdisjoint(packet))
        path = self.out / "ratings-3.jsonl"
        marks = list(rows(path))
        with self.assertRaisesRegex(ValueError, "尚未判分"):
            tiebreak.resolve(self.out)
        for mark in marks:
            mark.update(verdict="fail", style={"关系与情绪": 0, "承接上下文": 0})
        write(path, marks[::-1])
        self.assertEqual(tiebreak.resolve(self.out), 4)
        pair = score(self.out, self.out / "decisions.jsonl")["cases"][0]
        self.assertEqual(pair["baseline"]["turns"][0]["state"], "fail")
        first, second = pair["candidate"]["turns"]
        self.assertEqual(first["state"], "pass")
        self.assertEqual(first["style"]["承接上下文"], 2)
        self.assertEqual(first["style"]["关系与情绪"], 0)
        self.assertEqual(second["flags"], ["wrong_person"])

    def test_media_and_event_evidence_require_more_than_copy_or_a_label(self):
        self.paired(["VOICE01", "PIC01", "ACK09"])
        self.mark(lambda *_: {"verdict": "pass"})
        result = score(self.out)
        self.assertEqual(result["overall"]["missing"], 3)
        self.assertEqual(result["overall"]["paired"], 0)
        for name, kind in (("VOICE01", "audio"), ("PIC01", "image")):
            item = {"outputs": ["已完成"], "evidence": [kind]}
            case = self.dev[name]
            self.assertIsNotNone(inspect_turn(case, item, 0, None, False)[1]["gap"])
            item["evidence"] = [{"kind": kind, "ref": "匿名素材001"}]
            self.assertIsNone(inspect_turn(case, item, 0, None, False)[1]["gap"])
        event = {"outputs": [{"kind": "received", "status": "ok", "purpose": "answer"}]}
        self.assertIsNone(inspect_turn(self.dev["ACK09"], event, 0, None, False)[1]["gap"])

    def test_reuses_acceptance_boundaries_and_excludes_unpaired_time(self):
        def side(file, answer_at):
            times = [(0, "ingress", {}), (5, "received", {"purpose": "progress"}),
                     (30, "submitted", {"purpose": "answer"})]
            if answer_at:
                times.append((answer_at, "received", {"purpose": "answer", "medium": "text"}))
            times.append((150, "end", {"status": "ok", "expectation": "answer"}))
            return write(self.root / file, [dict(case_id="legacy", at_ns=t * 1000000, kind=kind, **data)
                                           for t, kind, data in times])
        mapping = self.root / "mapping.json"
        mapping.write_text('{"legacy":"TIME01"}', encoding="utf8")
        cases = [self.dev["TIME01"]]
        before = side("old.jsonl", 110)
        after = side("new.jsonl", 80)
        pair = measurements(cases, None, mapping, before, after)["TIME01", 1]
        self.assertEqual(pair["baseline"]["first_progress_ms"], 5)
        self.assertEqual(pair["baseline"]["first_backend_answer_ms"], 30)
        self.assertEqual(pair["baseline"]["first_answer_ms"], 110)
        self.assertEqual(pair["baseline"]["first_answer_coverage"]["unlocated_ms"], 110)
        self.assertEqual(pair["baseline"]["usage"]["foreground"]["calls"], 0)
        self.assertEqual(pair["first_answer_delta_ms"], -30)
        missing = measurements(cases, None, mapping, before, side("none.jsonl", None))["TIME01", 1]
        self.assertFalse(missing["comparable"])
        self.assertIsNone(missing["first_answer_delta_ms"])

    def test_cli_prepare_score_and_next_with_recorded_development_answers(self):
        answer = write(self.root / "candidate.jsonl", [{"id": "ACK01", "outputs": ["正在查。"], "route": route()}])
        output = StringIO()
        with redirect_stdout(output):
            main(["next", "--id", "ACK01", "--answers", str(answer)])
        self.assertEqual(output.getvalue(), "")
        with redirect_stdout(StringIO()):
            main(["prepare", "--id", "ACK01", "--baseline", str(answer), "--candidate", str(answer),
                  "--recorded", "--out", str(self.out)])
        self.mark(lambda *_: {"verdict": "pass"})
        with redirect_stdout(output):
            main(["score", "--dir", str(self.out), "--json"])
        result = json.loads(output.getvalue())
        self.assertEqual(result["overall"]["paired"], 1)
        self.assertEqual(result["fixed"]["total"], 0)
        with redirect_stdout(StringIO()) as console:
            main(["score", "--dir", str(self.out), "--reveal"])
        self.assertIn("录制替身 1", console.getvalue())
        self.assertIn("正在查。", console.getvalue())

    def test_an_empty_model_reply_stays_unrated_and_only_finished_pairs_are_revealed(self):
        cases = [self.dev[name] for name in ("KEEP01", "ACK01")]
        older = {"ACK01": {"outputs": ["先看一下。"]},
                 "KEEP01": {"outputs": [{"kind": "answer", "text": "", "status": "ok"}]}}
        newer = {"ACK01": {"outputs": ["我查一下国内开售时间。"]}, "KEEP01": {"outputs": ["甲"]}}
        prepare(cases, older, newer, self.out, {})
        self.mark(lambda *_: {"verdict": "pass"})
        result = score(self.out, reveal=True)
        self.assertEqual(result["overall"]["retention_rate"], 1)
        self.assertIsNone(result["overall"]["repair_rate"])
        self.assertEqual(result["overall"]["missing"], 1)
        self.assertNotIn("inputs", result["cases"][0])
        self.assertEqual(result["cases"][1]["candidate"]["outputs"][0]["events"][0]["text"], "我查一下国内开售时间。")
        self.assertNotIn("inputs", score(self.out)["cases"][1])

    def test_explicit_delivery_parts_keep_progress_first_answer_and_last_segment_separate(self):
        item = {"outputs": [{"events": [
            {"kind": "progress", "text": "接到了", "at_ms": 20},
            {"kind": "answer", "text": "第一段", "at_ms": 500},
            {"kind": "answer", "text": "第二段", "at_ms": 900},
            {"kind": "progress", "text": "迟到的提醒", "at_ms": 950},
        ]}], "evidence": ["receipt"]}
        _, checks = inspect_turn(self.dev["ACK09"], item, 0, None, False)
        self.assertEqual(checks["delivery"], {
            "progress_count": 2, "answer_parts": 2, "status_count": 0, "progress_after_answer": True,
            "first_progress_ms": 20, "first_answer_ms": 500, "last_answer_ms": 900,
        })

    def test_report_import_links_the_right_turn_without_exposing_private_fields(self):
        data = {"state": "passed", "source": "offline", "cohort": "sample", "ingress_ns": 1,
                "end_ns": 2, "first_answer_ms": 100, "calls": [{"content": "不应进入盲评的正文"}],
                "gateway_unknown_calls": 1}
        report = self.root / "report.json"
        report.write_text(json.dumps({"pairs": [{
            "case_id": "trial", "baseline": data, "candidate": data,
            "comparable": True, "first_answer_delta_ms": 0,
        }]}), encoding="utf8")
        cases = [self.dev["ACK13"]]
        link = self.root / "mapping.json"
        link.write_text('{"trial":"ACK13"}', encoding="utf8")
        with self.assertRaises(ValueError):
            measurements(cases, report, link)
        link.write_text('{"trial":{"id":"ACK13","turn":2}}', encoding="utf8")
        timing = measurements(cases, report, link)
        self.assertEqual(set(timing), {("ACK13", 2)})
        self.assertEqual(timing["ACK13", 2]["candidate"]["first_answer_ms"], 100)
        for side in ("baseline", "candidate"):
            details = timing["ACK13", 2][side]
            self.assertEqual(details["gateway_unknown_calls"], 1)
            self.assertNotIn("calls", details)
        self.assertNotIn("不应进入盲评的正文", str(timing))
