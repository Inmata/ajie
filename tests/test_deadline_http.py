"""硬截止的 HTTP opener：服务端慢速小口发送响应头时，Jev 与 Magpie 请求也在时限内结束、释放锁。"""
from http.server import BaseHTTPRequestHandler
import json
import time
import unittest
from unittest.mock import patch
from urllib.request import Request

from support.loopback import local_server
from wxbot_framework.integrations.deadline_http import build_deadline_opener
from wxbot_framework.integrations.jev import JevClient, JevError
from wxbot_framework.integrations.magpie_tools import MagpieToolsUnavailableError, _McpEndpoint


class TricklingHandler(BaseHTTPRequestHandler):
    """本机替身：读到请求后每 30ms 发一行响应头，持续数秒，永不结束响应头。"""

    def log_message(self, *args):
        pass

    def trickle(self):
        try:
            self.wfile.write(b"HTTP/1.1 200 OK\r\n")
            for index in range(150):
                self.wfile.write(f"X-Slow-{index}: 1\r\n".encode())
                time.sleep(0.03)
            self.server.completed.append(self.command)
        except OSError:
            return

    def do_CONNECT(self):
        self.server.requests.append(self.path)
        self.trickle()

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        slow = payload.get("state", {}).get("slow", True)
        self.server.requests.append(slow)
        if slow:
            self.trickle()
            return
        body = b'{"answers":{"q0":{"noul":0.8}}}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class DeadlineOpenerTests(unittest.TestCase):
    def setUp(self):
        self.server = self.enterContext(local_server(TricklingHandler))
        self.server.requests, self.server.completed = [], []
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def test_jev_slow_headers_end_at_the_deadline(self):
        client = JevClient({"base_url": self.base + "/v1", "api_key": "k", "timeout_seconds": 1})
        questions = [{"instructions": "问", "true": "是", "false": "否"}]
        self.assertEqual(client.noul({"slow": False}, questions), [0.8])
        for options, upper in (({}, 1.7), ({"timeout": 0.3}, 1.5)):
            with self.subTest(options=options):
                started = time.monotonic()
                with self.assertRaises(JevError):
                    client.noul({"slow": True}, questions, **options)
                self.assertLess(time.monotonic() - started, upper)
        self.assertEqual(client.noul({"slow": False}, questions), [0.8])
        self.assertEqual(self.server.requests, [False, True, True, False])
        self.assertEqual(self.server.completed, [])

    def test_slow_proxy_connect_response_ends_at_the_deadline(self):
        # HTTPS 走代理时，CONNECT 的响应头在 connect() 里读；替身代理同样小口慢发。
        opener = build_deadline_opener({"https": self.base})
        started = time.monotonic()
        with patch("urllib.request.proxy_bypass", return_value=False), self.assertRaises(OSError):
            opener.open(Request("https://jev.example.invalid/v1/systemone", data=b"{}", method="POST"),
                        timeout=0.3)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(self.server.requests, ["jev.example.invalid:443"])
        self.assertEqual(self.server.completed, [])

    def test_magpie_slow_initialize_releases_the_endpoint_lock(self):
        endpoint = _McpEndpoint(self.base + "/vision/mcp", timeout=0.3)
        started = time.monotonic()
        with self.assertRaises(MagpieToolsUnavailableError):
            endpoint.call("analyze_image", {"image": "x"})
        self.assertLess(time.monotonic() - started, 1.5)
        # 卡住的初始化已经结束，下一轮不会被旧调用占着的锁拖住。
        self.assertTrue(endpoint._lock.acquire(blocking=False))
        endpoint._lock.release()


if __name__ == "__main__":
    unittest.main()
