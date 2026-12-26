"""审查指定 A 姐实例中的空档案与疑似功能反馈。默认只读。

指定 --room 后先预览。核对编号后用 --apply 和 --quarantine / --forget
明确选择要处理的记录。隔离与停用保留原文及来源，写入前备份聊天库。
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from tools.recover_bridge import stopped_profile
from wxbot_framework.storage.database import backup_database


POLLUTION_RULES = (
    ("回复格式要求", ("只回两个字", "只回2个字", "回复格式", "输出的格式", "不要用json", "不要用 json")),
    ("一次性机器人测试", ("测试机器人", "机器人测试", "test bot", "试试它")),
    ("疑似功能反馈", ("没人味", "语气生硬", "像客服", "认人不全", "认不全", "不认识我", "识别不了",
                     "机器人目前", "机器人暂时", "建议大伙先写记忆")),
)


def classify_pollution(content):
    text = (content or "").casefold()
    for reason, keywords in POLLUTION_RULES:
        if any(keyword in text for keyword in keywords):
            return reason
    return None


def scan(db, account, room):
    empty_people = {row["id"]: dict(row) for row in db.execute("""
        SELECT e.* FROM knowledge_entities e WHERE e.account=? AND e.room=? AND e.entity_key LIKE 'person:%'
        AND e.wxid IS NULL AND e.status='active' AND e.pinned=0
        AND NOT EXISTS (SELECT 1 FROM knowledge_items i WHERE i.entity_id=e.id)
        AND NOT EXISTS (SELECT 1 FROM knowledge_entity_edits ed WHERE ed.entity_id=e.id
                        AND ed.account=e.account AND ed.room=e.room)
        ORDER BY e.id""", (account, room))}
    polluted = {}
    for row in db.execute("""
        SELECT i.id,i.content FROM knowledge_items i JOIN knowledge_entities e ON e.id=i.entity_id
        WHERE i.account=? AND i.room=? AND e.account=i.account AND e.room=i.room
        AND e.status='active' AND i.epoch=e.epoch AND i.status='active' AND i.manual=0
        AND e.entity_key LIKE 'group:%' ORDER BY i.id""", (account, room)):
        reason = classify_pollution(row["content"])
        if reason:
            polluted[row["id"]] = (row["content"], reason)
    return empty_people, polluted


def apply(db, account, room, people, memories):
    now = datetime.now(timezone.utc).isoformat()
    with db:
        for entity in people:
            db.execute("UPDATE knowledge_entities SET status='quarantined' WHERE id=?", (entity["id"],))
            db.execute("""INSERT INTO knowledge_entity_edits
                (account,room,entity_id,editor,action,previous,replacement,edited_at) VALUES(?,?,?,?,?,?,?,?)""",
                (account, room, entity["id"], "cleanup-tool", "quarantine",
                 json.dumps(entity, ensure_ascii=False), json.dumps({"status": "quarantined"}), now))
        for ident, (content, reason) in memories.items():
            db.execute("UPDATE knowledge_items SET status='forgotten',manual=1,revision=revision+1,updated_at=? WHERE id=?",
                       (now, ident))
            db.execute("INSERT INTO knowledge_edits(item_id,editor,action,previous,replacement,edited_at) VALUES(?,?,?,?,?,?)",
                       (ident, "cleanup-tool", "forget-pollution", content, f"[{reason}] {content}", now))


def cleanup(directory, room, *, dry_run=True, quarantine=(), forget=()):
    selected_people, selected_memories = set(quarantine), set(forget)
    if dry_run and (selected_people or selected_memories):
        raise ValueError("指定处理编号时请加 --apply")
    if not dry_run and not (selected_people or selected_memories):
        raise ValueError("请先预览并明确指定需要处理的编号")
    with stopped_profile(directory) as (store, config):
        if room not in config["groups"] and room not in config["inactive_groups"]:
            raise ValueError("所选群不在此实例的群列表中")
        path = store.database
        if not path.is_file():
            raise ValueError("这个实例没有可清理的聊天库")
        mode = "ro" if dry_run else "rw"
        with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)) as db:
            db.row_factory = sqlite3.Row
            account = config["wechat_account"]
            empty_people, polluted = scan(db, account, room)
            result = {"dry_run": dry_run, "quarantine": list(empty_people),
                      "disable": [{"id": ident, "reason": reason} for ident, (_, reason) in polluted.items()]}
            if not dry_run:
                if selected_people - empty_people.keys() or selected_memories - polluted.keys():
                    raise ValueError("所选编号不在本群的当前候选中，请重新预览")
                backup = backup_database(db, path, "before-cleanup")
                apply(db, account, room, [empty_people[ident] for ident in sorted(selected_people)],
                      {ident: polluted[ident] for ident in sorted(selected_memories)})
                result.update(backup=backup.name, quarantine=sorted(selected_people),
                              disable=[row for row in result["disable"] if row["id"] in selected_memories])
            return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True, help="要维护的 A 姐实例数据目录")
    parser.add_argument("--room", required=True, help="要维护的群 ID")
    parser.add_argument("--apply", action="store_true", help="备份并处理明确指定的编号")
    parser.add_argument("--quarantine", type=int, action="append", default=[], help="预览中的人物编号，可重复")
    parser.add_argument("--forget", type=int, action="append", default=[], help="预览中的记忆编号，可重复")
    args = parser.parse_args()
    try:
        result = cleanup(args.data_dir, args.room, dry_run=not args.apply, quarantine=args.quarantine, forget=args.forget)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        print(f"清理未完成：{error}", file=sys.stderr)
        raise SystemExit(1) from None
