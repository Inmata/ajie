"""A 姐管理台。启动管理台不会主动连接微信。"""
from __future__ import annotations

import argparse
from contextlib import closing
import multiprocessing
import os
from pathlib import Path
import sys
import tempfile
import threading

from . import VERSION


def profile_directory():
    name = "default" if getattr(sys, "frozen", False) else "sandbox"
    return Path(os.environ["LOCALAPPDATA"]) / "Ajie" / "profiles" / name


def check_installation():
    """在临时目录验证安装必需的资源、凭据存储和独立加载的官方插件。"""
    from .management import Management
    from .server import serve
    from .runtime import ROOT
    from wxbot_framework.integrations.wechat import TEXT_CAPABILITIES, TEXT_DLL
    from wxbot_framework.settings_file import protect, reveal
    from wxbot_framework.plugin_engine import packages
    from wxbot_framework.plugin_engine.source import create_module, release_module

    with tempfile.TemporaryDirectory(prefix="Ajie-") as directory, closing(Management(directory)) as manager:
        with serve(manager):
            snapshot = manager.state()
            if snapshot["running"] or not (ROOT / "gui/dist/ajie.ico").is_file():
                raise RuntimeError("管理台资源不完整")
            if not TEXT_DLL.is_file() or "group.text.send" not in TEXT_CAPABILITIES:
                raise RuntimeError("缺少微信收发组件")
            if reveal(protect("test")) != "test":
                raise RuntimeError("本机凭据存储自检失败")
            plugins = manager.runtime.plugins.discover()
            if "mention_chat" not in plugins or len(plugins) != 17 or len(plugins) != len(snapshot["plugins"]):
                raise RuntimeError("官方插件目录不完整")
            for spec in plugins.values():
                packages.check_sources(spec.path.parent)
                module = create_module(spec, ROOT / "plugins")
                try:
                    module.__loader__.exec_module(module)
                    module.Plugin()
                finally:
                    release_module(module.__name__)
            if getattr(sys, "frozen", False):
                check_audio(directory)
            return len(plugins)


def check_audio(directory):
    import wave
    from wxbot_framework.integrations.voice_encode import prepare_voice, song_voice_clip
    sample = Path(directory) / "静音自检.wav"
    with wave.open(str(sample), "wb") as out:
        out.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        out.writeframes(bytes(24000))
    _, duration = prepare_voice(song_voice_clip(sample))
    if not 480 <= duration <= 540:
        raise RuntimeError("本机音频编码时长异常")


def manage(directory, command, room):
    from .settings import Settings, require_account
    from wxbot_framework.app.bootstrap import open_knowledge
    from wxbot_framework.app.maintenance import MaintenanceService
    from wxbot_framework.authorization import LOCAL_EDITOR
    from wxbot_framework.feature_config import maintenance_options

    data = Settings(directory).load()
    require_account(data)
    members, knowledge = open_knowledge(data, directory, seed=False, rollover=False)
    with closing(members):
        service = MaintenanceService(knowledge, options=maintenance_options(data))
        return service.execute(command, LOCAL_EDITOR, explicit_room=room)


def main(argv=None):
    multiprocessing.freeze_support()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--data-dir", type=Path, help="本机独立数据目录")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--serve", action="store_true", help="只启动本机网页管理台，适用于命令行")
    mode.add_argument("--check", action="store_true", help="离线自检，不连接微信")
    mode.add_argument("--manage", metavar="命令", help='离线维护已有实例，例如 --manage "人物 查看 示例人物"')
    parser.add_argument("--room", metavar="群ID", help="为 --manage 指定目标群")
    args = parser.parse_args(argv)
    if args.room is not None and args.manage is None:
        parser.error("--room 需要与 --manage 一起使用")
    try:
        if args.check:
            count = check_installation()
            if sys.stdout:
                print(f"A 姐 {VERSION} · 管理台、本机凭据和 {count} 个插件自检通过")
            return 0
        from wxbot_framework.locking import InstanceLock
        directory = (args.data_dir or profile_directory()).resolve()
        if args.manage is not None:
            from .settings import CONFIG
            if not sys.stdout:
                raise ValueError("离线维护需要在终端运行 python -m ajie")
            for stream in (sys.stdout, sys.stderr):
                if hasattr(stream, "reconfigure"):
                    stream.reconfigure(encoding="utf-8")
            if not (directory / CONFIG).is_file():
                raise ValueError("请用 --data-dir 指定已有实例的数据目录")
        with InstanceLock(directory / ".runtime" / "console.lock"):
            if args.manage is not None:
                print(manage(directory, args.manage, args.room))
                return 0
            from .management import Management
            from .server import serve
            with closing(Management(directory)) as manager, serve(manager) as service:
                if args.serve:
                    if not sys.stdout:
                        raise ValueError("网页模式需要控制台。请直接打开桌面管理台。")
                    print("本次本机管理地址，请勿转发\n" + service.url, flush=True)
                    try:
                        threading.Event().wait()
                    except KeyboardInterrupt:
                        pass
                else:
                    from .desktop import Desktop
                    Desktop(manager, service.url).run()
    except Exception as problem:
        detail = str(problem) if isinstance(problem, (ValueError, RuntimeError)) else type(problem).__name__
        if sys.stderr:
            title = "维护失败" if args.manage is not None else "A 姐无法启动"
            print(f"{title}，{detail}", file=sys.stderr)
        elif args.check and args.data_dir:
            args.data_dir.mkdir(parents=True, exist_ok=True)
            (args.data_dir / "installation-check.log").write_text(f"{type(problem).__name__} {problem}", encoding="utf8")
        elif not args.check and args.manage is None:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, detail, "A 姐 · 启动失败", 0x10)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
