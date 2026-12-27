"""管理台按账号和群读取人格与记忆。模型和收发均为本地合成端。"""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch
from contextlib import closing
from datetime import datetime, timedelta, timezone

import test_ajie_management as fixture
from wxbot_framework.app.maintenance import MaintenanceService
from wxbot_framework.authorization import LOCAL_EDITOR
from wxbot_framework.conversation.members import MemberStore
from wxbot_framework.memory.knowledge import KnowledgeStore
from wxbot_framework.memory.quiet import original_rows
from wxbot_framework.messaging.message import Message

ROOM, OFF = fixture.ROOM, fixture.OFF
OTHER = "333000@chatroom"


class PersonaMemoryTests(unittest.TestCase):
    def setUp(self):
        self.host = fixture.ManagementTest()
        self.addCleanup(self.host.doCleanups)
        self.host.setUp()
        self.host.configure(history=True)
        self.host.save({"logs.trace": False, "persona.prompt": "先听完，再回答。"},
                       groups=[*fixture.GROUPS, {"id": OTHER, "enabled": True, "name": "另一群"}])
        self.m = self.host.m

    def call(self, action, *, room=ROOM, **payload):
        return self.m.action({"action": action, "room": room, **payload})

    def change(self, revision, op, **payload):
        return self.call("change_room_persona", op=op, revision=revision, **payload)

    def test_trial_context_stays_with_the_account_and_model_even_when_a_second_window_saves(self):
        scope = self.m.state()["chat_scope"]
        self.host.save({"logs.trace": True})
        self.assertEqual(self.m.state()["chat_scope"], scope)
        history = [{"role": "user", "content": "只给先前的服务"}]
        self.call("chat", text="继续", scope=scope, history=history)
        sent = len(self.host.target.inputs)
        self.host.save({"llm.api_key": "fixture-different-key"})
        with self.assertRaisesRegex(fixture.Conflict, "试聊账号或模型接口"):
            self.call("chat", text="继续", scope=scope, history=history)
        self.assertEqual(len(self.host.target.inputs), sent)
        current = self.m.state()["chat_scope"]
        self.assertNotEqual(scope, current)
        self.call("chat", text="新的问题", scope=current)
        self.assertNotIn(history[0]["content"], str(self.host.target.inputs[-1]))
        self.host.save({"llm.model": "offline-second"})
        self.assertNotEqual(self.m.state()["chat_scope"], current)

    def test_trial_and_presets_leave_live_persona_and_chat_database_untouched(self):
        draft = {"name": "山雀", "prompt": "先聊一本书。", "voice": "清音"}
        saved = self.call("persona_export")["persona"]
        revision = self.m.store.load()["revision"]
        self.assertEqual(self.call("persona_import", preview=True, persona=draft)["persona"], draft)
        self.call("chat", text="书名是什么？", persona=draft)
        prompt = self.host.target.inputs[-1]["messages"][0]["content"]
        self.assertIn("山雀", prompt)
        self.assertIn("先聊一本书。", prompt)
        self.assertNotIn(saved["prompt"], prompt)
        self.assertFalse(self.m.store.database.exists())
        self.assertFalse(self.host.receiver.messages)
        updated = self.call("change_preset", op="save", label=" 读书 ", revision=revision, persona=draft)
        self.assertEqual(self.m.state()["presets"], {"读书": draft})
        self.assertEqual(self.call("persona_export"), {"persona": saved})
        with self.assertRaisesRegex(ValueError, "其他操作更新"):
            self.call("change_preset", op="delete", label="读书", revision=revision)
        backup = self.call("backup")
        self.call("change_preset", op="delete", label="读书", **updated)
        self.assertFalse(self.m.state()["presets"])
        self.call("restore", id=backup["id"])
        self.assertEqual(self.m.state()["presets"], {"读书": draft})
        self.call("chat", text="再问一次")
        self.assertIn(saved["prompt"], self.host.target.inputs[-1]["messages"][0]["content"])
        self.assertNotIn("先聊一本书。", self.host.target.inputs[-1]["messages"][0]["content"])

    def test_trial_and_presets_reject_private_payloads_before_model_use(self):
        persona = self.call("persona_export")["persona"]
        revision = self.m.store.load()["revision"]
        for changes in ({"groups": {}}, {"prompt": "长" * 24001}, {"name": "  "}, {"voice": 3}):
            draft = persona | changes
            with self.subTest(field=next(iter(changes))):
                with self.assertRaises(ValueError):
                    self.call("chat", text="测试", persona=draft)
                with self.assertRaises(ValueError):
                    self.call("change_preset", op="save", label="样本", revision=revision, persona=draft)
        self.assertFalse(self.host.target.inputs)
        self.assertEqual(self.m.store.load()["revision"], revision)

    def test_preview_filters_a_single_group_and_leaves_current_persona_untouched(self):
        self.call("person", op="bind", wxid=fixture.FRIEND, name="小枣")
        with self.m.runtime.knowledge(ROOM) as kb:
            for i, (room, body) in enumerate(((ROOM, "小枣来下棋"), (OTHER, "山上的风筝")), 1):
                kb.members.record(Message(body, room, sender_id=fixture.FRIEND, is_group=True,
                                          session_id="local", sequence=i))
        before = self.call("room_persona")
        with (patch("wxbot_framework.integrations.llm.LLMClient.complete_json",
                   return_value={"topics": ["棋局", "小枣"], "rhythm": "爱讨论棋谱"}) as write,
                patch("wxbot_framework.integrations.jev.JevClient.noul",
                      side_effect=lambda state, qs: [0.0] * len(qs))):
            preview = self.call("preview_room_persona", revision=before["revision"])
            write.assert_called_once()
            payload = json.loads(write.call_args.args[1])
            self.assertEqual(payload["message_count"], 1)
            self.assertNotIn("风筝", str(payload))
            self.assertNotIn("小枣", str(payload))
            self.assertEqual(preview["count"], 1)
            self.assertIn("棋谱", preview["text"])
            self.assertNotIn("小枣", preview["text"])
            self.assertEqual(before, self.call("room_persona"))
            self.assertFalse(self.host.receiver.messages)
            self.change(before["revision"], "save", text=preview["text"])
            with self.assertRaisesRegex(ValueError, "变化"):
                self.call("preview_room_persona", revision=before["revision"])
            write.assert_called_once()

    def test_preview_needs_this_groups_history_before_it_calls_any_model(self):
        with self.assertRaisesRegex(ValueError, "没有.*发言"):
            self.call("preview_room_persona", revision=self.call("room_persona")["revision"])
        self.host.save({"members.history_enabled": False})
        with self.assertRaisesRegex(ValueError, "记录"):
            self.call("preview_room_persona", revision=0)
        self.assertFalse(self.host.target.inputs)

    def test_versions_keep_previous_text_and_relationships_across_restarts(self):
        creator = self.call("person", op="bind", wxid=fixture.OWNER, name="小松")["id"]
        friend = self.call("person", op="bind", wxid=fixture.FRIEND, name="小枣")["id"]
        self.call("person", op="creator", id=creator)
        self.call("person", op="friend", id=friend)
        initial = self.call("room_persona")
        self.assertEqual((initial["version"], initial["versions"]), (0, []))
        self.assertEqual((initial["creator"], initial["friend"]), ("小松", "小枣"))
        with self.m.runtime.knowledge(ROOM) as kb:
            kb.members.save_persona(ROOM, {"text": "这群常聊收音机。", "topics": ["收音机"]})
        previous = self.call("room_persona")
        with self.assertRaisesRegex(ValueError, "变化"):
            self.change(initial["revision"], "save", text="覆盖新版本")
        self.change(previous["revision"], "save", text="这群习惯深夜聊天。")
        latest = self.call("room_persona")
        self.assertEqual([v["source"] for v in latest["versions"]], ["manual", "derived"])
        self.change(latest["revision"], "rollback")
        restored = self.call("room_persona")
        self.assertEqual(restored["versions"], latest["versions"])
        self.assertIn("这群常聊收音机。", restored["prompt"])
        self.assertNotIn("这群习惯深夜聊天。", restored["prompt"])
        self.assertEqual(restored["friend"], "小枣")
        self.change(restored["revision"], "rollback")
        base = self.call("room_persona")
        self.assertEqual((base["version"], base["supplement"]), (0, ""))
        self.assertIn("先听完，再回答。", base["prompt"])
        self.change(base["revision"], "activate", version=2)
        self.assertEqual(self.call("room_persona")["supplement"], "这群习惯深夜聊天。")
        self.assertEqual(self.call("room_persona", room=OTHER)["versions"], [])
        with self.assertRaises(ValueError):
            self.call("room_persona", room=OFF)
        with self.assertRaises(ValueError):
            self.call("change_room_persona", room=OTHER, op="activate", revision=0, version=2)
        self.assertNotIn("收音机", str(self.m.log.tail()))

    def test_running_chat_uses_the_selected_version_without_restarting(self):
        self.change(0, "save", text="这个群喜欢举生活中的例子。")
        self.host.start()
        first = self.call("room_persona")
        self.change(first["revision"], "save", text="这个群习惯先给结论。")
        for seq, expected, excluded in ((1, "习惯先给结论", "举生活中的例子"), (2, "举生活中的例子", "习惯先给结论")):
            if seq == 2:
                self.change(self.call("room_persona")["revision"], "rollback")
            self.host.receiver.receive(f"@A姐 {seq} 加五是多少？", sequence=seq)
            self.assertTrue(self.host.receiver.sent.wait(5))
            sent = json.dumps(self.host.target.inputs[-1], ensure_ascii=False)
            self.assertIn(expected, sent)
            self.assertNotIn(excluded, sent)
        self.assertEqual(self.host.receiver.starts, 1)

    def test_unreadable_version_cannot_replace_the_current_one(self):
        with self.m.runtime.knowledge(ROOM) as kb:
            kb.members.save_persona(ROOM, {"text": "旧版"})
            kb.members.save_persona(ROOM, {"text": "保留的版本"})
            with kb.database.transaction() as db:
                db.execute("UPDATE persona_versions SET supplement='{' WHERE version=1")
        before = self.call("room_persona")
        with self.assertRaisesRegex(ValueError, "不可用"):
            self.change(before["revision"], "rollback")
        self.assertEqual(self.call("room_persona"), before)

    def test_evidence_corrections_and_withdrawal_use_live_store_and_protect_old_context(self):
        quote = "家里那盆兰花已经开花了。"
        with self.m.runtime.knowledge(ROOM) as kb:
            kb.members.record(Message(quote, ROOM, sender_id=fixture.FRIEND, is_group=True, session_id="test", sequence=1))
            source, = kb.members.recent_rows(ROOM)
            owner = kb.entity(ROOM, "小枣", pinned=True)
            with kb.database.transaction():
                ident = kb.put(ROOM, owner["id"], "植物", "本人陈述", "养兰花", sources=[source])
        item, = self.call("memories")["items"]
        detail = self.call("memory_detail", id=ident, revision=item["revision"])
        self.assertEqual([(s["message_id"], s["text"]) for s in detail["sources"]], [(source["id"], quote)])
        self.assertFalse(detail["edits"])
        for action in ("memory_detail", "edit_memory", "forget_memory", "restore_memory"):
            with self.assertRaises(ValueError):
                self.call(action, room=OTHER, id=ident, content="跨群覆盖")
        self.call("edit_memory", id=ident, revision=item["revision"], content="养蝴蝶兰")
        with self.assertRaisesRegex(ValueError, "更新"):
            self.call("forget_memory", id=ident, revision=item["revision"])
        update, = self.call("memory_detail", id=ident)["edits"]
        self.assertEqual((update["action"], update["previous"], update["replacement"]), ("correct", "养兰花", "养蝴蝶兰"))
        self.call("edit_memory", id=ident, content=update["previous"])
        self.call("forget_memory", id=ident)
        self.assertFalse(self.call("memories")["items"])
        hidden, = self.call("memories", forgotten=True)["items"]
        with self.m.runtime.knowledge(ROOM) as kb:
            self.assertFalse(kb.search(ROOM, "兰花"))
            kb.members.reset_context(ROOM)
        self.call("restore_memory", id=ident, revision=hidden["revision"])
        with self.m.runtime.knowledge(ROOM) as kb:
            self.assertEqual(kb.search(ROOM, "兰花")[0]["content"], "养兰花")
        after = self.call("memory_detail", id=ident)
        self.assertEqual([e["action"] for e in after["edits"]], ["correct", "forget", "correct", "correct"])
        self.assertEqual(after["sources"][0]["text"], "")
        self.assertNotIn(quote, str(self.m.log.tail()))
        self.assertNotIn("蝴蝶兰", str(self.m.log.tail()))

    def test_manual_unknown_and_missing_sources_are_distinct(self):
        with self.m.runtime.knowledge(ROOM) as kb:
            owner = kb.entity(ROOM, "小枣", pinned=True)
            manual = kb.add_memory(ROOM, owner["id"], "手工", "人工确认", "手工记忆", LOCAL_EDITOR)
            with kb.database.transaction():
                unknown = kb.put(ROOM, owner["id"], "导入", "本人陈述", "旧记忆", origin="unverified-secret")
                missing = kb.put(ROOM, owner["id"], "缺失", "本人陈述", "缺失来源")
        self.assertEqual(self.call("memory_detail", id=manual)["sources"][0]["kind"], "人工添加")
        details = self.call("memory_detail", id=unknown)
        self.assertEqual(details["sources"][0]["kind"], "来源未知")
        self.assertNotIn("unverified-secret", str(details))
        self.assertEqual(self.call("memory_detail", id=missing)["sources"], [])
        with closing(MemberStore(self.m.store.path, "wxid_different_robot")) as members:
            members.initialize()
            other = KnowledgeStore(members)
            other.initialize()
            owner = other.entity(ROOM, "其他账号", pinned=True)
            foreign = other.add_memory(ROOM, owner["id"], "其他", "人工确认", "仅限其他账号", LOCAL_EDITOR)
        self.assertEqual(self.call("memories", query="仅限其他账号")["items"], [])
        with self.assertRaises(ValueError):
            self.call("memory_detail", id=foreign)

    def test_message_number_reused_after_clear_is_not_evidence_for_old_memory(self):
        with self.m.runtime.knowledge(ROOM) as kb:
            kb.members.record(Message("平时喜欢喝茶", ROOM, sender_id=fixture.FRIEND, is_group=True,
                                      session_id="test", sequence=1))
            original, = kb.members.recent_rows(ROOM)
            person = kb.entity(ROOM, "小枣", pinned=True)
            group = kb.group_entity(ROOM)
            with kb.database.transaction():
                ident = kb.put(ROOM, person["id"], "饮品", "本人陈述", "喝茶", sources=[original])
                group_id = kb.put(ROOM, group["id"], "饮品", "本人陈述", "喝茶", sources=[original])
            # 旧库清空记录时没有保留编号上界，模拟已有的复用数据。
            with kb.database.transaction() as db:
                db.execute("DELETE FROM messages WHERE id=?", (original["id"],))
            kb.members.record(Message("新用户的消息", ROOM, sender_id=fixture.OWNER, is_group=True,
                                      session_id="test", sequence=2))
            replacement, = kb.members.recent_rows(ROOM)
            self.assertEqual(original["id"], replacement["id"])
            for sequence, text in enumerate(("习惯喝茶", "茶是我最喜欢的饮品"), 3):
                kb.members.record(Message(text, ROOM, sender_id=fixture.FRIEND, is_group=True,
                                          session_id="test", sequence=sequence))
            with kb.database.transaction():
                kb.put(ROOM, group["id"], "饮品", "本人陈述", "喝茶", sources=kb.members.recent_rows(ROOM, limit=2))
            self.assertEqual(kb.admin_item(ROOM, group_id)["status"], "candidate")
            self.assertFalse(original_rows(kb, ROOM, ident))
            question = Message("我喜欢喝什么？", ROOM, sender_id=fixture.FRIEND, is_group=True,
                               session_id="test", sequence=5)
            kb.members.record(question)
            snapshot = kb.members.conversation_snapshot(question)
            entry, = kb.conversation_profile(ROOM, person["id"], snapshot)
            self.assertEqual(entry["root_ids"], [])
            listing = MaintenanceService(kb).execute(f"记忆 来源 {ident}", LOCAL_EDITOR, current_room=ROOM)
            self.assertIn("原话不可核对", listing)
            self.assertIn(f"#{original['id']}", listing)
            for speaker, stamp in ((original["sender_id"], "2021-01-01T12:00:00Z"),
                                   (fixture.OWNER, original["received_at"])):
                with kb.database.transaction() as db:
                    db.execute("UPDATE messages SET sender_id=?, received_at=? WHERE id=?",
                               (speaker, stamp, original["id"]))
                self.assertFalse(kb.item_sources(ident)[0]["matched"])
        source, = self.call("memory_detail", id=ident)["sources"]
        self.assertEqual((source["text"], source["speaker"]), ("", ""))

    def record(self, kb, seq, room=ROOM):
        msg = Message(f"第 {seq} 条消息", room, sender_id=fixture.FRIEND, is_group=True,
                      session_id="clear-test", sequence=seq)
        self.assertTrue(kb.members.record(msg))
        return kb.members.message_id(msg)

    def test_clear_and_reset_keep_new_messages_ahead_of_history_and_learning(self):
        with self.m.runtime.knowledge(ROOM) as kb:
            retained = self.record(kb, 1, OTHER)
            cleared = self.record(kb, 2)
            kb.learning.commit(kb.learning.snapshot(ROOM), cursor=cleared)
            self.assertEqual(kb.members.clear(ROOM), 1)
            kb.members.reset_context(ROOM)
        with self.m.runtime.knowledge(ROOM) as kb:
            next_room = self.record(kb, 3, OTHER)
            self.assertGreater(next_room, cleared)
            self.assertEqual([r["id"] for r in kb.members.recent_rows(OTHER, context=True)], [retained, next_room])
            current = self.record(kb, 4)
            self.assertGreater(current, next_room)
            self.assertEqual([r["id"] for r in kb.learning.batch(ROOM)], [current])
            self.assertFalse(kb.members.record(Message("第 4 条消息", ROOM, sender_id=fixture.FRIEND,
                                                      is_group=True, session_id="clear-test", sequence=4)))
            self.assertEqual(len(kb.learning.batch(ROOM)), 1)

    def test_daily_clear_and_legacy_learning_cursor_do_not_reuse_message_numbers(self):
        with self.m.runtime.knowledge(ROOM) as kb:
            kb.learning.commit(kb.learning.snapshot(ROOM), cursor=902)
        with self.m.runtime.knowledge(ROOM) as kb:
            now = datetime(2026, 12, 22, 15, 59, tzinfo=timezone.utc)
            kb.members.now = lambda: now
            kb.members.daily_clear = True
            first = self.record(kb, 1)
            self.assertGreater(first, 902)
            now += timedelta(minutes=2)
            self.assertTrue(kb.members.rollover())
            self.assertFalse(kb.members.recent_rows(ROOM))
            second = self.record(kb, 2)
            self.assertGreater(second, first)
            self.assertEqual([r["id"] for r in kb.learning.batch(ROOM)], [second])

    def test_all_edits_are_reachable_in_newest_first_order(self):
        with self.m.runtime.knowledge(ROOM) as kb:
            person = kb.entity(ROOM, "小枣", pinned=True)
            ident = kb.add_memory(ROOM, person["id"], "花色", "人工确认", "花色 0", LOCAL_EDITOR)
            for i in range(1, 13):
                kb.edit(ROOM, ident, LOCAL_EDITOR, content=f"花色 {i}")
        first = self.call("memory_detail", id=ident)
        second = self.call("memory_detail", id=ident, page=2)
        self.assertTrue(first["more"])
        self.assertFalse(second["more"])
        self.assertEqual([e["replacement"] for e in first["edits"] + second["edits"]],
                         [f"花色 {i}" for i in range(12, -1, -1)])
