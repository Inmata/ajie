"""管理台在现有群目录、资料审核与记忆修订规则上执行操作。"""
from __future__ import annotations

import re
from plugins._shared.voice import fixed_members, set_fixed_voice
from wxbot_framework.authorization import LOCAL_EDITOR
from wxbot_framework.conversation.dialogue import CHAT_STYLE_PROMPT
from wxbot_framework.conversation.members import parse_json_list
from wxbot_framework.conversation.personality import (DEFAULT_VOICE, VOICE_FEATURE, PersonalityState, room_voice,
                                                      system_with_personality)
from wxbot_framework.integrations.jev import JevClient
from wxbot_framework.integrations.llm import LLMClient
from wxbot_framework.integrations.media_resources import media_paths
from wxbot_framework.integrations.voice_local import LocalVoice
from wxbot_framework.memory.persona import MAX_TEXT_CHARS, PersonaDeriver
from wxbot_framework.timeutil import format_local
from . import VERSION
from .extensions import present_plugins
from .settings import require_model


def room_persona(runtime, knowledge, room):
    if knowledge is None:
        state = PersonalityState(room, **runtime.store.load()["persona"])
        versions = []
    else:
        with knowledge.lock:
            state = knowledge.members.personality(room)
            versions = knowledge.members.persona_versions(room)
    return {
        "revision": state.revision, "version": state.generation, "supplement": state.supplement,
        "max_chars": MAX_TEXT_CHARS, "name": state.name, "spoken_name": state.spoken_name, "voice": state.voice,
        "creator": state.creator.name if state.creator else "", "friend": state.close_friend.name if state.close_friend else "",
        "prompt": system_with_personality(CHAT_STYLE_PROMPT, state, for_reply=True),
        "versions": [dict(version=v["version"], text=v["text"], source=v["source"],
                          created_at=format_local(v["created_at"], knowledge.display_timezone))
                     for v in reversed(versions)],
    }


def preview_room_persona(runtime, body):
    room = body.get("room")
    with runtime.knowledge(room, create=False) as knowledge:
        data = runtime.store.load()
        if not data["history_enabled"] or data["daily_clear"]:
            raise ValueError("试生成需要保存聊天记录，并关闭每日清空")
        if knowledge is None:
            raise ValueError("观察期内没有可用于归纳的群友发言")
        if knowledge.members.persona_revision(room) != body.get("revision"):
            raise ValueError("本群人格已有变化，请刷新后再操作")
        require_model(data)
        path = runtime.store.path
        deriver = PersonaDeriver(knowledge.members, LLMClient.learning_from_file(path),
                                 JevClient.from_file(path), days=data["memory"]["persona_days"])
        sample = deriver.sample(room)
    result = deriver.summarize(room, *sample, dry_run=True)
    if result.status != "dry_run":
        raise ValueError({
            "no_messages": "观察期内没有可用于归纳的群友发言",
            "names_failed": "无法读取群成员名单，已停止归纳",
            "llm_failed": "归纳失败，请检查学习模型设置",
            "jev_failed": "筛查失败，请检查判断服务设置",
            "empty": "本次没有筛选出合适的表达习惯",
        }[result.status])
    return {"text": result.data["text"], "count": result.message_count, "kept": result.kept}


def change_room_persona(knowledge, room, body):
    members = knowledge.members
    revision, op = body.get("revision"), body.get("op")
    with knowledge.database.transaction():
        current = members.personality(room)
        if type(revision) is not int or revision != current.revision:
            raise ValueError("本群人格已有变化，请刷新后再操作")
        if op == "save":
            text = body.get("text")
            if not isinstance(text, str) or not text.strip() or len(text.strip()) > MAX_TEXT_CHARS:
                raise ValueError(f"请填写 1 到 {MAX_TEXT_CHARS} 字的群人格补充")
            if text.strip() == current.supplement:
                raise ValueError("群人格补充没有变化")
            version = members.save_persona(room, {"text": text.strip()}, source="manual", expected_revision=revision)
        elif op in ("activate", "rollback"):
            version = body.get("version")
            if op == "rollback":
                version = members.rollback_persona(room)
            else:
                if type(version) is not int or not 0 <= version < 2**63:
                    raise ValueError("请选择已保存的群人格版本")
                members.activate_persona(room, version)
            # 损坏的旧补充会被读取为基准，不能向界面宣称切换成功。
            if members.personality(room).generation != version:
                raise ValueError("该版本的群人格内容不可用")
        else:
            raise ValueError("请选择群人格操作")
    return {"version": version, "message": f"已启用群人格第 {version} 版" if version else "本群已恢复基准人格"}


