"""用户主动检测时读取本机登录账号，不启动收发服务或保存选择。"""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import sys


def inspect_accounts() -> dict:
    native = Path(__file__).resolve().parents[1] / "native"
    if str(native) not in sys.path:
        sys.path.insert(0, str(native))
    try:
        from text_service import inspect_account, wechat_candidates
    except (ImportError, OSError):
        return dict(accounts=[], message="微信检测组件无法加载，请修复安装后重试。")

    try:
        candidates = wechat_candidates()
    except OSError:
        return dict(accounts=[], message="无法检测电脑微信，请确认微信和管理台由同一 Windows 用户运行后重试。")
    if not candidates:
        return dict(accounts=[], message="未检测到电脑微信。请打开微信，登录要接入的账号后重新检测。")

    counts = Counter()
    failed = False
    unidentified = False
    for pid in candidates:
        try:
            account = inspect_account(pid)
        except OSError:
            failed = True
            continue
        if account:
            counts[account] += 1
        else:
            unidentified = True

    # 启动时无法区分同一账号的多个登录会话。
    accounts = [account for account, count in counts.items() if count == 1]
    if len(accounts) == 1:
        message = "检测到一个已登录账号，请确认这是要接入的微信账号。"
    elif accounts:
        message = "检测到多个已登录账号，请点选要接入的微信账号。"
    else:
        message = ""
    if len(counts) > len(accounts):
        message += "同一账号在多个微信窗口登录，请只保留一个登录会话后重新检测。"
    if not counts and unidentified:
        profiles = json.loads((native / "compatibility.json").read_text(encoding="utf-8"))["profiles"]
        versions = "、".join(item["wechat_version"] for item in profiles)
        message = f"未检测到可用账号。请先在电脑微信完成登录后重新检测。若已登录，请检查微信版本，兼容清单列有 {versions}。"
    elif failed:
        message += "有微信账号未能读取，请确认微信正常运行且登录完成后重新检测。"
    return dict(accounts=accounts, message=message)
