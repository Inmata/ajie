"""为每个场景提供独立的回环 HTTP 服务器。"""
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from threading import Thread


@contextmanager
def local_server(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        # 缩短停机检测周期，保留客户端和处理线程的真实用时及超时。
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()