def voice_choices(data, directory):
    return LocalVoice.available_voices(media_paths(data, directory)["voice"])


def manage_room_voice(runtime, knowledge, room, action, body):
    data = runtime.store.load()
    voices = voice_choices(data, runtime.store.path.parent)
    if knowledge is None:
        voice = data["persona"]["voice"]
        return {"voice": voice, "override": None, "default_voice": voice, "choices": voices}
    members = knowledge.members
    if action == "change_room_voice":
        if "voice" not in body or (body["voice"] is not None and body["voice"] not in voices):
            raise ValueError("请选择已安装的音色，或恢复继承全局默认")
        if body["voice"] is None:
            members.room_state.clear(room, VOICE_FEATURE)
        else:
            members.room_state.put(room, VOICE_FEATURE, {"voice": body["voice"]})
    with knowledge.lock:
        saved = members.room_state.get(room, VOICE_FEATURE) or {}
        return {"voice": room_voice(members.room_state, room), "override": saved.get("voice") or None,
                "default_voice": members.persona.get("voice") or DEFAULT_VOICE, "choices": voices}


def memories(knowledge, room, query="", limit=50, *, forgotten=False):
    if type(limit) is not int or not 1 <= limit <= 250:
        raise ValueError("每次可以查看 1 到 250 项记忆")
    if not isinstance(query, str):
        raise ValueError("请输入搜索内容")
    if knowledge is None:
        return {"items": []}
    with knowledge.lock:
        rows = knowledge.connection().execute("""
            SELECT i.id, e.name, i.kind, i.content, i.updated_at, i.status, i.revision
            FROM knowledge_items i JOIN knowledge_entities e
              ON e.id=i.entity_id AND e.epoch=i.epoch AND e.room=i.room AND e.account=i.account
            WHERE i.account=? AND i.room=? AND e.status='active'
              AND i.status IN ('active','candidate','forgotten') AND (i.status='forgotten')=?
              AND (instr(i.content,?)>0 OR instr(e.name,?)>0 OR instr(i.slot,?)>0)
            ORDER BY i.updated_at DESC, i.id DESC LIMIT ?""",
            (knowledge.account, room, forgotten, query, query, query, limit))
        return {"items": [dict(row, updated_at=format_local(row["updated_at"], knowledge.display_timezone))
                          for row in rows]}


def memory_sources(knowledge, room, rows):
    members = knowledge.members
    messages = []
    if members.history_enabled and not members.daily_clear:
        for row in rows:
            mid = row["message_id"]
            if row["matched"]:
                messages.extend(members.recent_rows(room, after_id=mid-1, before_id=mid+1, limit=1,
                                                    context=True, firsthand=True, members_only=True))
    evidence = {m["id"]: m for m in members.label_speakers(messages, room)}
    result = []
    for row in rows:
        mid = row["message_id"]
        message = evidence.get(mid)
        if mid is not None:
            kind = "群聊消息"
        else:
            kind = {"manual": "人工添加", "seed": "初始资料导入"}.get(row["origin"].partition(":")[0], "来源未知")
        result.append(dict(kind=kind, message_id=mid, time=format_local(row["source_time"], knowledge.display_timezone),
                           speaker=message["speaker_name"] if message else "", text=message["text"] if message else ""))
    return result


def memory_detail(knowledge, room, ident, page):
    if type(page) is not int or not 1 <= page <= 100_000:
        raise ValueError("请选择有效的记录页")
    sources = knowledge.item_sources(ident, page=page)
    edits = knowledge.item_edits(ident, page=page)
    more = ((len(sources) == 10 and knowledge.item_sources(ident, page=page + 1)) or
            (len(edits) == 10 and knowledge.item_edits(ident, page=page + 1)))
    return {"sources": memory_sources(knowledge, room, sources), "more": bool(more),
            "edits": [dict(row, edited_at=format_local(row["edited_at"], knowledge.display_timezone))
                      for row in edits]}


