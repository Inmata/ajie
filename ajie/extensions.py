"""插件管理协议，读取清单并保留停机、失败和实际可用性差异。"""
from __future__ import annotations

from pathlib import Path

from wxbot_framework.config import blocked_by_history, validate_name
from wxbot_framework.plugin_engine.manifest import validate_options
from .settings import verify_revision

TITLES = {
    "mention_chat": "艾特对话", "knowledge": "人物档案与记忆查询", "idiom_chain": "成语接龙",
    "stickers": "表情包", "proactive_chat": "主动接话", "chat_summary": "群聊总结",
    "web_search": "联网搜索",
    "image_generation": "生图与改图",
    "vision": "识图",
    "voice_reply": "语音回答",
    "song_request": "点歌",
    "voice_recognition": "语音识别",
    "cold_reply": "冷处理",
    "memory_recall": "记忆与历史取材",
    "memory_learning": "后台学习",
    "scheduled_chat": "定时聊天",
    "repeat": "自动加一",
}
GROUPS = {
    "对话": {"mention_chat", "cold_reply", "repeat", "proactive_chat"},
    "记忆": {"knowledge", "memory_learning", "memory_recall", "chat_summary"},
    "媒体": {"song_request", "voice_reply", "voice_recognition", "vision", "image_generation"},
    "娱乐": {"stickers", "idiom_chain"},
    "定时": {"scheduled_chat"},
}
EXCLUDED = {"enabled", "include_rooms", "exclude_rooms", "room_overrides"}


def field(key, raw):
    kind = {"boolean": "bool", "string": "text", "integer": "number", "number": "number",
            "array": "list" if raw.get("items", {}).get("type") == "string" else "json",
            "object": "json"}[raw["type"]]
    if "enum" in raw and raw["type"] == "string":
        kind = "select"
    result = {"key": key, "label": raw.get("title") or key, "type": kind, "apply": "reload"}
    for name, target in (("description", "help"), ("enum", "options"), ("minimum", "min"),
                         ("maximum", "max"), ("default", "default")):
        if name in raw:
            result[target] = raw[name]
    if raw["type"] == "integer":
        result["step"] = 1
    if raw.get("per_room"):
        result["per_room"] = True
    return result


def dependency_message(error):
    reason, _, names = error.partition("：")
    if reason not in ("依赖插件不可用", "请先停用依赖此插件的插件"):
        return error
    titles = "、".join(TITLES.get(name, name) for name in names.split(", "))
    if reason == "依赖插件不可用":
        return f"请先启用并检查「{titles}」，再重试。"
    return f"请先停用依赖它的插件「{titles}」。"


def _scope(groups, options):
    return groups.intersection(options.get("include_rooms") or groups).difference(options.get("exclude_rooms", []))


def _contextual_issue(options, rooms):
    if not options.get("contextual_routing") or rooms.intersection(options.get("contextual_rooms", [])):
        return ""
    if not rooms:
        return "上下文判断未生效。请先启用群并加入「适用群聊」，或在「插件参数」关闭上下文判断。"
    return "上下文判断未生效。请在「插件参数」勾选至少一个适用群聊，或关闭上下文判断。"


def present_plugins(manager):
    output = []
    rows = manager.status()
    groups = set(manager.config.get("groups", {}))
    tools = manager.config.get("plugins", {}).get("mention_chat", {}).get("tools", {})
    legacy_tools_off = isinstance(tools, dict) and tools.get("enabled") is False
    scopes = {}
    for row in rows:
        options = row["options"]
        if row["active"] or row["state"] == "enabled":
            scopes[row["name"]] = _scope(groups, options)
    for row in rows:
        name = row["name"]
        local = row["source"] == "local"
        options = row["options"]
        fields = [field(key, spec) for key, spec in row["schema"].items() if key not in EXCLUDED]
        saved = {f["key"]: options[f["key"]] for f in fields if f["key"] in options}
        item = {k: row[k] for k in ("name", "description", "enabled", "active", "version", "state",
                                     "error", "handled", "dropped", "errors", "requires", "provides")}
        item.update(title=TITLES.get(name, name), source="local" if local else "builtin",
                    category="本地" if local else next((k for k, names in GROUPS.items() if name in names), "工具"),
                    dependencies=[TITLES.get(n, n) for n in row["dependencies"]],
                    missing=row["missing_capabilities"] + [TITLES.get(n, n) for n in row["missing_dependencies"]],
                    fields=fields, settings=saved,
                    include_rooms=options.get("include_rooms", []), exclude_rooms=options.get("exclude_rooms", []))
        if "messages_pending" in row:
            item.update({k: row[k] for k in ("messages_pending", "borrowed", "model_requests",
                                             "last_callback_at", "last_callback_ms")})
        if any(f.get("per_room") for f in fields):
            item["room_overrides"] = options.get("room_overrides", {})
        if item["state"] == "enabled":
            item["state"] = "ready"
        if blocked_by_history(manager.config, name):
            item["missing"].append("聊天记录")
        if item["error"].startswith("依赖插件不可用：") and not row["missing_dependencies"]:
            item["error"] = f"依赖已就绪，请重载「{item['title']}」。"
        else:
            item["error"] = dependency_message(item["error"])
        if item["enabled"] and item["missing"] and not item["active"]:
            item["state"] = "failed"
        rooms = scopes.get(name, set())
        effective = rooms.copy()
        entrances = ""
        if name == "memory_recall":
            entrances = "艾特对话、主动接话或定时聊天"
            effective &= (scopes.get("mention_chat", set()) | scopes.get("proactive_chat", set())
                          | scopes.get("scheduled_chat", set()))
        elif not local and row["dependencies"]:
            entrances = "、".join(item["dependencies"])
            for dependency in row["dependencies"]:
                effective &= scopes.get(dependency, set())
        if item["missing"]:
            effective.clear()
        item["effective_rooms"] = sorted(effective)
        item["scope_note"] = ""
        if name in scopes and not item["missing"]:
            if legacy_tools_off and name in {"mention_chat", "web_search", "vision"}:
                item["scope_note"] = "旧设置关闭了艾特对话的联网搜索和识图，请删除工具判断阈值中的 enabled。"
            elif name == "mention_chat" and options.get("contextual_routing"):
                item["scope_note"] = _contextual_issue(options, rooms)
            elif not rooms:
                item["scope_note"] = "适用范围内没有已启用的群，请检查群聊设置。"
            elif rooms != effective:
                item["scope_note"] = f"有 {len(rooms - effective)} 个群无法使用，请在同一群开启{entrances}。"
        output.append(item)
    return sorted(output, key=lambda p: (not p["enabled"], p["category"], p["title"]))


