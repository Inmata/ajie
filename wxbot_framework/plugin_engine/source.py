"""每个加载实例独立命名。子模块与入口一样直接编译源码，绕开同秒同长度的旧缓存。"""
from __future__ import annotations

import sys
import types
import uuid
from importlib.machinery import PathFinder, SourceFileLoader
from importlib.util import module_from_spec, spec_from_file_location


class _Source(SourceFileLoader):
    def get_code(self, fullname):
        return self.source_to_code(self.get_data(self.path), self.path)


class _Imports:
    packages = set()

    @classmethod
    def find_spec(cls, fullname, path=None, target=None):
        if fullname.startswith("_wxbot_plugins.") and ".".join(fullname.split(".", 2)[:2]) in cls.packages:
            spec = PathFinder.find_spec(fullname, path, target)
            if spec and isinstance(spec.loader, SourceFileLoader):
                spec.loader = _Source(fullname, spec.origin)
            return spec


def create_module(spec, official):
    package = sys.modules.setdefault("_wxbot_plugins", types.ModuleType("_wxbot_plugins"))
    package.__path__ = [str(official)]
    name = f"_wxbot_plugins.{spec.name}_{uuid.uuid4().hex}"
    loader = _Source(name, str(spec.path))
    source = spec_from_file_location(name, spec.path, loader=loader,
                                     submodule_search_locations=[str(spec.path.parent)])
    module = module_from_spec(source)
    sys.modules[name] = module
    if not _Imports.packages:
        sys.meta_path.insert(0, _Imports)
    _Imports.packages.add(name)
    return module


def release_module(name):
    if name not in _Imports.packages:
        return
    for key in tuple(sys.modules):
        if key == name or key.startswith(name + "."):
            sys.modules.pop(key, None)
    _Imports.packages.remove(name)
    if not _Imports.packages:
        sys.meta_path.remove(_Imports)
