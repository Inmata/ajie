"""插件参数的声明、默认值和校验。管理界面和实际加载共用一份声明。"""
from __future__ import annotations

import math
from copy import deepcopy

from ..account import validate_account
from ..messaging.text import validate_target


_TYPES = {
    "string": (str,), "boolean": (bool,), "integer": (int,),
    "number": (int, float), "array": (list,), "object": (dict,),
}
_COMMON = {
    "enabled": {"type": "boolean", "title": "启用"},
    "include_rooms": {"type": "array", "title": "仅在这些群启用", "items": {"type": "string"},
                      "description": "留空时不限制会话，填写后不接收私聊。", "default": []},
    "exclude_rooms": {"type": "array", "title": "排除这些群", "items": {"type": "string"},
                      "description": "排除名单优先。", "default": []},
}
_SENDERS = {
    "sender_scope": {"type": "string", "title": "可用成员", "enum": ["全部成员", "仅维护者", "指定成员"],
                     "default": "全部成员", "description": "先匹配适用群聊，再按发消息的微信账号筛选。"},
    "sender_ids": {"type": "array", "items": {"type": "string"}, "title": "成员微信 ID", "default": [],
                   "description": "同一名单适用于上面选中的所有群。输入微信 ID，不能用昵称。"},
}
_ORDER = {"at_most": "不能大于", "less_than": "必须小于"}


def _check(path, field, value):
    kind = field["type"]
    if type(value) not in _TYPES[kind] or (type(value) is float and not math.isfinite(value)):
        raise ValueError(f"{path} 类型应为 {kind}")
    if "enum" in field and value not in field["enum"]:
        raise ValueError(f"{path} 不在可选值内")
    if "minimum" in field and value < field["minimum"]:
        raise ValueError(f"{path} 不能小于 {field['minimum']}")
    if "maximum" in field and value > field["maximum"]:
        raise ValueError(f"{path} 不能大于 {field['maximum']}")
    if kind == "array" and "items" in field:
        for index, item in enumerate(value):
            _check(f"{path}[{index}]", field["items"], item)
    if kind == "object" and "properties" in field:
        _fill(path, field["properties"], value)


def _declaration(path, field):
    if not isinstance(field, dict) or field.get("type") not in tuple(_TYPES):
        raise ValueError(f"{path} 缺少有效 type")
    for key in ("title", "description"):
        if key in field and not isinstance(field[key], str):
            raise ValueError(f"{path}.{key} 应为字符串")
    if "required" in field and type(field["required"]) is not bool:
        raise ValueError(f"{path}.required 应为布尔值")
    for key in ("minimum", "maximum"):
        if key in field and (field["type"] not in ("number", "integer")
                             or type(field[key]) not in (float, int) or not math.isfinite(field[key])):
            raise ValueError(f"{path}.{key} 仅适用于数值，且应为有限数值")
    if "minimum" in field and "maximum" in field and field["minimum"] > field["maximum"]:
        raise ValueError(f"{path} 最小值不能超过最大值")
    if "items" in field:
        if field["type"] != "array":
            raise ValueError(f"{path}.items 仅用于数组")
        _declaration(f"{path}.items", field["items"])
    if "properties" in field:
        if field["type"] != "object" or not isinstance(field["properties"], dict):
            raise ValueError(f"{path}.properties 应为对象参数的字段声明")
        for key, child in field["properties"].items():
            _declaration(f"{path}.{key}", child)
    if "enum" in field:
        if not isinstance(field["enum"], list) or not field["enum"]:
            raise ValueError(f"{path}.enum 应为非空数组")
        for value in field["enum"]:
            _check(f"{path}.enum", field, value)
    if "default" in field:
        _check(f"{path}.default", field, field["default"])


def read_options(manifest):
    options = manifest.get("options", {})
    if not isinstance(options, dict):
        raise ValueError("plugin.json 的 options 应为对象")
    for key, field in options.items():
        if not key or key in _COMMON or key in _SENDERS or key == "room_overrides":
            raise ValueError(f"plugin.json 的 options 参数名不可用：{key!r}")
        _declaration(f"options.{key}", field)
        if "per_room" in field and (type(field["per_room"]) is not bool or field["type"] not in ("integer", "number")):
            raise ValueError(f"options.{key}.per_room 仅适用于数值参数，需填写布尔值")
    for key, field in options.items():
        for rule in _ORDER.keys() & field.keys():
            target = field[rule]
            if (not isinstance(target, str) or target not in options or target == key
                    or any(options[k]["type"] not in ("integer", "number") for k in (key, target))):
                raise ValueError(f"options.{key}.{rule} 需要另一个数值参数名")
    return options


def option_schema(spec):
    fields = deepcopy({**_COMMON, **spec.options})
    # 共享服务、定时器和多人游戏还会收到别的入口发来的任务，不能承诺只按指令发送人过滤。
    if spec.api == "v1" and (spec.commands or spec.admin_commands) and not spec.provides:
        fields.update(deepcopy(_SENDERS))
    fields["enabled"]["default"] = spec.default_enabled
    return fields


def _fill(path, fields, values, *, strict=True):
    unknown = values.keys() - fields.keys()
    if strict and unknown:
        raise ValueError(f"{path} 存在未声明参数：{', '.join(sorted(unknown))}")
    for key, field in fields.items():
        if key not in values:
            if "default" in field:
                values[key] = deepcopy(field["default"])
            elif field.get("required"):
                raise ValueError(f"{path}.{key} 为必填项")
            else:
                continue
        _check(f"{path}.{key}", field, values[key])


def _check_order(path, fields, values):
    for key, field in fields.items():
        for rule in _ORDER.keys() & field.keys():
            target = field[rule]
            if key in values and target in values and (values[key] > values[target] or
                    rule == "less_than" and values[key] == values[target]):
                raise ValueError(f"{path} 的{field.get('title', key)}{_ORDER[rule]}{fields[target].get('title', target)}")


def validate_options(spec, options):
    """返回本次加载使用的独立快照。老插件未声明 options 时仍可自定义参数。"""
    path = f"plugins.{spec.name}"
    if not isinstance(options, dict):
        raise ValueError(f"{path} 应为对象")
    values = deepcopy(options)
    overrides = values.pop("room_overrides", {})
    fields = option_schema(spec)
    if "sender_scope" not in fields and _SENDERS.keys() & values.keys():
        raise ValueError("此插件不能按指令发送人限制成员")
    _fill(path, fields, values, strict=spec.declares_options)
    if values.get("sender_scope") == "指定成员" and not values["sender_ids"]:
        raise ValueError("请至少指定一位可用成员")
    for sender in values.get("sender_ids", []):
        validate_account(sender)
    _check_order(path, spec.options, values)
    if not isinstance(overrides, dict):
        raise ValueError(f"{path}.room_overrides 需要按群填写")
    for room, changes in overrides.items():
        if (not validate_target(room).endswith("@chatroom") or room == "@chatroom"
                or not isinstance(changes, dict)):
            raise ValueError(f"{path}.room_overrides 需要群 ID 和参数")
        for key, value in changes.items():
            field = spec.options.get(key, {})
            if not field.get("per_room"):
                raise ValueError(f"{path}.{key} 不能按群设置")
            _check(f"{path}.{room}.{key}", field, value)
        _check_order(f"{path}.{room}", spec.options, {**values, **changes})
    if overrides:
        values["room_overrides"] = overrides
    for field in ("include_rooms", "exclude_rooms"):
        for room in values[field]:
            if not validate_target(room).endswith("@chatroom") or room == "@chatroom":
                raise ValueError(f"{path}.{field} 需要群 ID")
    return values