def _room_overrides(spec, options, updates, rooms):
    """只修改表单本次提交的群和字段。停用群仍可撤掉旧设置。"""
    if not isinstance(updates, dict):
        raise ValueError("群参数需要按群填写")
    result = dict(options.get("room_overrides", {}))
    for room, patch in updates.items():
        if not isinstance(patch, dict) or (room not in rooms and room not in result):
            raise ValueError("请为适用群聊填写参数")
        changes = dict(result.get(room, {}))
        for key, value in patch.items():
            if not spec.options.get(key, {}).get("per_room"):
                raise ValueError(f"{key} 不能按群设置")
            if value is None:
                changes.pop(key, None)
            elif room in rooms:
                changes[key] = value
            else:
                raise ValueError("不在适用范围的群只能取消单独设置")
        if changes:
            result[room] = changes
        else:
            result.pop(room, None)
    return result


def operate(runtime, action, body):
    with runtime.lock:
        manager = runtime.plugins
        name = body.get("name")
        if action == "install":
            path = body.get("path")
            if not isinstance(path, str) or not Path(path).is_absolute() or body.get("trusted") is not True:
                raise ValueError("请确认信任插件，并指定已解包的本机绝对目录")
            result = manager.update(validate_name(name), path, trusted=True) if name else manager.install(path, trusted=True)
            message = "已更新插件" if name else "已安装，启用后才会加载"
        else:
            name = validate_name(name)
            op = body.get("op")
            data = runtime.store.load()
            if "revision" in body:
                verify_revision(data, body["revision"])
            if op == "enable":
                result = manager.enable(name)
            elif op == "disable":
                result = manager.disable(name)
            elif op == "reload":
                result = manager.reload(name)[0]
            elif op == "remove":
                result = manager.uninstall(name)
            elif op == "save":
                settings = body.get("settings", {})
                if not isinstance(settings, dict) or EXCLUDED.intersection(settings):
                    raise ValueError("插件参数需要按清单填写")
                if name == "mention_chat" and isinstance(settings.get("tools"), dict) and "enabled" in settings["tools"]:
                    raise ValueError("请从工具判断阈值中删除 enabled，在插件中心分别开关联网搜索和识图。")
                changes = {**settings, **{key: body[key] for key in ("include_rooms", "exclude_rooms") if key in body}}
                with manager._changes:
                    specs = manager.discover()
                    spec = specs.get(name)
                    if spec is None:
                        raise ValueError("找不到要设置的插件")
                    previous = data["plugins"].get(name, {})
                    if "room_overrides" in body:
                        scope = _scope(set(data["groups"]), {**previous, **changes})
                        changes["room_overrides"] = _room_overrides(spec, previous, body["room_overrides"], scope)
                    options = validate_options(spec, {**previous, **changes})
                    if name == "mention_chat":
                        rooms = _scope(set(data["groups"]), options)
                        added = set(options["contextual_rooms"]).difference(previous.get("contextual_rooms", []))
                        if not added <= rooms:
                            raise ValueError("上下文判断只能新增已启用且在「适用群聊」内的群")
                        issue = _contextual_issue(options, rooms)
                        if issue:
                            raise ValueError(issue)
                        if options["contextual_routing"] and not options["contextual_model"].strip():
                            raise ValueError("开启上下文判断时请填写判断模型")
                    result = manager.configure(name, changes, specs=specs)
            else:
                raise ValueError("无法识别插件操作")
            message = {"enable": "已启用" if runtime.running else "已启用，启动时加载",
                       "disable": "已停用", "reload": "已重载" if runtime.running else "清单和语法已检查",
                       "remove": "已卸载，插件数据保留", "save": "插件参数已保存"}[op]
        if not result["ok"]:
            raise ValueError(dependency_message(result["error"]) or "插件操作失败")
        if result["state"] == "draining":
            message = "已停止接收新任务，现有任务完成后自动停用"
        return {"message": message, "plugin": result}


def cancellable_tasks(runtime):
    if not runtime.running:
        return {}
    result = {}
    for record in runtime.app.plugins.records.copy().values():
        provider = record.instance
        if record.active and callable(getattr(provider, "cancellable_tasks", None)):
            result.update((key, provider) for key in provider.cancellable_tasks())
    return result
