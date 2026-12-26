import socket
import unittest
from http.server import BaseHTTPRequestHandler
from unittest.mock import patch

import test_history_chat_properties as http_fixtures
from support.loopback import local_server
from wxbot_framework.integrations.llm import LLMClient, LLMError


class ClosingHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.connection.shutdown(socket.SHUT_RDWR)


class ChatFailureProperties(unittest.TestCase):
    def test_disconnected_model_request_and_expired_model_request_are_distinct(self):
        self.enterContext(patch("urllib.request.proxy_bypass", return_value=True))
        for timeout in (False, True):
            with self.subTest(timeout=timeout):
                if timeout:
                    server = http_fixtures.ModelDeliveryProperties.server(self, interval=0.045)
                else:
                    server = self.enterContext(local_server(ClosingHandler))
                client = LLMClient({"api_key": "offline-test",
                                    "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                                    "chat_timeout_seconds": 1})
                with self.assertRaises(LLMError) as caught:
                    client.complete_text("系统", "原问题")
                expected_type = "LLMTimeoutError" if timeout else "LLMConnectionError"
                self.assertEqual(type(caught.exception).__name__, expected_type)
                expected_reason = "超时" if timeout else "连接失败"
                self.assertIn(expected_reason, str(caught.exception))
