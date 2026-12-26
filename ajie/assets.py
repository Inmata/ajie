"""本机头像、媒体目录与人格包。"""
from __future__ import annotations

import base64
import io
from functools import lru_cache
from pathlib import Path
import tempfile

from PIL import Image, ImageOps, UnidentifiedImageError
from wxbot_framework.integrations.media_resources import media_status

MEDIA = {"songs": "曲库", "images": "图片", "voice": "音色", "asr": "语音识别"}
MIMES = {"data:image/png;base64": "PNG", "data:image/jpeg;base64": "JPEG", "data:image/webp;base64": "WEBP"}


def set_avatar(directory, encoded):
    target = directory / "avatar.png"
    if encoded == "":
        target.unlink(missing_ok=True)
        return
    if not isinstance(encoded, str):
        raise ValueError("请提供头像图片")
    mime, _, content = encoded.partition(",")
    if mime not in MIMES:
        raise ValueError("头像支持 PNG、JPEG 和 WebP")
    raw = base64.b64decode(content, validate=True)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("头像请控制在 4 MiB 以内")
    try:
        with Image.open(io.BytesIO(raw), formats=[MIMES[mime]]) as src:
            if max(src.size) > 4096:
                raise ValueError("头像长宽各不能超过 4096 像素")
            normalized = ImageOps.exif_transpose(src).convert("RGBA")
            normalized.thumbnail((512, 512), Image.Resampling.LANCZOS)
            normalized.info.clear()
            with tempfile.TemporaryDirectory(dir=directory) as temp:
                output = Path(temp) / "avatar.png"
                normalized.save(output)
                output.replace(target)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError):
        raise ValueError("无法读取这张图片，请换一张头像") from None


@lru_cache(maxsize=2)
def _encoded(path, stamp):
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def avatar(directory):
    path = directory / "avatar.png"
    return _encoded(path, path.stat().st_mtime_ns) if path.is_file() else ""


def media(data, directory):
    items = []
    for key, info in media_status(data, directory).items():
        path = Path(info["path"])
        # 目录可能包含十几 GB 的模型和运行环境。状态查询只统计主要资源文件。
        size = 0
        if path.is_dir():
            for file in path.iterdir():
                if file.is_file() and file.suffix.lower() in {".wav", ".mp3", ".ogg", ".json", ".onnx", ".ckpt", ".pth"}:
                    size += file.stat().st_size
            if key == "voice" and (path / "speakers").exists():
                size += sum(x.stat().st_size for x in (path / "speakers").glob("*/*") if x.is_file())
            elif key == "images":
                size += sum(x.stat().st_size for x in path.glob("*/*/*") if x.is_file())
        name = info["detail"]
        if info["missing"]:
            name += " · 缺少" + "、".join(info["missing"])
        items.append(dict(kind=key, name=name, type=MEDIA[key], path=str(path), available=info["available"], size=size))
    return {"items": items}
