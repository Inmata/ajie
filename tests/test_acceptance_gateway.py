import json
import unittest
from urllib.request import Request

from tools.acceptance.gateway import HELIUM_LOW, offline_judge, reconcile_billing
from tools.acceptance.report import build_report


class GatewayBillingTest(unittest.TestCase):
    def test_helium_request_overrides_group_and_logs_must_confirm_the_route(self):
        request = Request("http://127.0.0.1:3425/v1/chat/completions")
        payload = dict(model="group/bot", messages=[{"role": "user", "content": "测试"}], reasoning_effort="none")
        HELIUM_LOW.pin(request, payload)
        self.assertEqual(json.loads(request.data), dict(model="agy-tui/gemini-helium", messages=payload["messages"],
                                                       reasoning_effort="low"))
        evidence = dict(pinned_route=True, model=payload["model"], provider="agy-tui", served_model="gemini-helium",
                        reasoning_effort="low", tier_sent="", gateway_tries="")
        self.assertTrue(HELIUM_LOW.verified(evidence))
        for changes in (dict(reasoning_effort="high"), dict(provider="agy-cli"), dict(gateway_tries="2")):
            self.assertFalse(HELIUM_LOW.verified(dict(evidence, **changes)))

    def test_real_comparison_uses_offline_decisions(self):
        inputs = {"questions": {"a": {"type": "noul"}, "b": {"type": "choice", "criteria": {"x": "", "y": ""}}}}
        self.assertEqual(offline_judge(None, inputs),
                         {"a": {"noul": 0.0}, "b": {"probabilities": {"x": .5, "y": .5}}})

    def test_judge_for_plain_chat_does_not_trigger_lookup_by_combining_uncertain_votes(self):
        labels = ("topic", "person", "bot", "material", "none")
        inputs = {"questions": {"history": {"type": "choice", "criteria": dict.fromkeys(labels)}}}
        self.assertEqual(offline_judge(None, inputs)["history"]["probabilities"]["none"], 1)

    def test_http_success_with_an_unusable_draft_is_an_application_failure(self):
        from contextlib import ExitStack
        from http.server import BaseHTTPRequestHandler
        from io import StringIO

        from support.loopback import local_server
        from tools.acceptance.gateway import monitor_gateway
        from tools.acceptance.replay import CASE, Events, bound
        from tools.acceptance.report import account_calls, model_call
        from wxbot_framework.integrations.llm import LLMClient, LLMFormatError

        drafts = iter([("length", "只写完一半"), ("stop", " "), ("stop", "完整答复")])

        class Gateway(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                reason, content = next(drafts)
                result = dict(model="gemini-helium", choices=[dict(finish_reason=reason, message=dict(content=content))])
                data = json.dumps(result).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        stream = StringIO()
        events = Events([dict(case_id="a", cohort="synthetic")], stream, offline_gateway=True)
        with local_server(Gateway) as server, ExitStack() as stack, bound(CASE, "a"):
            client = LLMClient(dict(base_url=f"http://127.0.0.1:{server.server_port}/v1",
                                    model=HELIUM_LOW.model, api_key="test"))
            monitor_gateway(stack, events, CASE, {}, route=HELIUM_LOW)
            for _ in range(2):
                with self.assertRaises(LLMFormatError):
                    client.complete_text("回答问题", "还有几个？")
            self.assertEqual(client.complete_text("回答问题", "还有几个？"), "完整答复")
        calls = [model_call(json.loads(line), "offline") for line in stream.getvalue().splitlines()]
        self.assertEqual([c["status"] for c in calls], ["failed", "failed", "ok"])
        self.assertEqual([c["http_status"] for c in calls], [200, 200, 200])
        self.assertEqual([c["error"] for c in calls], ["LLMFormatError", "LLMFormatError", None])
        self.assertNotIn("只写完一半", stream.getvalue())
        counts = account_calls(calls)
        self.assertEqual((counts["foreground"]["calls"], counts["failures"]["calls"], counts["retries"]["calls"]),
                         (3, 2, 2))

    def test_gateway_retry_keeps_only_timings_and_status_for_a_matched_route(self):
        from subprocess import CompletedProcess, TimeoutExpired
        from unittest.mock import patch

        event = dict(kind="model", case_id="a", start_ns=1, at_ns=70001_000_000,
                     status="ok", model=HELIUM_LOW.model, response_id="out")
        row = dict(requested_model=HELIUM_LOW.model, response_id="out", status="200", route_id="55", tries="2")
        trace = dict(id=55, asked=HELIUM_LOW.model, done=True, ms=70000, status=200,
                     tries=[dict(done=True, status=504, ms=63500, error="敏感原文", account="敏感账号"),
                            dict(done=True, status=200, ms=5500)])
        with patch("tools.acceptance.gateway.subprocess.run") as command:
            command.return_value = CompletedProcess([], 0, stdout=json.dumps(trace))
            call, = reconcile_billing([event], [row])
            self.assertEqual(command.call_args.args[0], ["magpie", "route", "55", "--json"])
            self.assertNotIn("敏感", json.dumps(call, ensure_ascii=False))
            self.assertEqual(call["gateway_attempts"], [dict(status=504, ms=63500), dict(status=200, ms=5500)])
            events = [dict(case_id="a", kind="ingress", at_ns=0), call,
                      dict(case_id="a", kind="end", at_ns=70100_000_000, status="ok")]
            measured = build_report({"a": events}, {"a": events})["pairs"][0]["candidate"]
            self.assertEqual(measured["calls"][0]["gateway_attempts"], call["gateway_attempts"])
            self.assertEqual(measured["gateway_extra_attempts"], 1)
            self.assertEqual(measured["accounting"]["retries"]["calls"], 0)
            self.assertIn("504（63500 毫秒） → 200（5500 毫秒）", measured["gateway_retry_detail"])
            command.reset_mock()
            list(reconcile_billing([event], [dict(row, tries="")]))
            list(reconcile_billing([event], [row, row]))
            command.assert_not_called()
            for invalid in (dict(id=56), dict(asked="other"), dict(tries=trace["tries"][:1]),
                            dict(tries=[trace["tries"][0], dict(ms="敏感原文", status=200)])):
                command.return_value = CompletedProcess([], 0, stdout=json.dumps(dict(trace, **invalid)))
                self.assertIsNone(next(reconcile_billing([event], [row])).get("gateway_attempts"))
            command.side_effect = TimeoutExpired("magpie", 10)
            self.assertEqual(next(reconcile_billing([event], [row]))["gateway_tries"], "2")

    def test_matches_only_an_unambiguous_response_id_and_request_route(self):
        def model(case, response):
            return dict(case_id=case, kind="model", model="group/bot", response_id=response)

        events = [model("R01", "ok"), model("R02", "duplicate"), model("R03", "duplicate"),
                  model("R04", "wrong-route"), model("R05", None)]
        charges = [dict(response_id="ok", status="200", requested_model="group/bot", cost_usd="0.02",
                        provider="test-provider", served_model="test-model"),
                   dict(response_id="duplicate", status="200", requested_model="group/bot", cost_usd="0.06"),
                   dict(response_id="wrong-route", status="200", requested_model="another-model", cost_usd="0.08")]
        replayed = list(reconcile_billing(events, charges))
        self.assertEqual(replayed[0]["cost_usd"], 0.02)
        self.assertEqual(replayed[0]["provider"], "test-provider")
        self.assertTrue(all("cost_usd" not in row for row in replayed[1:]))
