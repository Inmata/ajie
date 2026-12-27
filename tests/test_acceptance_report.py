import contextlib
import io
import json
from pathlib import Path
import unittest

from tempfile import TemporaryDirectory
from tools.acceptance.report import build_report, main, normalize_usage, quantiles


def event(case, kind, ms, **fields):
    return dict(case_id=case, kind=kind, at_ns=ms * 1_000_000, **fields)


class AcceptanceReportTest(unittest.TestCase):
    def numbered_delivery(self, observed, *, count=3):
        words = ["开门先通风。", "工具用完归位。", "下班记得关窗。"]
        events = [event("shift", "ingress", 10)]
        for i, text in enumerate(words[:count], 1):
            events.append(event("shift", "submitted", 10 + i, delivery_id=900 + i,
                                purpose="answer", medium="text", body=text))
        for offset, i in enumerate(observed):
            events.append(event("shift", "received", 20 + offset, delivery_id=900 + i, verified=True,
                                purpose="answer", medium="text", body=words[i - 1]))
        events.append(event("shift", "end", 40, expectation=count, status="ok",
                            text_difference={"category": "layout_only"}))
        return events

    def test_repeated_sample_does_not_extend_delivery_or_duplicate_a_part(self):
        rows = self.numbered_delivery([1, 1, 2, 2], count=2)
        result = build_report({"shift": rows}, {"shift": rows})
        pair = result["pairs"][0]
        self.assertTrue(pair["comparable"])
        report = pair["baseline"]
        self.assertEqual(report["confirmed_answers"], 2)
        self.assertEqual(report["first_answer_ms"], 10)
        self.assertEqual(report["final_answer_ms"], 12)
        self.assertEqual(report["delivery_check"], dict(received_parts=[1, 2], unconfirmed_parts=[],
                                                        duplicate_receipts=2))
        self.assertEqual(report["text_check"]["text_difference"], {"category": "layout_only"})
        self.assertNotIn("开门先通风", json.dumps(result, ensure_ascii=False))

    def test_missing_middle_is_located_even_if_an_extra_echo_restores_the_count(self):
        for observed in ([1, 3], [1, 1, 3], [3, 1, 3]):
            with self.subTest(observed=observed):
                rows = self.numbered_delivery(observed)
                pair = build_report({"shift": rows}, {"shift": rows})["pairs"][0]
                report = pair["baseline"]
                self.assertFalse(pair["comparable"])
                self.assertEqual(report["state"], "evidence_gap")
                self.assertEqual(report["confirmed_answers"], 2)
                self.assertEqual(report["delivery_check"]["received_parts"], list(dict.fromkeys(observed)))
                self.assertEqual(report["delivery_check"]["unconfirmed_parts"], [2])
                self.assertIn("missing_receiver_confirmation", report["gaps"])
                self.assertIsNone(report["final_answer_ms"])

    def test_incompatible_number_or_body_cannot_fill_a_delivery_gap(self):
        for change, reason in [({"delivery_id": 908}, "unmatched_receiver_confirmation"),
                               ({"body": "另一轮的答复。"}, "conflicting_delivery"),
                               ({"delivery_id": None}, "unidentified_delivery")]:
            with self.subTest(change=change):
                rows = self.numbered_delivery([1, 2, 3])
                rows[5].update(change)
                report = build_report({"shift": rows}, {})["pairs"][0]["baseline"]
                self.assertIn(reason, report["gaps"])
                self.assertEqual(report["delivery_check"]["unconfirmed_parts"], [2])
                self.assertEqual(report["confirmed_answers"], 2)

    def test_unlabelled_legacy_receipts_have_no_invented_ordinals(self):
        rows = self.numbered_delivery([1, 2], count=2)
        for row in rows:
            row.pop("delivery_id", None)
        report = build_report({"shift": rows}, {})["pairs"][0]["baseline"]
        self.assertEqual(report["state"], "passed")
        self.assertEqual(report["confirmed_answers"], 2)
        self.assertIsNone(report["delivery_check"])

    def test_known_submissions_without_a_receiver_remain_unconfirmed(self):
        rows = self.numbered_delivery([], count=2)
        report = build_report({"shift": rows}, {})["pairs"][0]["baseline"]
        self.assertEqual(report["state"], "receipt_unknown")
        self.assertEqual(report["delivery_check"]["unconfirmed_parts"], [1, 2])
        self.assertEqual(report["first_backend_answer_ms"], 1)
        self.assertIsNone(report["first_answer_ms"])

    def test_mixed_numbering_preserves_known_timing_without_guessing_which_part(self):
        rows = self.numbered_delivery([1, 3])
        rows[1].pop("delivery_id")
        rows.insert(1, event("shift", "received", 11, purpose="progress", medium="text", verified=True))
        report = build_report({"shift": rows}, {})["pairs"][0]["baseline"]
        self.assertEqual(report["first_backend_answer_ms"], 1)
        self.assertEqual(report["first_progress_ms"], 1)
        self.assertIn("unidentified_delivery", report["gaps"])
        self.assertIsNone(report["delivery_check"]["unconfirmed_parts"])

    def test_acknowledged_failure_never_counts_as_a_fast_answer(self):
        events = [
            event("case", "ingress", 0),
            event("case", "received", 2, purpose="progress", medium="text", verified=True),
            event("case", "submitted", 5, purpose="status", medium="text", status="submitted"),
            event("case", "received", 6, purpose="status", medium="text", verified=True),
            event("case", "end", 7, status="failed", expectation="text"),
        ]
        pair = build_report({"case": events}, {"case": events})["pairs"][0]
        self.assertFalse(pair["comparable"])
        row = pair["baseline"]
        self.assertEqual(row["state"], "failed")
        self.assertEqual(row["first_progress_ms"], 2)
        self.assertEqual(row["confirmed_answers"], 0)
        self.assertEqual(row["first_backend_status_ms"], 5)
        self.assertIsNone(row["first_backend_answer_ms"])
        self.assertIsNone(row["first_backend_coverage"])
        self.assertIsNone(row["last_submission_coverage"])
        self.assertIsNone(row["first_answer_ms"])
        self.assertIsNone(row["final_answer_ms"])

    def test_independent_jsonl_report_only_keeps_complete_numeric_attempts(self):
        from tools.acceptance.report import read_events

        attempts = [dict(status=504, ms=51, error="私有原话", account="私有账号"), dict(status=200, ms=12)]
        with TemporaryDirectory() as directory:
            source = Path(directory) / "events.jsonl"
            records = [event("wait", "ingress", 0),
                       event("wait", "model", 70, status="ok", start_ns=1000000,
                             gateway_tries="2", gateway_attempts=attempts),
                       event("wait", "model", 78, status="ok", start_ns=71000000, gateway_tries="2",
                             gateway_attempts=[attempts[0], dict(status="私有状态", ms=5)]),
                       event("wait", "end", 80, status="ok")]
            source.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf8")
            events = read_events(source)
            result = build_report(events, events)
        self.assertNotIn("私有", json.dumps(result, ensure_ascii=False))
        first, second = result["pairs"][0]["candidate"]["calls"]
        self.assertEqual(first["gateway_attempts"], [dict(status=504, ms=51), dict(status=200, ms=12)])
        self.assertIsNone(second["gateway_attempts"])

    def test_gateway_retries_do_not_inflate_application_attempts_or_invent_a_cause(self):
        timeline = [event("wait", "ingress", 0),
                    event("wait", "model", 69000, start_ns=1000000, status="ok", gateway_tries="3"),
                    event("wait", "submitted", 69010, purpose="answer", medium="text"),
                    event("wait", "received", 69015, purpose="answer", medium="text"),
                    event("wait", "end", 69016, status="ok")]
        previous = [dict(e) for e in timeline]
        previous[1].pop("gateway_tries")
        report = build_report({"wait": previous}, {"wait": timeline})
        pair = report["pairs"][0]
        self.assertIsNone(pair["baseline"]["gateway_extra_attempts"])
        self.assertEqual(pair["baseline"]["gateway_unknown_calls"], 1)
        current = pair["candidate"]
        self.assertEqual(current["accounting"]["retries"]["calls"], 0)
        self.assertEqual(current["gateway_extra_attempts"], 2)
        self.assertEqual(current["gateway_unknown_calls"], 0)
        self.assertIn("缺少逐次原因", current["gateway_retry_detail"])
        self.assertEqual(report["summary"]["candidate"][0]["gateway_extra_attempts"], 2)

    def test_accounting_preserves_failed_retried_and_background_calls_and_unknown_input(self):
        known_usage = {"prompt_tokens": 20, "prompt_tokens_details": {"cached_tokens": 0}}
        events = [
            event("case", "ingress", 0),
            event("case", "model", 2, phase="preparation", status="ok", usage=known_usage),
            event("case", "model", 3, purpose="写回复", start_ns=2_000_000, status="failed",
                  attempt_kind="writing", error="TimeoutError"),
            event("case", "model", 4, attempt_kind="retry", status="failed", error="TimeoutError"),
            event("case", "model", 5, attempt_kind="fallback", status="ok", usage=known_usage),
            event("case", "model", 6, accounting_scope="background_memory", status="ok", usage=known_usage),
            event("case", "received", 7, purpose="answer", medium="text"),
            event("case", "end", 8, answer_correct=False),
        ]
        pair = build_report({"case": events}, {"case": events})["pairs"][0]
        self.assertFalse(pair["comparable"])
        self.assertEqual(pair["baseline"]["state"], "passed")
        self.assertFalse(pair["baseline"]["answer_correct"])
        accounting = pair["baseline"]["accounting"]
        self.assertEqual(accounting["preparation"]["calls"], 1)
        self.assertEqual(accounting["failures"]["calls"], 2)
        self.assertEqual(accounting["retries"]["calls"], 1)
        self.assertEqual(accounting["fallbacks"]["calls"], 1)
        self.assertEqual(accounting["background_memory"]["uncached_input_tokens"], 20)
        self.assertEqual(accounting["foreground"]["known_uncached_input_tokens"], 40)
        self.assertEqual(accounting["foreground"]["uncached_input_unknown_calls"], 2)
        self.assertIsNone(accounting["foreground"]["uncached_input_tokens"])
        self.assertEqual(quantiles(range(1, 21)), {"n": 20, "p50": 10.5, "p90": 18, "p95": 19, "worst": 20})
        self.assertIsNone(quantiles([])["p90"])

    def test_voice_script_is_context_not_a_delivery_or_an_error(self):
        script = [event("read", "ingress", 100), event("read", "voice_source", 103, body="取件编号五零八")]
        finish = event("read", "end", 130, status="ok", expectation="voice")
        actual = [*script, event("read", "submitted", 115, purpose="answer", medium="voice", delivery_id=5),
                  event("read", "received", 120, purpose="answer", medium="voice", delivery_id=5, verified=True), finish]
        result = build_report({"read": [*script, finish]}, {"read": actual})
        pair, = result["pairs"]
        self.assertEqual(pair["baseline"]["state"], "no_answer")
        self.assertIsNone(pair["baseline"]["first_answer_ms"])
        self.assertEqual(pair["candidate"]["state"], "passed")
        self.assertEqual(pair["candidate"]["first_answer_ms"], 20)
        self.assertNotIn("取件编号", json.dumps(result, ensure_ascii=False))

    def test_receipt_boundaries_and_overlapping_work(self):
        events = [
            event("sample", "ingress", 100),
            event("sample", "progress", 102),
            event("sample", "received", 105, purpose="progress", medium="text"),
            event("sample", "submitted", 106, purpose="answer"),
            event("sample", "received", 107, purpose="answer", medium="text", verified=False),
            event("sample", "received", 120, purpose="answer", medium="text", verified=True),
            event("sample", "received", 131, purpose="answer", medium="text", verified=True),
            event("sample", "stage", 111, stage="queue", start_ns=101_000_000),
            event("sample", "stage", 123, stage="prepare", start_ns=107_000_000),
            event("sample", "model", 119, start_ns=112_000_000, model="group/bot",
                  provider="gateway", purpose="answer", fixture=True,
                  usage=dict(prompt_tokens=100, prompt_tokens_details=dict(cached_tokens=80))),
            event("sample", "model", 122, start_ns=117_000_000, model="group/bot",
                  provider="gateway", purpose="answer", fixture=False),
            event("sample", "end", 130, status="ok", expectation="text"),
        ]
        result = build_report({"sample": events}, {"sample": events})
        before = result["pairs"][0]["baseline"]
        self.assertEqual(before["state"], "passed")
        self.assertEqual(before["first_progress_signal_ms"], 2)
        self.assertEqual(before["first_progress_ms"], 5)
        self.assertEqual(before["first_answer_ms"], 20)
        self.assertEqual(before["final_answer_ms"], 20)
        self.assertEqual(before["last_submission_ms"], 6)
        self.assertEqual(before["first_backend_coverage"],
                         {"covered_ms": 5, "unlocated_ms": 1, "stage_ms": {"queue": 5}})
        self.assertEqual(before["late_receipts"], 1)
        self.assertEqual(before["unverified_receipts"], 1)
        coverage = before["first_answer_coverage"]
        self.assertEqual(coverage["covered_ms"], 19)
        self.assertEqual(coverage["unlocated_ms"], 1)
        self.assertGreater(sum(coverage["stage_ms"].values()), coverage["covered_ms"])
        buckets = {bucket["evidence"]: bucket for bucket in before["model_cache"]}
        self.assertEqual(buckets["fixture"]["cache_token_numerator"], 80)
        self.assertEqual(buckets["fixture"]["cache_token_denominator"], 100)
        self.assertEqual(buckets["live"]["cache_unknown_calls"], 1)
        self.assertIsNone(buckets["live"]["cache_token_denominator"])

    def test_missing_end_duplicate_ingress_and_failed_delivery_remain_visible(self):
        baseline = {"missing": [event("missing", "ingress", 1)],
                    "duplicate": [event("duplicate", "ingress", 1), event("duplicate", "ingress", 2),
                                  event("duplicate", "end", 3)],
                    "failed": [event("failed", "ingress", 1),
                               event("failed", "received", 2, purpose="answer", medium="voice"),
                               event("failed", "end", 3, expectation="voice", status="wrong_recipient")],
                    "unknown": [event("unknown", "ingress", 1),
                                event("unknown", "submitted", 2, purpose="answer"),
                                event("unknown", "receipt_unknown", 3),
                                event("unknown", "end", 4, expectation="text")]}
        result = build_report(baseline, {})
        pairs = {pair["case_id"]: pair for pair in result["pairs"]}
        self.assertEqual(pairs["missing"]["baseline"]["gaps"], ["missing_end"])
        self.assertEqual(pairs["duplicate"]["baseline"]["gaps"], ["duplicate_ingress"])
        self.assertEqual(pairs["failed"]["baseline"]["state"], "failed")
        self.assertEqual(pairs["failed"]["baseline"]["first_answer_ms"], 1)
        self.assertIsNone(pairs["failed"]["baseline"]["final_answer_ms"])
        self.assertIsNone(pairs["failed"]["first_answer_delta_ms"])
        self.assertEqual(pairs["unknown"]["baseline"]["state"], "receipt_unknown")
        self.assertEqual(result["summary"]["baseline"][0]["first_answer_ms"]["n"], 0)
        self.assertEqual(result["summary"]["baseline"][0]["total"], 4)

    def test_provider_input_totals_and_unknown(self):
        anthropic = normalize_usage(dict(usage=dict(input_tokens=10, cache_read_input_tokens=30,
                                                    cache_creation_input_tokens=60)))
        self.assertEqual((anthropic["input_tokens"], anthropic["cache_read_tokens"]), (100, 30))
        gemini = normalize_usage(dict(usageMetadata=dict(promptTokenCount=40, cachedContentTokenCount=0)))
        self.assertEqual((gemini["input_tokens"], gemini["cache_read_tokens"]), (40, 0))
        deepseek = normalize_usage(dict(prompt_cache_hit_tokens=8, prompt_cache_miss_tokens=12))
        self.assertEqual((deepseek["input_tokens"], deepseek["cache_read_tokens"]), (20, 8))
        self.assertIsNone(normalize_usage(dict(input_tokens=20))["cache_read_tokens"])

    def test_unavailable_replay_keeps_its_reason_and_missing_boundaries(self):
        events = [event("H01", "end", 2, status="blocked", expectation="image",
                        reasons=["未提供经核对的图片生成或接收替身"])]
        report = build_report({"H01": events}, {"H01": events})
        pair = report["pairs"][0]
        self.assertEqual(pair["baseline"]["state"], "blocked")
        self.assertEqual(pair["baseline"]["reasons"], ["未提供经核对的图片生成或接收替身"])
        self.assertEqual(pair["baseline"]["gaps"], ["missing_ingress"])
        self.assertFalse(pair["comparable"])

    def test_text_fixture_mismatch_remains_visible_without_exporting_content(self):
        events = [event("R05", "ingress", 1),
                  event("R05", "received", 2, purpose="answer", medium="text", content="private"),
                  event("R05", "end", 3, status="failed", expectation="answer", text_matches_fixture=False,
                        historical_text_parts=1, actual_text_parts=2, historical_answer_roles_known=False)]
        row = build_report({"R05": events}, {})["pairs"][0]["baseline"]
        self.assertEqual(row["state"], "failed")
        self.assertEqual(row["text_check"], dict(text_matches_fixture=False, historical_text_parts=1,
                                                actual_text_parts=2, historical_answer_roles_known=False))
        self.assertNotIn("private", json.dumps(row))

    def test_wrong_delivery_medium_preserves_observed_end_to_end_time(self):
        events = [event("R01", "ingress", 1),
                  event("R01", "received", 11, purpose="answer", medium="text"),
                  event("R01", "end", 12, status="failed", expectation="voice")]
        row = build_report({"R01": events}, {})["pairs"][0]["baseline"]
        self.assertIsNone(row["first_answer_ms"])
        self.assertEqual(row["first_observed_answer_ms"], 10)
        self.assertEqual(row["last_answer_ms"], 10)

    def test_history_separates_backend_success_from_status_and_receiver(self):
        history = [
            event("H01", "ingress", 1, source="history"),
            event("H01", "submitted", 1, purpose="progress", status="failed"),
            event("H01", "submitted", 1, purpose="status", verified=False),
            event("H01", "submitted", 2, purpose="status", status="submitted"),
            event("H01", "received", 3, purpose="status", medium="text"),
            event("H01", "submitted", 4, purpose="answer", status="failed"),
            event("H01", "submitted", 5, purpose="answer", status="submitted"),
            event("H01", "submitted", 7, purpose="answer", status="submitted"),
            event("H01", "stage", 8, stage="writer", start_ns=3_000_000),
            event("H01", "end", 9, status="submitted", expectation="text"),
        ]
        row = build_report({"H01": history}, {})["pairs"][0]["baseline"]
        self.assertEqual(row["state"], "backend_only")
        self.assertEqual(row["gaps"], ["missing_receiver_confirmation"])
        self.assertEqual(row["first_backend_answer_ms"], 4)
        self.assertEqual(row["first_submission_ns"], 5_000_000)
        self.assertEqual(row["last_submission_ns"], 7_000_000)
        self.assertIsNone(row["first_backend_progress_ms"])
        self.assertEqual(row["first_backend_status_ms"], 1)
        self.assertEqual(row["first_backend_coverage"]["covered_ms"], 2)
        self.assertEqual(row["last_submission_coverage"]["covered_ms"], 4)
        for name in ("first_backend", "last_submission"):
            split = row[name + "_coverage"]
            total = row["first_backend_answer_ms" if name == "first_backend" else "last_submission_ms"]
            self.assertEqual(split["covered_ms"] + split["unlocated_ms"], total)
        self.assertIsNone(row["first_answer_ms"])
        self.assertIsNone(row["final_answer_ms"])

    def test_cost_coverage_only_counts_explicit_amounts_and_usage_sources(self):
        events = [
            event("R01", "ingress", 1),
            event("R01", "model", 2, model="gemini", fixture=False, cost_usd=0.002,
                  cost_source="matched export", price_source="reported",
                  usageMetadata=dict(promptTokenCount=40, cachedContentTokenCount=12)),
            event("R01", "model", 3, model="gemini", fixture=False,
                  usage=dict(usageMetadata=dict(promptTokenCount=20, cachedContentTokenCount=0))),
            event("R01", "model", 4, model="gemini", fixture=True, usage_source="fixture"),
            event("R01", "end", 5),
        ]
        row = build_report({"R01": events}, {})["pairs"][0]["baseline"]
        buckets = {bucket["evidence"]: bucket for bucket in row["model_cache"]}
        live = buckets["live"]
        self.assertEqual((live["cache_token_numerator"], live["cache_token_denominator"]), (12, 60))
        self.assertEqual((live["cost_known_calls"], live["cost_unknown_calls"]), (1, 1))
        self.assertEqual((live["cost_source_known_calls"], live["price_source_known_calls"]), (1, 1))
        self.assertEqual(live["known_cost_usd"], 0.002)
        self.assertIsNone(buckets["fixture"]["known_cost_usd"])

    def test_cli_keeps_simulation_and_history_separate_without_output_content(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            cases = []
            for key, simulated in (("T01", False), ("T02", True)):
                cases.extend([
                    event(key, "ingress", 10),
                    event(key, "received", 22, purpose="answer", medium="text", simulated=simulated,
                          message_id="private-message-id", content="private message"),
                    event(key, "end", 23, expectation="text"),
                ])
            for filename in ("baseline.jsonl", "candidate.jsonl"):
                (root / filename).write_text("\n".join(map(json.dumps, cases)), encoding="utf8")
            (root / "manifest.json").write_text(json.dumps({"cases": [
                dict(case_id="T01", source="history", cohort="history"),
                dict(case_id="T02", source="wechat", cohort="sample"),
            ]}), encoding="utf8")
            with contextlib.redirect_stdout(io.StringIO()) as console:
                main(["--baseline", str(root / "baseline.jsonl"), "--candidate", str(root / "candidate.jsonl"),
                      "--manifest", str(root / "manifest.json"), "--out", str(root / "out")])
            payload = (root / "out" / "report.json").read_text(encoding="utf8")
            table = (root / "out" / "paired.tsv").read_text(encoding="utf8")
            self.assertNotIn("private", payload + table)
            report = json.loads(payload)
            self.assertEqual([(r["source"], r["cohort"]) for r in report["summary"]["baseline"]],
                             [("history", "history"), ("offline", "sample")])
            self.assertEqual(report["pairs"][0]["first_answer_delta_ms"], 0)
            self.assertIn("2", console.getvalue())


if __name__ == "__main__":
    unittest.main()
