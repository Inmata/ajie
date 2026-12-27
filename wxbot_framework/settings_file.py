"""按需读取统一配置中的模型部分。其他组件不必拿到模型密钥。"""
from __future__ import annotations

import base64
import sys

from .config import read_config


def protect(value):
    if not value:
        return ""
    if sys.platform != "win32":
        raise ValueError("保存本机密钥需要 Windows 用户环境")
    import win32crypt
    data = win32crypt.CryptProtectData(value.encode("utf-8"), "Ajie", None, None, None, 1)
    return {"dpapi": base64.b64encode(data).decode("ascii")}


def reveal(value):
    if isinstance(value, str):
        return value
    if sys.platform != "win32":
        raise ValueError("请在原 Windows 账号恢复配置并重新填写密钥")
    import win32crypt
    try:
        data = base64.b64decode(value["dpapi"], validate=True)
        return win32crypt.CryptUnprotectData(data, None, None, None, 1)[1].decode("utf-8")
    except (ValueError, KeyError, TypeError, win32crypt.error):
        raise ValueError("无法用当前 Windows 账号解锁密钥，请重新填写") from None


def model_settings(path):
    return model_options(read_config(path))


def model_options(config):
    if not isinstance(config, dict) or "ajie_version" not in config:
        return config
    llm = config["llm"]
    for section in (llm, llm.get("jev", {})):
        if "api_key" in section:
            section["api_key"] = reveal(section["api_key"])
    return llm
