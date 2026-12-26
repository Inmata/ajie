"""安装包和便携目录使用同一份离线校验。只在隔离桌面里执行。"""
from pathlib import Path
import subprocess
import tempfile
import time
import win32api
import win32con
import win32gui
import win32process
import win32service


def check(folder):
    desktop = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
    name = win32service.GetUserObjectInformation(desktop, 2)
    if not name.startswith("AjieTest-"):
        raise RuntimeError("需要独立测试桌面")
    exe = Path(folder).resolve() / "Ajie.exe"
    with tempfile.TemporaryDirectory() as profile:
        startup = subprocess.STARTUPINFO()
        startup.lpDesktop = name
        result = subprocess.run([str(exe), "--check", "--data-dir", profile], cwd=profile,
                                startupinfo=startup, creationflags=subprocess.CREATE_NO_WINDOW, timeout=90)
        if result.returncode:
            file = Path(profile) / "installation-check.log"
            raise RuntimeError(file.read_text("utf8") if file.exists() else f"自检失败，返回 {result.returncode}")
    print("安装目录自检通过，桌面管理台资源、17 个插件、凭据、原生组件、语音编码正常。")
    with tempfile.TemporaryDirectory() as scratch:
        profile = Path(scratch) / "桌面自检"
        process = subprocess.Popen([str(exe), "--data-dir", str(profile)], startupinfo=startup, cwd=scratch)
        windows = []

        def find_window(hwnd, _):
            if (win32process.GetWindowThreadProcessId(hwnd)[1] == process.pid
                    and win32gui.IsWindowVisible(hwnd)
                    and "A 姐 · 管理台 · 桌面自检" in win32gui.GetWindowText(hwnd)):
                windows.append(hwnd)

        try:
            end = time.monotonic() + 40
            while time.monotonic() < end and process.poll() is None:
                windows.clear()
                win32gui.EnumWindows(find_window, None)
                if windows:
                    classes = []
                    win32gui.EnumChildWindows(windows[0], lambda h, _: classes.append(win32gui.GetClassName(h)), None)
                    if any(c.startswith("Chrome_WidgetWin") for c in classes):
                        break
                time.sleep(0.1)
            else:
                raise RuntimeError(f"安装目录未显示 WebView2 管理台，返回 {process.poll()}")
            win32gui.PostMessage(windows[0], win32con.WM_CLOSE, 0, 0)
            if process.wait(timeout=20):
                raise RuntimeError("打包管理台退出失败")
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
    print("可执行文件独立启动、中文目录、WebView2 窗口和正常退出通过。")
