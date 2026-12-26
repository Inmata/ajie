"""从模板创建插件，检查源码，或在一次性实例中用合成群消息调试热更新。"""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from wxbot_framework.config import ConfigStore, validate_name
from wxbot_framework.integrations.wechat import TEXT_CAPABILITIES_BASE
from wxbot_framework.messaging.text import TextRouter, validate_target
from wxbot_framework.plugin_engine import packages
from wxbot_framework.plugin_engine.manager import PluginManager
from wxbot_framework.sdk import Message, ServiceFacade, validate_options


OFFICIAL = Path(__file__).resolve().parents[1] / "plugins"


def create(destination):
    destination = packages.checked_path(destination)
    name = validate_name(destination.name)
    if destination.is_relative_to(OFFICIAL) or (OFFICIAL / name).exists():
        raise ValueError("请在官方 plugins 目录外创建本地插件，名称不能与官方插件相同")
    shutil.copytree(OFFICIAL / "_template", destination, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    path = destination / "plugin.json"
    manifest = json.loads(path.read_text("utf-8"))
    path.write_text(json.dumps({**manifest, "name": name}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"name": name, "directory": str(destination)}


def check(directory, options):
    spec = packages.local_spec(directory)
    packages.check_sources(spec.path.parent)
    validate_options(spec, options)
    return {"name": spec.name, "api": spec.api, "version": spec.version, "requires": sorted(spec.requires),
            "dependencies": sorted(spec.dependencies), "provides": sorted(spec.provides),
            "commands": spec.commands, "options": list(spec.options)}


class Receiver:
    session_id = "plugin-debug"

    def __init__(self):
        self.replies = []

    def send_text(self, room, text, mentions=()):
        self.replies.append({"room": room, "text": text, "mentions": list(mentions)})
        return True

    send_at_text = send_text

    def stop(self):
        self.replies.clear()


def require(result):
    if not result["ok"]:
        raise ValueError(result["error"])
    return result["name"]


def replay(manager, receiver, name, room, messages, sequence):
    router = TextRouter()
    before = {key: (row.handled, row.errors, row.dropped) for key, row in manager.records.items()}
    receiver.replies.clear()
    for index, text in enumerate(messages, sequence):
        data = router.convert(room, "wxid_sdk_bot", "wxid_sdk_user:\n" + text, sequence=index)
        manager.dispatch(Message.from_native(11046, data, receiver.session_id))
    deadline = monotonic() + 5
    while any(row.busy() for row in manager.records.values()):
        if monotonic() >= deadline:
            raise TimeoutError("调试等待超过五秒，仍有插件任务未结束")
        sleep(0.01)
    counts = {}
    for key, row in manager.records.items():
        handled, errors, dropped = before[key]
        counts[key] = {"handled": row.handled - handled, "errors": row.errors - errors,
                       "dropped": row.dropped - dropped}
        if row.errors > errors:
            counts[key]["error"] = row.last_error
    return {"version": manager.records[name].spec.version, "callbacks": counts, "replies": list(receiver.replies)}


def debug(args, options):
    if not args.trusted:
        raise ValueError("调试会在本机执行插件代码。确认信任插件和所有更新包后加 --trusted")
    if not validate_target(args.room).endswith("@chatroom") or args.room == "@chatroom":
        raise ValueError("--room 需要合成的群 ID，例如 123@chatroom")
    messages = args.message or ["/hello"]
    with TemporaryDirectory(prefix="ajie-plugin-") as directory:
        store = ConfigStore(Path(directory) / "settings.json")
        store.save({"ajie_version": 1, "plugins": {}})
        receiver = Receiver()
        service = ServiceFacade(text_delay={"enabled": False})
        service.bind(receiver)
        manager = PluginManager(OFFICIAL, store, service, TEXT_CAPABILITIES_BASE)
        try:
            for source in args.provider:
                dependency = require(manager.install(source, trusted=True))
                require(manager.enable(dependency))
            installed = manager.install(args.directory, trusted=True)
            name = require(installed)
            require(manager.configure(name, {**options, "enabled": True}))
            rounds = []
            for index, source in enumerate([None, *args.update]):
                result = manager.update(name, source, trusted=True) if source else None
                if result and not result["active"]:
                    require(result)
                turn = replay(manager, receiver, name, args.room, messages, index * len(messages) + 1)
                if result:
                    turn["update"] = result
                rounds.append(turn)
            for item in reversed(list(manager.records)):
                require(manager.uninstall(item))
            return {"name": name, "installed": installed["state"], "rounds": rounds,
                    "uninstalled": name not in manager.discover()}
        finally:
            manager.shutdown()
            service.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("new", help="从内置模板创建目录，不覆盖原文件")
    new.add_argument("directory", type=Path)
    static = commands.add_parser("check", help="不执行插件，检查清单、参数和 Python 语法")
    run = commands.add_parser("debug", help="在临时实例运行受信任的本机插件")
    for command in (static, run):
        command.add_argument("directory", type=Path)
        command.add_argument("--options", type=Path, help="只含本插件参数的 JSON 文件")
    run.add_argument("--trusted", action="store_true", help="确认信任本次所有插件，它们拥有当前进程权限")
    run.add_argument("--room", default="123@chatroom", help="合成群 ID")
    run.add_argument("--message", action="append", help="合成文字，可重复。默认发送 /hello")
    run.add_argument("--provider", type=Path, action="append", default=[], help="按顺序先启用的依赖包，可重复")
    run.add_argument("--update", type=Path, action="append", default=[], help="依次热更新，并用相同消息复测")
    args = parser.parse_args(argv)
    try:
        if args.command == "new":
            result = create(args.directory)
        else:
            options = json.loads(packages.checked_path(args.options).read_text("utf-8-sig")) if args.options else {}
            if not isinstance(options, dict):
                raise ValueError("插件参数文件必须是 JSON 对象")
            if args.command == "check":
                result = check(args.directory, options)
            else:
                # 插件里的 print 也应可见，同时让标准输出始终是可解析的调试结果。
                with redirect_stdout(sys.stderr):
                    result = debug(args, options)
    except (ValueError, OSError, SyntaxError, RuntimeError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    for row in result.get("rounds", []):
        if "update" in row and not row["update"]["ok"]:
            return 1
        if any(c["errors"] or c["dropped"] for c in row["callbacks"].values()):
            return 1
    return 0 if result.get("uninstalled", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
