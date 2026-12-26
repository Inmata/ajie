"""管理台在现有群目录、资料审核与记忆修订规则上执行操作。"""
from __future__ import annotations

import re
from wxbot_framework.authorization import LOCAL_EDITOR
from wxbot_framework.conversation.members import parse_json_list
from . import VERSION

def memories(knowledge, room, query="", limit=50):
    if type(limit) is not int or not 1 <= limit <= 250:
        raise ValueError("每次可以查看 1 到 250 项记忆")
    if not isinstance(query, str):
        raise ValueError("请输入搜索内容")
    with knowledge.lock:
        rows = knowledge.connection().execute("""
            SELECT i.id, e.name, i.kind, i.content, i.updated_at, i.status
            FROM knowledge_items i JOIN knowledge_entities e
              ON e.id=i.entity_id AND e.epoch=i.epoch AND e.room=i.room AND e.account=i.account
            WHERE i.account=? AND i.room=? AND e.status='active' AND i.status IN ('active','candidate')
              AND (instr(i.content,?)>0 OR instr(e.name,?)>0 OR instr(i.slot,?)>0)
            ORDER BY i.updated_at DESC, i.id DESC LIMIT ?""",
            (knowledge.account, room, query, query, query, limit))
        return {"items": [dict(row) for row in rows]}


def people(knowledge, room, query=""):
    if not isinstance(query, str):
        raise ValueError("请输入人物名、别名或微信 ID")
    with knowledge.lock:
        state = knowledge.members.personality(room)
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
                               aliases=aliases, relation=relation))
        return {"items": result}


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
        if type(id) is not int:
            raise ValueError("请选择本群人物")
        entity = knowledge.admin_entity(room, id)
        if not entity["entity_key"].startswith("person:") or entity["status"] != "active":
            raise ValueError("请选择本群的有效人物")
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
    with runtime.knowledge(room) as knowledge:
        if action == "memories":
            return memories(knowledge, room, body.get("query", ""), body.get("limit", 50))
        if action == "people":
            return people(knowledge, room, body.get("query", ""))
        if action == "person":
            return person(knowledge, room, body.get("op"), id=body.get("id"), wxid=body.get("wxid", ""),
                          name=body.get("name", ""), alias=body.get("alias", ""))
        ident = body.get("id")
        if type(ident) is not int:
            raise ValueError("请选择记忆条目")
        forget = action == "forget_memory"
        content = None if forget else body.get("content")
        if not forget and (not isinstance(content, str) or not content.strip()):
            raise ValueError("请填写修改后的记忆")
        knowledge.edit(room, ident, LOCAL_EDITOR, forget=forget, content=content)
        return {"message": "已停用这条记忆" if forget else "已保存修订记录"}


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
