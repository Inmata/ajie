"""后台学习只在当前账号、群和档案版本内核对授权及原始来源。"""
from __future__ import annotations

import re
import unicodedata


def norm(value):
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(re.findall(r"[a-z0-9\u3400-\u9fff]+", text))


def learning_limits(knowledge, room, senders):
    db = knowledge.connection()
    # 人格补充也可单独从成员库只读归纳，此时可能还没有记忆表。
    if not senders or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_entities'").fetchone():
        return {}
    placeholders = ",".join("?" for _ in senders)
    rows = db.execute(f"""
        SELECT e.wxid, e.learning_floor, EXISTS(
            SELECT 1 FROM knowledge_items i
            WHERE i.entity_id=e.id AND i.epoch=e.epoch AND i.status='forgotten'
        ) AS revoked
        FROM knowledge_entities e
        WHERE e.account=? AND e.room=? AND e.wxid IN ({placeholders})
    """, (knowledge.account, room, *senders))
    return {row["wxid"]: (row["learning_floor"], row["revoked"]) for row in rows}


def original_rows(knowledge, room, item_id):
    return knowledge.connection().execute("""
        SELECT m.id,m.text FROM knowledge_sources s JOIN messages m ON m.id=s.message_id
        WHERE s.item_id=? AND m.account=? AND m.room=? ORDER BY m.id DESC LIMIT 12
    """, (item_id, knowledge.account, room)).fetchall()
