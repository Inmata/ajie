"""仅绑定本机回环，管理请求须携带每次启动重新生成的会话凭据。"""
from __future__ import annotations

from contextlib import contextmanager
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import secrets
import threading
from urllib.parse import parse_qs, urlsplit, unquote

from .runtime import ROOT
from .settings import Conflict

MAX_BODY = 6 * 1024 * 1024


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def output(self, status, content, mime="application/json; charset=utf-8"):
        if isinstance(content, dict):
            content = json.dumps(content, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; connect-src 'self'; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                         "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def route(self, method):
        server = self.server
        if self.headers.get("Host") != server.address or self.headers.get("Origin", server.origin) != server.origin:
            return self.output(403, {"error": "仅接受本机管理台请求"})
        url = urlsplit(self.path)
        path = url.path
        if path.startswith("/api/"):
            token = self.headers.get("X-Ajie-Token", "")
            if not hmac.compare_digest(token.encode(), server.token.encode()):
                return self.output(401, {"error": "请从桌面端重新打开管理台"})
            try:
                if method == "GET" and path == "/api/state":
                    response = server.management.state()
                elif method == "GET" and path == "/api/live":
                    view = parse_qs(url.query).get("view", ["status"])[0]
                    response = server.management.state(view, profile=self.headers.get("X-Ajie-Profile", ""),
                                                       plugin_version=self.headers.get("X-Ajie-Plugins", ""),
                                                       log_version=self.headers.get("X-Ajie-Logs", ""))
                elif method == "POST" and path == "/api/action":
                    if self.headers.get_content_type() != "application/json":
                        return self.output(415, {"error": "需要 JSON 请求"})
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_BODY:
                        return self.output(413, {"error": "请求为空或超过 6 MiB"})
                    self.connection.settimeout(15)
                    response = server.management.action(json.loads(self.rfile.read(length)))
                else:
                    return self.output(404, {"error": "没有该管理接口"})
            except Conflict as problem:
                return self.output(409, {"error": str(problem)})
            except (ValueError, FileNotFoundError, PermissionError, RuntimeError) as problem:
                message = str(problem) if not isinstance(problem, OSError) else "无法读取本机文件，请检查目录与权限"
                return self.output(400, {"error": message[:480]})
            except Exception as problem:
                server.management.log.write(f"管理请求失败（{type(problem).__name__}）", "ERROR")
                return self.output(500, {"error": f"操作失败（{type(problem).__name__}），请查看本机日志"})
            return self.output(200, response)
        if method != "GET":
            return self.output(405, {"error": "不支持此请求方式"})
        relative = unquote(path[1:]) or "index.html"
        if relative not in {"index.html", "ajie.svg"} and not relative.startswith("assets/"):
            return self.output(404, {"error": "文件不存在"})
        file = (server.assets / relative).resolve()
        if not file.is_relative_to(server.assets) or not file.is_file():
            return self.output(404, {"error": "文件不存在"})
        mime = {".js": "text/javascript", ".css": "text/css", ".html": "text/html; charset=utf-8"}.get(
            file.suffix) or mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        return self.output(200, file.read_bytes(), mime)


@contextmanager
def serve(management, *, assets=None, port=0):
    dist = (Path(assets) if assets else ROOT / "gui" / "dist").resolve()
    if not (dist / "index.html").is_file():
        raise ValueError("找不到管理台资源。源码环境请先在 gui 目录构建前端。")
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        server.address = f"127.0.0.1:{server.server_port}"
        server.origin = "http://" + server.address
        server.token = secrets.token_urlsafe(32)
        server.url = server.origin + "/#token=" + server.token
        server.assets = dist
        server.management = management
        thread = threading.Thread(target=server.serve_forever, args=(0.1,), name="AjieConsole", daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()
