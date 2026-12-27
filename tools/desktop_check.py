"""在 tools.isolated_desktop 创建的测试桌面上运行实际 Windows 窗口。"""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import tempfile
import threading
import time
import traceback

import win32api
import win32con
import win32gui
import win32service

from ajie.desktop import Desktop
from ajie.management import Management
from ajie.server import serve
from tests.test_ajie_management import Receiver, BOT, OWNER, GROUPS


def check():
    current = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
    if not win32service.GetUserObjectInformation(current, 2).startswith("AjieTest-"):
        raise RuntimeError("只能在独立测试桌面运行")
    with tempfile.TemporaryDirectory() as scratch:
        receiver = Receiver()
        with closing(Management(Path(scratch), backend_factory=lambda: receiver)) as manager, serve(manager) as service:
            desktop = Desktop(manager, service.url)
            result = []
            window = desktop.window

            def verify():
                try:
                    if not window.events.loaded.wait(25):
                        raise TimeoutError("等待管理台超时")
                    if desktop.unsupported:
                        raise RuntimeError("缺少 Edge WebView2")
                    for _ in range(50):
                        if "初次设置" in (window.evaluate_js("document.body.innerText") or ""):
                            break
                        time.sleep(0.1)
                    else:
                        raise RuntimeError("管理台未能加载设置页")
                    assert not window.evaluate_js("location.hash")
                    assert desktop.tray.visible
                    assert not manager.runtime.running
                    manager.action({"action": "save", "revision": manager.store.load()["revision"],
                                    "groups": GROUPS, "changes": {"wechat.account": BOT, "wechat.owner": OWNER,
                                    "llm.base_url": "http://127.0.0.1:1/v1", "llm.api_key": "test-only", "llm.model": "offline-demo"}})
                    manager.action({"action": "start"})
                    assert receiver.connected.wait(5)
                    handle = window.native.Handle.ToInt64()
                    win32gui.PostMessage(handle, win32con.WM_CLOSE, 0, 0)
                    for _ in range(60):
                        if not win32gui.IsWindowVisible(handle):
                            break
                        time.sleep(0.05)
                    assert not win32gui.IsWindowVisible(handle)
                    assert manager.runtime.running and receiver.connected.is_set()
                    desktop.show()
                    assert win32gui.IsWindowVisible(handle)
                    assert receiver.starts == 1
                    result.append("通过 WebView2、设置页、凭据隐藏、运行中关闭到托盘、恢复和退出")
                except BaseException:
                    result.append(traceback.format_exc())
                finally:
                    desktop.quit()

            thread = threading.Thread(target=verify, daemon=True)
            thread.start()
            desktop.run()
            thread.join(5)
            if not result or not result[0].startswith("通过"):
                raise RuntimeError(str(result))
            print(result[0])
        assert not receiver.connected.is_set()
