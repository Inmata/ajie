"""关闭管理台后清理指定 A 姐实例的桥接残留。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ajie.settings import CONFIG, Settings
from wxbot_framework.account import validate_account
from wxbot_framework.locking import InstanceLock


@contextmanager
def stopped_profile(directory):
    directory = Path(directory).resolve()
    if not (directory / CONFIG).is_file():
        raise ValueError("请选择已有的 A 姐数据目录")
    with InstanceLock(directory / ".runtime" / "console.lock", "请先退出这个实例的管理台"):
        store = Settings(directory)
        config = store.load()
        account = config.get("wechat_account")
        if not account or account == "wxid_example_robot":
            raise ValueError("这个实例尚未配置实际机器人账号")
        validate_account(account)
        locks = Path(os.environ["LOCALAPPDATA"]) / "Ajie" / "locks"
        with InstanceLock(locks / ("user-" + account + ".lock"), "请先停止使用该微信账号的 A 姐实例"):
            yield store, config


def cleanup_loaded(pid, expected_dlls, list_modules, remove):
    loaded = list_modules(pid)
    selected = []
    # 先核对全部路径，不能卸载其他目录或其他实例使用的同名模块。
    for dll in expected_dlls:
        module = loaded.get(dll.name.lower())
        if module:
            if Path(module[1]).resolve() != dll.resolve():
                raise RuntimeError("发现其他目录的同名桥接，请先退出对应的旧机器人")
            selected.append(dll)
    removed = []
    for dll in selected:
        result = remove("--remove", pid=pid, bridge_path=dll, preserve_report=False)
        if result["code"] or not result.get("dll_unloaded"):
            raise RuntimeError(f"桥接尚忙或未完成卸载（返回码 {result['code']}），保留模块，请稍后重试")
        removed.append(dll.name)
    return {"pid": pid, "removed": removed, "clean": not any(
        dll.name.lower() in list_modules(pid) for dll in expected_dlls)}


def recover(directory, install_directory=None):
    with stopped_profile(directory) as (_, config):
        native = ROOT / "native"
        if install_directory is not None:
            installation = Path(install_directory).resolve()
            native = installation / "_internal/native"
            if not (installation / "Ajie.exe").is_file():
                raise ValueError("请选择包含 Ajie.exe 的安装目录")
        if not all((native / name).is_file() for name in (
            "run_selftest.py", "text_service.py", "filehelper_service.py", "build_text/text_bridge.dll",
        )):
            raise ValueError("所选程序目录的微信桥接组件不完整")
        sys.path.insert(0, str(native))
        try:
            import run_selftest
            import text_service

            if Path(run_selftest.TEXT_DLL).resolve() != (native / "build_text/text_bridge.dll").resolve():
                raise ValueError("桥接工具与所选程序目录不一致")
            account = config["wechat_account"]
            pid = config.get("wechat_pid") or text_service.find_account_process(account)
            if text_service.inspect_account(pid) != account:
                raise RuntimeError("目标进程登录的账号与指定实例不同")
            result = cleanup_loaded(pid, (run_selftest.TEXT_DLL,), run_selftest.modules, run_selftest.run)
            if not result["clean"]:
                raise RuntimeError("桥接仍在加载，请检查是否有其他机器人启动")
            return result
        finally:
            sys.path.pop(0)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True, help="要恢复的 A 姐实例数据目录")
    parser.add_argument("--install-dir", type=Path, help="恢复安装版时填写包含 Ajie.exe 的目录")
    args = parser.parse_args()
    try:
        result = recover(args.data_dir, args.install_dir)
        print("桥接残留清理完成；微信保持运行，可重新启动机器人。")
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as error:
        print(f"清理未完成：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
