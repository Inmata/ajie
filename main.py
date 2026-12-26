"""微信机器人框架的统一入口：python main.py。"""
from __future__ import annotations

import argparse
import logging
import math
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys

from wxbot_framework import diagnostics as diag
from wxbot_framework.app import checks
from wxbot_framework.config import ConfigStore
from wxbot_framework.locking import InstanceLock
from wxbot_framework.app.runtime import BotApplication

ROOT = Path(__file__).resolve().parent


def configure_logging(config):
    directory = ROOT / "logs"
    directory.mkdir(exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    file = RotatingFileHandler(directory / "bot.log", maxBytes=2 * 1024 * 1024,
                               backupCount=3, encoding="utf-8")
    file.setFormatter(formatter)
    logging.basicConfig(level=config.get("log_level", "INFO").upper(), handlers=[console, file], force=True)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "bot_config.json")
    parser.add_argument("--check", action="store_true", help="检查配置、清单及启用插件语法，不注入微信")
    parser.add_argument("--list-plugins", action="store_true", help="列出可用插件，不注入微信")
    parser.add_argument("--run-seconds", type=float, default=0, help="有限时长检查；默认 0 持续运行")
    parser.add_argument("--local-trace", action="store_true", help="启用本机只读排障对应的短期证据记录")
    parser.add_argument("--trace-build", metavar="COMMIT", default="unknown", help="本次构建的完整提交编号")
    args = parser.parse_args()
    if args.trace_build != "unknown" and not re.fullmatch(r"[0-9a-f]{40}", args.trace_build):
        parser.error("构建编号必须是完整 Git SHA")
    if not math.isfinite(args.run_seconds) or args.run_seconds < 0:
        parser.error("运行时长必须是非负有限数值")
    try:
        store = ConfigStore(args.config)
        config = store.load()
        if not (args.check or args.list_plugins) and config.get("wechat_account") == "wxid_example_robot":
            parser.error("请先在本地 bot_config.json 中将 wechat_account 占位符改为自己的机器人账号 ID")
        app = BotApplication(ROOT, store)
        if args.check or args.list_plugins:
            return checks.run(app, store, config, check=args.check)
        configure_logging(config)
        with InstanceLock(ROOT / ".runtime/bot.lock"):
            if args.local_trace:
                try:
                    diag.install(args.config.resolve().parent / ".runtime" / "local-trace",
                                 build=args.trace_build, policy_file=args.config)
                except Exception:
                    logging.getLogger("Main").warning("本机诊断启动失败；业务继续")
            try:
                app.run(seconds=args.run_seconds)
            finally:
                if args.local_trace:
                    try:
                        diag.uninstall()
                    except Exception:
                        logging.getLogger("Main").warning("本机诊断收尾失败")
        return 0
    except Exception:
        logging.getLogger("Main").exception("启动或运行失败")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
