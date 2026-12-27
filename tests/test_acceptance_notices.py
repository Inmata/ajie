"""仅使用本地内存 HTTP 应答，核对真实接话接口、路由、时限和脱敏。"""
from contextlib import contextmanager
from io import BytesIO
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools.acceptance import notices
from wxbot_framework.integrations import llm


class NoticeChecks(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.out = root / "results"
        config = root / "offline.json"
        self.config = dict(base_url="http://127.0.0.1:1/v1", model="agy-tui/gemini-helium",
                           api_key="fixture-credential", reasoning_effort="low")
        config.write_text(json.dumps(self.config), encoding="utf-8")
        self.enterContext(patch.object(notices, "OUTPUT", self.out))
        self.enterContext(patch.object(notices, "CONFIG", config))
        self.enterContext(patch.object(llm, "urlopen", self.response))
        self.enterContext(patch.object(notices, "billing_rows", lambda elapsed: self.bills))
        self.payloads = []
        self.bills = []
        self.effort = "low"
        self.omit = False
        self.repeat = False

    @contextmanager
    def response(self, request, **kwargs):
        payload = json.loads(request.data)
        self.payloads.append(payload)
        number = len(self.payloads)
        self.assertEqual((payload["model"], payload["reasoning_effort"]), ("agy-tui/gemini-helium", "low"))
        self.assertEqual([m["role"] for m in payload["messages"]], ["system", "user"])
        key = f"private-response-{number}"
        if not self.omit:
            self.bills.append(dict(status="200", response_id=key, requested_model=payload["model"], provider="agy-tui",
                                   provider_account="private-account", served_model="gemini-helium", tries="1",
                                   cost_usd="0.003", effort=self.effort))
        draft = 1 if self.repeat and number == 2 else number
        body = dict(id=key, model="gemini-helium", choices=[dict(finish_reason="stop",
                    message={"role": "assistant", "content": f"合成候选{draft}。"})])
        response = BytesIO(json.dumps(body).encode())
        response.status = 200
        yield response

    def test_all_cases_use_actual_composer_and_one_local_judge_at_most(self):
        report = notices.run()
        self.assertTrue(report["complete"])
        self.assertEqual(report["calls"], len(notices.CASES))
        self.assertTrue(all(e["route_verified"] for e in report["gateway"]))
        self.assertEqual(len(self.payloads), report["calls"])
        for n, (case, row, payload) in enumerate(zip(notices.CASES, report["cases"], self.payloads, strict=True), 1):
            self.assertFalse(row["sent"])
            self.assertEqual(row["purpose"], "status" if case.task == "failure" else "progress")
            self.assertEqual(row["candidate"], f"合成候选{n}。")
            self.assertIn(case.question, payload["messages"][-1]["content"])
            self.assertEqual(row["offline_reviews"], 0 if case.task == "history" else 1)
            if case.name == "diagram":
                self.assertEqual([c.task for c in notices.CASES[n-3:n]], ["edit", "edit", "create"])
                draft = payload["messages"][-1]["content"]
                for recent in report["cases"][n-3:n-1]:
                    self.assertIn(recent["candidate"], draft)
                self.assertNotIn(report["cases"][n-4]["candidate"], draft)
            self.assertEqual(row["first_candidate_ms"], row["compose_ms"])
            self.assertEqual(row["http_calls"], 1)
        saved = "".join(p.read_text("utf-8") for p in self.out.iterdir())
        for private in ("private-response-", "private-account", "fixture-credential", "Authorization"):
            self.assertNotIn(private, saved)

    def test_history_writer_uses_remaining_notice_window(self):
        from contextlib import nullcontext
        from types import SimpleNamespace

        clock = [0]
        logger = logging.getLogger(__name__)
        writer = notices.StatusReplies(logger)
        self.addCleanup(writer.close)
        ctx = SimpleNamespace(llm_for=lambda *args, **kw: model, logger=logger)
        model = SimpleNamespace(complete_text=lambda *args, **kw: "我翻翻借纸龙头的那句话。")
        budget = notices.ReplyBudget(0, notices.STATUS_SECONDS, clock=lambda: clock[0])

        def slow_call(work, timeout):
            # 这次模型用时 9 秒，超过普通命令写手的时限，仍在本次进度窗口内。
            clock[0] += 9
            if timeout < 9:
                raise TimeoutError
            return work()

        with patch("wxbot_framework.conversation.mention_tools._within", slow_call):
            def compose():
                return writer.compose(None, ctx, notices.HISTORY, question="上次谁借的纸龙头？",
                                      personality=None, guard=nullcontext, budget=budget)
            self.assertEqual(compose(), "我翻翻借纸龙头的那句话。")
            clock[0] = notices.STATUS_SECONDS - 2
            self.assertEqual(compose(), "")

    def test_wrong_effort_in_actual_billing_is_not_accepted(self):
        self.effort = "high"
        with patch.object(notices, "CASES", notices.CASES[:1]):
            result = notices.run()
        self.assertFalse(result["complete"])
        self.assertFalse(result["route_audit"]["valid"])
        self.assertEqual(result["cases"][0]["outcome"], "unverified")

    def test_wording_context_follows_actual_stage_without_claiming_completion(self):
        from wxbot_framework.conversation import status_replies as status
        from tools.notice_eval import CASES

        notices.run()
        for case, payload in zip(notices.CASES, self.payloads, strict=True):
            system, user = [item["content"] for item in payload["messages"]]
            packet = json.loads(user)
            facts = packet.get("实际状态", packet.get("程序已确认的事实"))
            self.assertEqual(facts, case.facts)
            instruction = packet.get("这条回复需完成", system)
            if case.task == "failure":
                self.assertIn(status.RESULT_STYLE, instruction)
                self.assertNotIn(status.NOTICE_STYLE, instruction)
            elif case.task in ("history", "web"):
                self.assertIn(status.SEARCH_SYSTEM, instruction)
            else:
                self.assertIn(status.RECEIPT_SYSTEM, instruction)
                self.assertIn("还看不到图", instruction)
                self.assertNotIn(status.SEARCH_SYSTEM, instruction)
            for turn in CASES["different-tools"]:
                self.assertNotIn(turn.notice, instruction)

    def test_missing_bills_are_not_accepted(self):
        self.omit = True
        with patch.object(notices, "CASES", notices.CASES[:1]):
            result = notices.run()
        self.assertFalse(result["complete"])
        self.assertFalse(result["gateway"][0]["bill_matched"])

    def test_requests_cannot_exceed_limit(self):
        with patch.object(notices, "MAX_CALLS", 1):
            result = notices.run()
        self.assertEqual(len(self.payloads), 1)
        self.assertFalse(result["complete"])
        self.assertEqual(result["calls"], 1)

    def test_retry_after_repeated_model_output_is_charged_and_recorded(self):
        self.repeat = True
        with patch.object(notices, "CASES", notices.CASES[:2]):
            result = notices.run()
        self.assertTrue(result["complete"])
        self.assertEqual(result["calls"], 3)
        self.assertEqual(result["extra_calls"], 1)
        row = result["cases"][1]
        self.assertEqual([a["draft"] for a in row["attempts"]], ["合成候选1。", "合成候选3。"])
        self.assertEqual(row["candidate"], "合成候选3。")

    def test_late_wording_is_a_model_call_without_a_candidate(self):
        with patch.object(notices, "CASES", notices.CASES[2:3]):
            result = notices.run()
            case = result["cases"][0]
            case.update(candidate="", compose_ms=6000, first_candidate_ms=None)
            case["attempts"][0]["elapsed_ms"] = 6800
            calls = notices.Calls(None)
            calls.attempts = case["attempts"]
            calls.events = [dict(result["gateway"][0], kind="model", response_id="private-response-1")]
            measured = notices.reconcile([case], calls, self.bills)
        self.assertFalse(measured["complete"])
        self.assertEqual(measured["cases"][0]["outcome"], "late")
        self.assertEqual(measured["progress_ms"]["n"], 0)
        self.assertEqual(measured["calls"], 1)

    def test_nonlocal_gateway_never_reaches_transport(self):
        notices.CONFIG.write_text(json.dumps(dict(self.config, base_url="https://invalid.example")), encoding="utf-8")
        with self.assertRaises(ValueError):
            notices.run()
        self.assertFalse(self.payloads)
