"""本机媒体目录、资源索引与可用性检查。无需连接微信或加载模型。"""
import json
from importlib.util import find_spec
from pathlib import Path

_DEFAULTS = {"songs": "songs", "images": "images", "voice": "voice", "asr": "voice-asr"}
PHOTO_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


def media_paths(config, directory):
    root = Path(directory) / "media"
    media = config.get("media", {})
    return {key: Path(media.get(key) or root / folder) for key, folder in _DEFAULTS.items()}


def _track(root, value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("曲库缺少音频相对路径")
    relative = Path(value)
    if relative.anchor or ".." in relative.parts:
        raise ValueError("音频路径必须在曲库目录内")
    path = root / relative
    if not path.resolve().is_relative_to(root):
        raise ValueError("音频链接超出曲库目录")
    return path


def song_entries(directory):
    root = Path(directory).resolve()
    catalog = json.loads(_track(root, "曲库.json").read_text("utf-8-sig"))
    if not isinstance(catalog, dict) or not isinstance(catalog.get("songs"), list):
        raise ValueError("曲库缺少歌曲列表")
    rows = catalog["songs"]
    for row in rows:
        if (not isinstance(row, dict)
                or not all(isinstance(row.get(k), str) and row[k].strip() for k in ("title", "artist"))
                or not isinstance(row.get("version", ""), str)
                or not isinstance(row.get("aliases", []), list)
                or not all(isinstance(s, str) for s in row.get("aliases", []))):
            raise ValueError("曲库条目不完整")
        row["audio"] = _track(root, row.get("audio"))
        if row.get("vocalAudio"):
            row["vocalAudio"] = _track(root, row["vocalAudio"])
    return rows


def portraits(root, room, max_bytes, candidates=None):
    """只选当前群目录内的照片，每个档案优先使用“默认”图片。"""
    if not room.endswith("@chatroom") or Path(room).name != room:
        return
    directory = Path(root).resolve() / room
    if not directory.is_dir() or directory.resolve() != directory:
        return
    selected = set()
    for folder in sorted(directory.iterdir()):
        number = folder.name.partition("-")[0]
        if not number.isascii() or not number.isdecimal() or not folder.is_dir() or folder.resolve() != folder:
            continue
        person = int(number)
        if person in selected or (candidates is not None and person not in candidates):
            continue
        photo = min((f for f in folder.iterdir() if f.suffix.lower() in PHOTO_SUFFIXES and f.is_file()
                     and f.resolve() == f and 0 < f.stat().st_size <= max_bytes),
                    key=lambda f: (f.stem != "默认", f.name.casefold()), default=None)
        if photo:
            selected.add(person)
            yield person, photo


def _inspect(kind, path, config):
    from .voice_local import LocalVoice, missing_voice_files

    missing = []
    if kind == "images":
        from .magpie_tools import DEFAULT_MAX_IMAGE_BYTES
        limit = config.get("llm", {}).get("magpie_tools", {}).get("max_image_bytes", DEFAULT_MAX_IMAGE_BYTES)
        count = (sum(1 for room in path.iterdir() for _ in portraits(path, room.name, limit))
                 if path.is_dir() else 0)
        return count, f"可供匹配的人物档案照 {count} 份", [] if count else ["群目录下的档案照"]
    if find_spec("pysilk") is None:
        missing.append("silk-python")
    if kind == "asr":
        if find_spec("sherpa_onnx") is None:
            missing.append("sherpa-onnx")
        missing.extend(name for name in ("model.int8.onnx", "tokens.txt")
                       if not (path / name).is_file() or not (path / name).stat().st_size)
        return int(not missing), "本地语音转写", missing
    if kind == "voice":
        missing.extend(missing_voice_files(path))
        voices = LocalVoice.available_voices(path)
        if not voices:
            missing.append("完整的角色音色")
        detail = f"角色音色 {len(voices)} 个" if voices else "可尝试使用已安装的 Windows 中文音色"
        return len(voices), detail, missing
    if find_spec("miniaudio") is None:
        missing.append("miniaudio")
    if not (path / "曲库.json").is_file():
        return 0, "请放入曲库索引和音频片段", [*missing, "曲库.json"]
    rows = song_entries(path)
    mixed = solo = available = 0
    for row in rows:
        audio, vocal = row["audio"], row.get("vocalAudio")
        has_audio = audio.is_file() and audio.stat().st_size > 0
        has_vocal = bool(vocal and vocal.is_file() and vocal.stat().st_size)
        mixed += has_audio
        solo += has_vocal
        available += has_audio or has_vocal
    if not available:
        missing.append("可用音频片段")
    return available, f"曲库 {len(rows)} 项，带伴奏 {mixed} 项，清唱 {solo} 项", missing


def media_status(config, directory):
    result = {}
    for kind, path in media_paths(config, directory).items():
        try:
            count, detail, missing = _inspect(kind, path, config)
        except (OSError, ValueError):
            count, detail, missing = 0, "请检查目录权限、索引格式和文件路径", ["可读取的资源"]
        result[kind] = {"path": str(path), "available": not missing, "detail": detail,
                        "count": count, "missing": missing}
    return result
