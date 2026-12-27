"""用验收工具实际输出的字段核对收件与模型归属。"""
from copy import deepcopy
from unittest import TestCase

from eval.from_replay import prelude, response, with_context
from tools.acceptance.scenes import scenarios


class ReviewImport(TestCase):
    def setUp(self):
        record = dict(provider="agy-tui", model="agy-tui/gemini-helium", served_model="gemini-helium",
                      purpose="写回复", response_id="local-receipt", status="ok")
        self.data = dict(cohort="synthetic", calls=[dict(**record, gateway_tries="", evidence="live",
                                                        reasoning_effort="low")],
                         ingress_ns=100, end_ns=5000100, confirmed_answers=2)
        self.stream = [dict(cohort="synthetic", kind="model", pinned_route=True, **record)]
        for n, purpose, text in ((1, "progress", "我去翻翻。"), (2, "answer", "在园区。"), (3, "answer", "东门。")):
            self.stream.append(dict(cohort="synthetic", kind="received", purpose=purpose, body=text,
                                    at_ns=n*1000000+100, verified=True, medium="text"))

    def test_public_answer_uses_received_pieces_and_includes_history(self):
        result = response(self.data, self.stream)
        self.assertNotIn("local-receipt", str(result))
        self.assertEqual([(e["kind"], e["text"], e["at_ms"]) for e in result["events"]],
                         [("progress", "我去翻翻。", 1), ("answer", "在园区。", 2), ("answer", "东门。", 3)])
        request = next(q for q in scenarios() if q["case_id"] == "TONE01-1")
        context = with_context({"context": "本轮提问"}, prelude(request))["context"]
        self.assertIn("提问者：" + request["snapshot"][0]["text"], context)
        self.assertIn("A 姐：" + request["snapshot"][1]["text"], context)
        self.assertNotIn("wxid_", context)

    def test_review_distinguishes_the_creator_from_the_speaker_without_account_ids(self):
        samples = {q["case_id"]: q for q in scenarios()}
        for key, role in (("SELF07-1", "另一位群友"), ("KEEP20-1", "提问者")):
            lines = prelude(samples[key])
            self.assertEqual([name for name, text in lines if "创造者" in name], [role + "（阿岚，创造者）"])
            self.assertNotIn("wxid_", str(lines))

    def test_direct_reply_accepts_verified_restricted_writing_only_when_purposes_match(self):
        self.data["calls"][0]["purpose"] = "点名后的文字答复"
        with self.assertRaisesRegex(ValueError, "回执不匹配"):
            response(self.data, self.stream)
        self.stream[0]["purpose"] = "点名后的文字答复"
        result = response(self.data, self.stream)
        self.assertEqual(result["route"]["writing_calls"], 1)
        self.assertEqual([x["text"] for x in result["events"] if x["kind"] == "answer"], ["在园区。", "东门。"])
        self.data["calls"][0]["purpose"] = "写回复"
        with self.assertRaisesRegex(ValueError, "回执不匹配"):
            response(self.data, self.stream)
        self.data["calls"][0]["purpose"] = self.stream[0]["purpose"] = "核对回复"
        with self.assertRaisesRegex(ValueError, "回执不匹配"):
            response(self.data, self.stream)

    def test_rewrite_keeps_both_model_calls_and_only_the_delivered_answer(self):
        self.stream.insert(0, dict(self.stream[0], response_id="first"))
        self.data["calls"].insert(0, dict(self.data["calls"][0], response_id="first"))
        result = response(self.data, self.stream)
        self.assertEqual(result["route"]["writing_calls"], 2)
        self.assertEqual([e["kind"] for e in result["events"]], ["progress", "answer", "answer"])
        self.assertNotIn("first", str(result))
        self.data["calls"][0]["gateway_tries"] = "2"
        with self.assertRaisesRegex(ValueError, "回执不匹配"):
            response(self.data, self.stream)
        self.data["calls"][0] = self.data["calls"][-1]
        self.stream[0] = self.stream[1]
        with self.assertRaisesRegex(ValueError, "回执不匹配"):
            response(self.data, self.stream)

    def test_rejects_incomplete_or_misattributed_evidence(self):
        for key, value in (("gateway_tries", "2"), ("response_id", "another"), ("reasoning_effort", "high"),
                           ("evidence", "fixture"), ("provider", "other")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                bad = deepcopy(self.data)
                bad["calls"][0][key] = value
                response(bad, self.stream)
        with self.assertRaises(ValueError):
            response(self.data, self.stream[:-1])
        with self.assertRaises(ValueError):
            response({**self.data, "cohort": "history"}, self.stream)
