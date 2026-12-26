"""仅处理用户确认信任的本机插件目录。旧代码移到隐藏目录，数据独立保留。"""
from __future__ import annotations

import shutil
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

from ..config import validate_name
from .manifest import read_manifest, spec_for


def checked_path(path):
    path = Path(path)
    if ".." in path.parts or path.drive.startswith("\\\\"):
        raise ValueError("插件仅支持本机目录，不允许上级目录或网络路径")
    path = path.absolute()
    # Windows 会把合法的 8.3 短路径展开成长名。只拒绝实际经过的链接。
    if any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)):
        raise ValueError("插件路径不允许链接或目录联接")
    return path.resolve()


def _check_tree(directory):
    for entry in directory.iterdir():
        if entry.is_symlink() or entry.is_junction():
            raise ValueError(f"插件包不允许链接或目录联接：{entry.name}")
        if entry.is_dir():
            _check_tree(entry)
        elif not entry.is_file():
            raise ValueError(f"插件包只允许普通文件和目录：{entry.name}")


def local_spec(directory):
    directory = checked_path(directory)
    _check_tree(directory)
    return spec_for(directory, directory.parent, source="local")


def read_source(source, trusted):
    if trusted is not True:
        raise ValueError("请先确认信任这个本机插件包，插件将具有与宿主相同的权限")
    source = checked_path(source)
    if not source.is_dir() or not (source / "plugin.json").is_file():
        raise ValueError("请选择含 plugin.json 的本机插件目录")
    _check_tree(source)
    name = read_manifest(source)["name"] or validate_name(source.name)
    return name, source


def package_target(official, local, name, *, installing):
    validate_name(name)
    local = checked_path(local)
    if (official / name).exists() or local.is_relative_to(official) or official.is_relative_to(local):
        raise ValueError("官方插件目录受保护")
    target = checked_path(local / name)
    if installing:
        if target.exists():
            raise ValueError("本地已存在同名目录，请选择更新")
    else:
        if not target.is_dir():
            raise FileNotFoundError(f"未找到本地插件：{name}")
        local_spec(target)
    return target


def check_sources(directory):
    for path in directory.rglob("*.py"):
        compile(path.read_bytes(), str(path), "exec")


@contextmanager
def staged(target, source):
    """所有源码先在同一卷编译检查。此时原包仍可继续处理消息。"""
    root = target.parent
    if source.is_relative_to(root) or root.is_relative_to(source):
        raise ValueError("安装源必须与本地插件目录分开")
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix=".stage-") as temporary:
        candidate = Path(temporary) / target.name
        shutil.copytree(source, candidate, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        local_spec(candidate)
        check_sources(candidate)
        yield candidate


@contextmanager
def mounted(target, candidate):
    """按目录替换，失败时还原原包。插件始终从最终路径加载。"""
    archived = None
    if target.exists():
        archived = target.rename(target.with_name(f".previous-{target.name}-{uuid.uuid4().hex}"))
    placed = False
    try:
        if candidate:
            candidate.rename(target)
            placed = True
        yield
    except BaseException:
        if placed:
            target.rename(target.with_name(f".failed-{target.name}-{uuid.uuid4().hex}"))
        if archived:
            archived.rename(target)
        raise
