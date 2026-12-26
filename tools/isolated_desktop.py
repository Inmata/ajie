"""只在独立 Windows 桌面内启动界面验收，无法建立隔离时直接失败。"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import traceback
import uuid

import win32api
import win32con
import win32event
import win32process
import win32service


def verify(name):
    desktop = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
    if not name.startswith("AjieTest-") or win32service.GetUserObjectInformation(desktop, 2) != name:
        raise RuntimeError("未进入单独创建的测试桌面，取消界面测试")


def launch(module, *args):
    name = "AjieTest-" + uuid.uuid4().hex
    desktop = win32service.CreateDesktop(name, 0, win32con.MAXIMUM_ALLOWED, None)
    try:
        info = win32process.STARTUPINFO()
        info.lpDesktop = name
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "check.log"
            argv = [sys.executable, "-B", "-X", "utf8", "-m", "tools.isolated_desktop",
                    "--child", name, str(log), module, *args]
            process, thread, _, _ = win32process.CreateProcess(
                sys.executable, subprocess.list2cmdline(argv), None, None, False, win32con.CREATE_NO_WINDOW,
                None, str(Path(__file__).resolve().parents[1]), info)
            thread.Close()
            try:
                win32event.WaitForSingleObject(process, win32event.INFINITE)
                result = win32process.GetExitCodeProcess(process)
            finally:
                process.Close()
            if log.exists():
                print(log.read_text(encoding="utf8"))
            return result
    finally:
        desktop.CloseDesktop()


if __name__ == "__main__":
    if sys.argv[1] == "--child":
        verify(sys.argv[2])
        import importlib
        with open(sys.argv[3], "w", encoding="utf8") as output:
            sys.stdout = sys.stderr = output
            try:
                importlib.import_module(sys.argv[4]).check(*sys.argv[5:])
            except Exception:
                traceback.print_exc()
                raise SystemExit(1)
    else:
        raise SystemExit(launch(*sys.argv[1:]))
