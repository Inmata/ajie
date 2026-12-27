"""用独立实例验证跨天清理和群内关系变更。"""
from contextlib import closing
from datetime import datetime, timezone
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ajie.community import people, person
from ajie.settings import Settings
from wxbot_framework.app.bootstrap import open_knowledge
from wxbot_framework.authorization import LOCAL_EDITOR
from wxbot_framework.conversation.context_tools import build_default_tools, prefetch_mention_context
from wxbot_framework.conversation.members import MemberError, MemberStore
from wxbot_framework.memory.persona import collect_messages
from wxbot_framework.memory.receipts import eligible
from wxbot_framework.sdk import Message


ROOM, OTHER = "101@chatroom", "102@chatroom"
BOT, USER = "wxid_test_bot", "wxid_test_member"


class HistoryRelationships(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = Settings(directory.name)
        self.config = self.settings.apply(self.settings.load()["revision"],
            {"wechat.account": BOT, "members.history_enabled": True, "members.daily_clear": True},
            [{"id": room, "enabled": True} for room in (ROOM, OTHER)])

    def record_previous_day(self):
        then = datetime(2025, 1, 1, 6, tzinfo=timezone.utc)
        with closing(MemberStore(self.settings.path, BOT, now=lambda: then)) as members:
            members.initialize()
            for n, room in enumerate((ROOM, OTHER), 1):
                self.assertTrue(members.record(Message("昨日记录", room, sender_id=USER, is_group=True,
                                                       session_id="fixture", sequence=n)))

    def test_disabled_history_preserves_both_rooms_even_with_old_daily_setting(self):
        self.record_previous_day()
        saved = self.settings.apply(self.config["revision"], {"members.history_enabled": False})
        self.assertFalse(saved["daily_clear"])
        saved = self.settings.save({**saved, "daily_clear": True})
        members, _ = open_knowledge(saved, self.settings.path.parent, seed=False)
        with closing(members):
            self.assertEqual([row[0] for row in members.connection().execute(
                "SELECT room FROM messages ORDER BY id")], [ROOM, OTHER])
            self.assertFalse(members.record(Message("新记录", ROOM, sender_id=USER, is_group=True,
                                                    session_id="fixture", sequence=3)))

    def test_daily_clear_only_removes_enabled_room_when_history_is_on(self):
        self.record_previous_day()
        self.settings.apply(self.config["revision"], {},
                            [{"id": ROOM, "enabled": True}, {"id": OTHER, "enabled": False}])
        with closing(MemberStore(self.settings.path, BOT)) as members:
            members.initialize()
            self.assertEqual([row[0] for row in members.connection().execute("SELECT room FROM messages")], [OTHER])

    def test_unbind_and_quarantine_retire_creator_only_in_that_room(self):
        members, knowledge = open_knowledge(self.config, self.settings.path.parent, seed=False)
        with closing(members):
            for room in (OTHER, ROOM):
                ident = person(knowledge, room, "bind", name="小松", wxid=USER)["id"]
                person(knowledge, room, "creator", id=ident)
            previous = members.personality(ROOM)
            person(knowledge, ROOM, "unbind", id=ident)
            person(knowledge, ROOM, "bind", name="小松", wxid=USER)
            self.assertIsNone(members.personality(ROOM).creator)
            self.assertGreater(members.personality(ROOM).revision, previous.revision)
            person(knowledge, ROOM, "creator", id=ident)
            knowledge.quarantine_person(ROOM, ident, LOCAL_EDITOR)
            knowledge.restore_person(ROOM, ident, LOCAL_EDITOR)
            self.assertIsNone(members.personality(ROOM).creator)
            self.assertEqual(members.personality(OTHER).creator.wxid, USER)

    def test_robot_cannot_replace_creator_or_become_friend(self):
        members, knowledge = open_knowledge(self.config, self.settings.path.parent, seed=False)
        with closing(members):
            creator = person(knowledge, ROOM, "bind", name="小松", wxid=USER)["id"]
            robot = person(knowledge, ROOM, "bind", name="本号", wxid=BOT)["id"]
            person(knowledge, ROOM, "creator", id=creator)
            before = members.personality(ROOM)
            for op in ("creator", "friend"):
                with self.subTest(op=op), self.assertRaises(MemberError):
                    person(knowledge, ROOM, op, id=robot)
                self.assertEqual(members.personality(ROOM), before)

    def test_quarantine_excludes_bound_profile_and_restores_original_directory(self):
        members, knowledge = open_knowledge(self.config, self.settings.path.parent, seed=False)
        with closing(members):
            ident = person(knowledge, ROOM, "bind", name="小松", wxid=USER)["id"]
            person(knowledge, ROOM, "alias", id=ident, alias="+松子")
            person(knowledge, OTHER, "bind", name="同号另一人", wxid=USER)
            original = members.register("松树", ROOM, USER)
            self.assertTrue(members.record(Message("短句示例", ROOM, sender_id=USER, is_group=True,
                                                    session_id="sample", sequence=1)))
            knowledge.learning.save_style(ROOM, knowledge.member_entity(ROOM, USER), knowledge.learning.batch(ROOM),
                                          generation=knowledge.learning.generation(ROOM), description="习惯短句")
            item = knowledge.add_memory(ROOM, ident, "乐器", "人工确认", "喜欢吉他", LOCAL_EDITOR)
            knowledge.quarantine_person(ROOM, ident, LOCAL_EDITOR)
            self.assertIsNone(members.find_by_wxid(USER, ROOM))
            self.assertEqual(members.find_by_wxid(USER, OTHER).name, "同号另一人")
            self.assertEqual(knowledge.admin_item(ROOM, item)["content"], "喜欢吉他")

        members, knowledge = open_knowledge(self.config, self.settings.path.parent, seed=False)
        with closing(members):
            msg = Message("我是谁", ROOM, sender_id=USER, is_group=True, session_id="fixture", sequence=1)
            self.assertTrue(members.record(msg))
            self.assertEqual(people(knowledge, ROOM)["items"], [])
            self.assertEqual(members.list_members(ROOM), [])
            self.assertEqual(knowledge.conversation_people(ROOM), [])
            self.assertFalse(knowledge.conversation_people(ROOM, for_search=True)[0]["registered"])
            self.assertEqual(eligible(knowledge, ROOM, knowledge.learning.batch(ROOM)), [])
            self.assertEqual(collect_messages(members, ROOM), [])
            for name in ("小松", "松子", "松树"):
                with self.subTest(name=name), self.assertRaises(MemberError):
                    members.resolve(name, ROOM)
            self.assertEqual(members.conversation_snapshot(msg).participants, ())
            self.assertNotEqual(members.today_group_snapshot(ROOM).messages[0]["speaker_name"], original.name)
            tools = build_default_tools(knowledge)
            context = prefetch_mention_context(tools, ROOM, USER, "松子喜欢吉他吗")
            self.assertFalse(context.speaker_profile["bound"])
            self.assertEqual(context.speaker_profile["aliases"], [])
            self.assertEqual((context.knowledge, context.people, context.style), ([], [], None))
            for wxid, name in ((USER, "小松"), (USER, "新人物"), ("wxid_new", "松子")):
                with self.subTest(wxid=wxid, name=name), self.assertRaisesRegex(MemberError, "隔离"):
                    person(knowledge, ROOM, "bind", wxid=wxid, name=name)
            with self.assertRaisesRegex(MemberError, "隔离"):
                members.register("改称呼", ROOM, USER)
            self.assertEqual(knowledge.entity(ROOM, "小松", pinned=True)["status"], "quarantined")
            self.assertEqual(people(knowledge, ROOM)["items"], [])
            knowledge.restore_person(ROOM, ident, LOCAL_EDITOR)
            self.assertEqual(members.resolve("松子", ROOM), original)
            self.assertEqual(len(eligible(knowledge, ROOM, knowledge.learning.batch(ROOM))), 2)
            self.assertEqual(len(collect_messages(members, ROOM)), 2)
            restored = prefetch_mention_context(tools, ROOM, USER, "松子喜欢吉他吗")
            self.assertEqual(restored.speaker_profile["name"], "小松")
            self.assertEqual(restored.knowledge[0]["id"], item)
            self.assertEqual(restored.style["description"], "习惯短句")

    def test_group_memory_cannot_be_bound_or_renamed_into_a_person(self):
        members, knowledge = open_knowledge(self.config, self.settings.path.parent, seed=False)
        with closing(members):
            group = knowledge.group_entity(ROOM)
            item = knowledge.add_memory(ROOM, group["id"], "活动", "人工确认", "本群每周五有活动", LOCAL_EDITOR)
            for name in ("本群", "本\u200b群", f"#{group['id']}"):
                with self.subTest(name=name), self.assertRaises(MemberError):
                    person(knowledge, ROOM, "bind", wxid=USER, name=name)
            self.assertEqual(people(knowledge, ROOM)["items"], [])
            self.assertEqual(members.room_member_directory(ROOM), [])
            with self.assertRaisesRegex(MemberError, "本群"):
                members.register("本群", ROOM, USER)
            ident = person(knowledge, ROOM, "bind", name="小松", wxid=USER)["id"]
            with self.assertRaisesRegex(MemberError, "已关联"):
                person(knowledge, ROOM, "bind", name="重复绑定", wxid=USER)
            self.assertEqual([p["id"] for p in people(knowledge, ROOM)["items"]], [ident])
            for op, changes in (("alias", {"alias": "+本群"}), ("rename", {"name": "本群"})):
                with self.subTest(op=op), self.assertRaisesRegex(MemberError, "本群"):
                    person(knowledge, ROOM, op, id=ident, **changes)
            self.assertEqual(knowledge.find_entity(ROOM, "本群"), group)
            self.assertEqual(knowledge.member_entity(ROOM, USER)["id"], ident)
            self.assertEqual(knowledge.search(ROOM, "", entity_id=ident), [])
            self.assertEqual(knowledge.search(ROOM, "", entity_id=group["id"])[0]["id"], item)

    def test_group_aliases_are_editable_and_never_hide_a_person(self):
        members, knowledge = open_knowledge(self.config, self.settings.path.parent, seed=False)
        with closing(members):
            group = knowledge.group_entity(ROOM)["id"]
            member = person(knowledge, ROOM, "bind", name="小沫", wxid=USER)["id"]
            knowledge.change_identity(ROOM, group, LOCAL_EDITOR, alias="读书社")
            self.assertEqual(knowledge.find_entity(ROOM, "读书社")["id"], group)
            with self.assertRaises(MemberError):
                knowledge.change_identity(ROOM, group, LOCAL_EDITOR, alias="小沫")
            with self.assertRaises(MemberError):
                knowledge.change_identity(ROOM, member, LOCAL_EDITOR, alias="读书社")
            self.assertEqual(knowledge.find_entity(ROOM, "小沫")["id"], member)
            knowledge.change_identity(ROOM, group, LOCAL_EDITOR, alias="读书社", remove=True)
            self.assertFalse(knowledge.group_aliases(ROOM))

    def test_old_unbound_creator_is_retired_before_relink(self):
        members, knowledge = open_knowledge(self.config, self.settings.path.parent, seed=False)
        with closing(members):
            ident = person(knowledge, ROOM, "bind", name="小松", wxid=USER)["id"]
            friend = person(knowledge, ROOM, "bind", name="小枣", wxid="wxid_friend")["id"]
            person(knowledge, ROOM, "creator", id=ident)
            person(knowledge, ROOM, "friend", id=friend)
            previous = members.room_state.get(ROOM, "creator")
            person(knowledge, ROOM, "unbind", id=ident)
            # 模拟旧版只解除人物绑定，仍留有原关系的数据库。
            members.room_state.put(ROOM, "creator", previous)
            revision = members.personality(ROOM).revision
            other = person(knowledge, OTHER, "bind", name="小松", wxid=USER)["id"]
            person(knowledge, OTHER, "creator", id=other)
            valid = members.personality(OTHER)

        members, knowledge = open_knowledge(self.config, self.settings.path.parent, seed=False)
        with closing(members):
            self.assertIsNone(members.room_state.get(ROOM, "creator"))
            person(knowledge, ROOM, "bind", name="小松", wxid=USER)
            state = members.personality(ROOM)
            self.assertIsNone(state.creator)
            self.assertGreater(state.revision, revision)
            self.assertEqual(state.close_friend.entity_id, friend)
            self.assertEqual(members.personality(OTHER), valid)

    def test_group_alias_respects_configured_member_and_self_registered_names(self):
        self.config["groups"][ROOM] = [{"key": "configured", "name": "小枝", "wxid": USER,
                                        "display_name": "小树枝", "aliases": ["小叶"]}]
        config = self.settings.save(self.config)
        members, knowledge = open_knowledge(config, self.settings.path.parent, seed=False)
        with closing(members):
            group = knowledge.group_entity(ROOM)["id"]
            members.register("小石", ROOM, "wxid_rock")
            for name in ("小枝", "小树枝", "小叶", "小石"):
                with self.subTest(name=name), self.assertRaisesRegex(MemberError, "成员"):
                    knowledge.change_identity(ROOM, group, LOCAL_EDITOR, alias=name)
            self.assertEqual(members.resolve("小叶", ROOM).wxid, USER)
            knowledge.change_identity(ROOM, group, LOCAL_EDITOR, alias="读书社")
            with self.assertRaisesRegex(MemberError, "群别名"):
                members.register("读书社", ROOM, "wxid_rock")
            self.assertEqual(members.resolve("小石", ROOM).wxid, "wxid_rock")
            members.register("读书社", OTHER, USER)
            self.assertEqual(members.resolve("读书社", OTHER).wxid, USER)
            self.assertEqual(knowledge.find_entity(ROOM, "读书社")["id"], group)

    def test_seed_keeps_group_aliases_and_imports_unrelated_material(self):
        members, knowledge = open_knowledge(self.config, self.settings.path.parent, seed=False)
        with closing(members):
            group = knowledge.group_entity(ROOM)["id"]
            knowledge.change_identity(ROOM, group, LOCAL_EDITOR, alias="读书社")
            knowledge.change_identity(ROOM, group, LOCAL_EDITOR, alias="读书会")
        seed = self.settings.path.parent / "seed.json"
        seed.write_text(json.dumps({"groups": {ROOM: [
            {"name": "小松", "aliases": ["读书社", "松子"],
             "memories": [{"key": "乐器", "content": "弹吉他"}]},
            {"name": "读书会", "memories": [{"key": "个人资料", "content": "爱跑步"}]},
            {"name": "本群", "memories": [{"key": "群规", "content": "周五共读"}]},
        ]}}), encoding="utf-8")
        self.config["memory"]["seed_file"] = seed.name
        config = self.settings.save(self.config)
        members, knowledge = open_knowledge(config, self.settings.path.parent)
        with closing(members):
            for alias in ("读书社", "读书会"):
                self.assertEqual(knowledge.find_entity(ROOM, alias)["id"], group)
                self.assertIsNone(knowledge.resolve_person(ROOM, alias))
            member = knowledge.find_person(ROOM, "松子")
            self.assertEqual(member["name"], "小松")
            self.assertEqual(knowledge.search(ROOM, "", entity_id=member["id"])[0]["content"], "弹吉他")
            self.assertEqual([row["content"] for row in knowledge.search(ROOM, "", entity_id=group)], ["周五共读"])

    def test_failed_seed_import_closes_the_connection(self):
        seed = self.settings.path.parent / "seed.json"
        seed.write_text("{}", encoding="utf-8")
        self.config["memory"]["seed_file"] = seed.name
        members = MemberStore.from_config(self.config, self.settings.path.parent)
        self.addCleanup(members.close)
        with patch.object(MemberStore, "from_config", return_value=members):
            with self.assertRaisesRegex(MemberError, "知识种子"):
                open_knowledge(self.config, self.settings.path.parent)
        self.assertTrue(members.database.closed)