def memory_action(knowledge, room, action, body):
    ident = body.get("id")
    if type(ident) is not int:
        raise ValueError("请选择记忆条目")
    if knowledge is None:
        raise ValueError("这条记忆已不在当前资料中，请刷新列表")
    with knowledge.lock:
        item = knowledge.admin_item(room, ident)
        entity = knowledge.admin_entity(room, item["entity_id"])
        if (entity["status"] != "active" or item["epoch"] != entity["epoch"]
                or item["status"] not in ("active", "candidate", "forgotten")):
            raise ValueError("这条记忆已不在当前资料中，请刷新列表")
        revision = body.get("revision", item["revision"])
        if type(revision) is not int or revision != item["revision"]:
            raise ValueError("记忆已有更新，请刷新后再操作")
        if action == "memory_detail":
            return memory_detail(knowledge, room, ident, body.get("page", 1))
        if action == "restore_memory" and item["status"] == "forgotten":
            knowledge.restore_memory(room, ident, LOCAL_EDITOR)
            return {"message": "已恢复这条记忆并保存修订记录"}
        if item["status"] == "forgotten" or action == "restore_memory":
            raise ValueError("记忆状态已改变，请刷新列表")
        if action == "forget_memory":
            knowledge.edit(room, ident, LOCAL_EDITOR, forget=True)
            return {"message": "已停用这条记忆"}
        content = body.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("请填写修改后的记忆")
        knowledge.edit(room, ident, LOCAL_EDITOR, content=content)
        return {"message": "已保存修订记录"}


def people(knowledge, room, query=""):
    if not isinstance(query, str):
        raise ValueError("请输入人物名、别名或微信 ID")
    if knowledge is None:
        return {"items": []}
    with knowledge.lock:
        state = knowledge.members.personality(room)
        fixed = fixed_members(knowledge.members.room_state, room)
        result = []
        for row in knowledge.connection().execute("""
                SELECT id,name,wxid,aliases FROM knowledge_entities
                WHERE account=? AND room=? AND status='active' AND entity_key LIKE 'person:%'
                ORDER BY name,id""", (knowledge.account, room)):
            aliases = parse_json_list(row["aliases"])
            if query and not any(query.casefold() in s.casefold() for s in [row["name"], row["wxid"] or "", *aliases]):
                continue
            relation = ""
            if state.creator and row["id"] == state.creator.entity_id:
                relation = "创造者"
            elif state.close_friend and row["id"] == state.close_friend.entity_id:
                relation = "挚友"
            result.append(dict(id=row["id"], name=row["name"], wxid=row["wxid"] or "",
                               aliases=aliases, relation=relation, fixed_voice=bool(fixed.get(row["wxid"]))))
        return {"items": result}


def active_person(knowledge, room, ident):
    if type(ident) is not int or not 0 < ident < 2**63:
        raise ValueError("请选择本群人物")
    entity = knowledge.admin_entity(room, ident)
    if not entity["entity_key"].startswith("person:") or entity["status"] != "active":
        raise ValueError("请选择本群的有效人物")
    return entity


def change_member_voice(runtime, knowledge, room, body):
    enabled = body.get("enabled")
    if type(enabled) is not bool:
        raise ValueError("请选择开启或关闭固定语音")
    voice = next((row for row in present_plugins(runtime.plugins) if row["name"] == "voice_reply"), None)
    if not voice or not voice["enabled"]:
        raise ValueError("请先在插件中心启用「语音回答」")
    if room not in voice["effective_rooms"] or (runtime.running and not voice["active"]):
        raise ValueError("本群暂时无法使用固定语音，请检查「语音回答」和「艾特对话」的启用状态及适用群聊")
    if knowledge is None:
        raise ValueError("请先绑定本群成员")
    with knowledge.database.transaction():
        entity = active_person(knowledge, room, body.get("id"))
        wxid = entity["wxid"]
        if not wxid or wxid != body.get("wxid"):
            raise ValueError("成员绑定已变化，请刷新列表后再设置固定语音")
        if wxid == knowledge.account:
            raise ValueError("不能给机器人自己设置固定语音")
        set_fixed_voice(knowledge.members.room_state, room, wxid, enabled)
    return {"fixed_voice": enabled}


