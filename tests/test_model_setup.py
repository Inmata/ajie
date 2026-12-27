"""只使用本机模拟的模型服务和临时设置。"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import ssl
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import URLError

from ajie import model_setup
from ajie.model_setup import discover_models, model_problem
from ajie.settings import Settings
from wxbot_framework.integrations import llm


KEY = "synthetic-discovery-key"
PRIVATE = "private-error-detail"


class ModelService(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        server = self.server
        server.requests.append((self.command, self.path, self.headers.get("Authorization")))
        if server.pause:
            server.pause.wait(2)
            return
        self.send_response(server.status)
        if server.status == 302:
            self.send_header("Location", server.location)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(server.body)))
        self.end_headers()
        self.wfile.write(server.body)

    def do_POST(self):
        self.server.payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.do_GET()


class ModelSetupTest(unittest.TestCase):
    def start_service(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), ModelService)
        server.requests = []
        server.status = 200
        server.body = json.dumps({"error": PRIVATE + KEY}).encode()
        server.pause = None
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def setUp(self):
        self.enterContext(patch("urllib.request.proxy_bypass", return_value=True))
        self.store = Settings(self.enterContext(tempfile.TemporaryDirectory()))
        self.service = self.start_service()
        self.address = f"http://127.0.0.1:{self.service.server_port}/private-endpoint/v1/"

    def save(self, **values):
        self.store.apply(self.store.load()["revision"], {"llm." + k: v for k, v in values.items()})

    def check_safe(self, text):
        for fragment in (KEY, PRIVATE, "private-endpoint", "127.0.0.1", "localhost", "http://", "Bearer"):
            self.assertNotIn(fragment, text)

    def test_discover_without_model_uses_saved_key_and_only_returns_unique_ids(self):
        self.save(base_url=self.address, api_key=KEY, model="")
        self.service.body = json.dumps({"data": [
            {"id": "provider/chat", "description": PRIVATE}, {"id": " other "},
            {"id": "provider/chat"}, {"id": ""}, {"id": 3}, None, {}]}).encode()
        before = self.store.load()
        self.assertEqual([], self.service.requests)
        self.assertEqual({"models": ["provider/chat", "other"]}, discover_models(self.store))
        self.assertEqual([("GET", "/private-endpoint/v1/models", "Bearer " + KEY)], self.service.requests)
        self.assertEqual(before, self.store.load())

    def test_requires_saved_credentials_before_sending(self):
        with self.assertRaisesRegex(ValueError, "保存"):
            discover_models(self.store)
        self.save(base_url=self.address)
        with self.assertRaisesRegex(ValueError, "密钥"):
            discover_models(self.store)
        self.assertEqual([], self.service.requests)

    def test_invalid_pasted_key_rejected_before_save_without_echo(self):
        before = self.store.load()
        for setting in ("api_key", "jev.api_key"):
            for separator in ("\n", "\r", "\t", "\0", "中文"):
                with self.subTest(setting=setting, separator=separator):
                    with self.assertRaisesRegex(ValueError, "密钥") as caught:
                        self.save(**{setting: KEY + separator + PRIVATE})
                    self.check_safe(str(caught.exception))
                    self.assertEqual(before, self.store.load())
        self.assertEqual([], self.service.requests)

    def test_standard_chat_and_default_learning_omit_provider_specific_fields(self):
        self.save(base_url=self.address, api_key=" " + KEY + "\r\n", model="chat")
        self.service.body = json.dumps({"choices": [{"message": {"content": "正文"}}]}).encode()
        for factory in (llm.LLMClient.from_file, llm.LLMClient.learning_from_file):
            with self.subTest(factory=factory.__name__):
                client = factory(self.store.path)
                self.assertEqual("正文", client.complete_text("连接检查", "合成测试"))
                self.assertEqual(("POST", "/private-endpoint/v1/chat/completions", "Bearer " + KEY),
                                 self.service.requests[-1])
                self.assertNotIn("thinking", self.service.payload)
                self.assertNotIn("reasoning_effort", self.service.payload)
        self.save(reasoning_effort="low")
        llm.LLMClient.from_file(self.store.path).complete_text("连接检查", "合成测试")
        self.assertEqual("low", self.service.payload["reasoning_effort"])
        self.assertNotIn("thinking", self.service.payload)

    def test_magpie_main_and_explicit_learning_route_keep_their_own_protocols(self):
        self.save(base_url=self.address, api_key=KEY, model="main", reasoning_effort="low", **{
            "magpie_tools.base_url": f"http://127.0.0.1:{self.service.server_port}",
            "learning.model": "learning", "learning.reasoning_effort": "medium"})
        self.service.body = json.dumps({"choices": [{"message": {"content": "{}"}}]}).encode()
        llm.LLMClient.from_file(self.store.path).complete_json("连接检查", "合成测试")
        self.assertEqual("main", self.service.payload["model"])
        self.assertEqual("low", self.service.payload["reasoning_effort"])
        self.assertEqual({"type": "disabled"}, self.service.payload["thinking"])
        llm.LLMClient.learning_from_file(self.store.path).complete_json("连接检查", "合成测试")
        self.assertEqual("learning", self.service.payload["model"])
        self.assertEqual("medium", self.service.payload["reasoning_effort"])
        self.assertNotIn("thinking", self.service.payload)

    def test_existing_invalid_key_is_not_echoed_by_chat_or_discovery(self):
        self.save(base_url=self.address, api_key=KEY, model="chat")
        data = self.store.load()
        data["llm"]["api_key"] = KEY + "\n" + PRIVATE
        self.store.save(data)
        with self.assertRaisesRegex(ValueError, "密钥") as caught:
            discover_models(self.store)
        self.check_safe(str(caught.exception))
        client = llm.LLMClient.from_file(self.store.path)
        with self.assertRaisesRegex(llm.LLMAuthError, "密钥") as chat:
            client.complete_text("连接检查", "合成测试")
        self.check_safe(str(chat.exception))
        self.assertEqual([], self.service.requests)

    def test_redirect_never_reaches_another_service(self):
        other = self.start_service()
        self.save(base_url=self.address, api_key=KEY)
        self.service.status = 302
        self.service.location = f"http://localhost:{other.server_port}/{PRIVATE}"
        with self.assertRaisesRegex(ValueError, "跳转") as caught:
            discover_models(self.store)
        self.check_safe(str(caught.exception))
        self.assertEqual([], other.requests)

    def test_manual_entry_for_unsupported_or_empty_list(self):
        self.save(base_url=self.address, api_key=KEY)
        for status, body in ((404, self.service.body), (405, self.service.body),
                             (200, self.service.body), (200, PRIVATE.encode()), (200, b'{"data":[]}'),
                             (200, b"x" * (model_setup.LIST_LIMIT + 1))):
            with self.subTest(status=status, size=len(body)):
                self.service.status, self.service.body = status, body
                with self.assertRaisesRegex(ValueError, "手动填写") as caught:
                    discover_models(self.store)
                self.check_safe(str(caught.exception))

    def test_discovery_timeout_is_independent_of_chat(self):
        self.save(base_url=self.address, api_key=KEY, chat_timeout_seconds=90)
        self.service.pause = threading.Event()
        self.addCleanup(self.service.pause.set)
        with patch.object(model_setup, "LIST_TIMEOUT", 0.15):
            with self.assertRaisesRegex(ValueError, "超时") as caught:
                discover_models(self.store)
        self.check_safe(str(caught.exception))

    def test_http_failures_in_discovery_and_chat_do_not_quote_response_or_url(self):
        self.save(base_url=self.address, api_key=KEY, model="chat")
        client = llm.LLMClient.from_file(self.store.path)
        for status, hint in ((401, "密钥"), (402, "余额"), (403, "密钥"), (429, "额度"),
                             (503, "稍后"), (504, "超时"), (400, "推理档位"), (404, "根地址")):
            with self.subTest(status=status):
                self.service.status = status
                with self.assertRaises(ValueError) as caught:
                    discover_models(self.store)
                self.check_safe(str(caught.exception))
                self.assertIn(hint if status != 400 else "手动填写", str(caught.exception))
                with self.assertRaises(llm.LLMError) as chat:
                    client.complete_text("连接检查", "合成测试")
                message = model_problem(chat.exception)
                self.assertIn(hint, message)
                self.check_safe(message)

    def test_connection_cause_and_model_error_types(self):
        problem = llm.LLMConnectionError(PRIVATE)
        problem.__cause__ = URLError(ssl.SSLCertVerificationError(PRIVATE))
        for failure, hint in ((problem, "证书"), (llm.LLMTimeoutError(KEY), "超时"),
                              (llm.LLMConnectionError(KEY), "网络"), (llm.LLMAuthError(KEY), "密钥"),
                              (llm.LLMContentBlocked(PRIVATE), "话题"), (llm.LLMFormatError(KEY), "对话"),
                              (llm.LLMError(self.address), "模型 ID")):
            with self.subTest(hint=hint):
                message = model_problem(failure)
                self.check_safe(message)
                self.assertIn(hint, message)