def person(knowledge, room, op, *, id=None, wxid="", name="", alias=""):
    members = knowledge.members
    with knowledge.database.transaction():
        if op == "bind":
            from wxbot_framework.account import validate_account
            validate_account(wxid)
            if not isinstance(name, str) or not name.strip():
                raise ValueError("请填写人物名")
            entity = knowledge.link(room, wxid, name.strip(), LOCAL_EDITOR, create_if_missing=True)
            return {"message": "已绑定人物", "id": entity["id"]}
        entity = active_person(knowledge, room, id)
        if op == "rename":
            knowledge.change_identity(room, id, LOCAL_EDITOR, name=name)
        elif op == "alias":
            if not isinstance(alias, str) or alias[:1] not in ("+", "-") or len(alias) < 2:
                raise ValueError("请在别名前加上 + 或 -")
            knowledge.change_identity(room, id, LOCAL_EDITOR, alias=alias[1:], remove=alias[0] == "-")
        elif op == "unbind":
            knowledge.change_identity(room, id, LOCAL_EDITOR, unlink=True)
        elif op == "creator":
            members.set_creator(room, entity)
        elif op == "friend":
            members.set_close_friend(room, entity)
        elif op in {"clear_creator", "clear_friend"}:
            snapshot = members.personality(room)
            rel = snapshot.creator if op == "clear_creator" else snapshot.close_friend
            if not rel or rel.entity_id != id:
                raise ValueError("关系已改变，请刷新人物列表")
            (members.set_creator if op == "clear_creator" else members.set_close_friend)(room, None)
        else:
            raise ValueError("无法识别人物操作")
    return {"message": "已更新人物资料"}


def operate(runtime, action, body):
    room = body.get("room")
    create = action not in ("people", "memories", "memory_detail", "room_voice", "room_persona", "change_member_voice")
    with runtime.knowledge(room, create=create) as knowledge:
        if action == "memories":
            return memories(knowledge, room, body.get("query", ""), body.get("limit", 50),
                            forgotten=body.get("forgotten") is True)
        if action == "room_persona":
            return room_persona(runtime, knowledge, room)
        if action == "change_room_persona":
            return change_room_persona(knowledge, room, body)
        if action in ("room_voice", "change_room_voice"):
            return manage_room_voice(runtime, knowledge, room, action, body)
        if action == "change_member_voice":
            return change_member_voice(runtime, knowledge, room, body)
        if action == "people":
            return people(knowledge, room, body.get("query", ""))
        if action == "person":
            return person(knowledge, room, body.get("op"), id=body.get("id"), wxid=body.get("wxid", ""),
                          name=body.get("name", ""), alias=body.get("alias", ""))
        return memory_action(knowledge, room, action, body)


def learning_status(db, data, worker=None):
    options = data["plugins"].get("memory_learning", {})
    included = set(options.get("include_rooms") or data["groups"])
    allowed = included.intersection(data["groups"]).difference(options.get("exclude_rooms", []))
    result = {"enabled": data["memory"]["enabled"], "running": bool(worker and worker.thread.is_alive()),
              "eligible_rooms": len(allowed), "last_success": "", "error": "",
              "version": VERSION, "pending": 0, "failures": 0, "rooms": []}
    if db is None:
        result["pending"] = None
        return result
    for room in sorted(allowed):
        args = (data["wechat_account"], room)
        row = db.execute("""SELECT cursor_id,updated_at,last_error,failures,failed_at
            FROM memory_cursors LEFT JOIN learning_failures USING(account,room)
            WHERE account=? AND room=?""", args).fetchone()
        cursor, updated, error, failures, failed_at = row or (0, None, None, None, None)
        pending, = db.execute("""SELECT count(*) FROM messages WHERE account=? AND room=?
            AND id>? AND context_kind<>'forwarded'""", (*args, cursor)).fetchone()
        if error and not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,63}", error):
            error = "学习失败"
        item = dict(id=room, cursor=cursor, last_success=updated or "", error=error or "",
                    pending=pending, failures=failures or int(bool(error)), failed_at=failed_at or "")
        result["rooms"].append(item)
        result["last_success"] = max(result["last_success"], item["last_success"])
        result["pending"] += pending
        result["failures"] += item["failures"]
        if error:
            result["error"] = f"{error} · 连续 {item['failures']} 次，保留下次重试"
    return result
