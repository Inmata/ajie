"""管理台与群命令共用固定语音设置，使用临时实例和合成成员。"""
from types import SimpleNamespace
import unittest

import test_ajie_management as fixture
from plugins.voice_reply.voice import REPLY_FEATURE, VoiceReply


ROOM = fixture.ROOM
OTHER = "765432@chatroom"
FRIEND = fixture.FRIEND


class MemberVoiceTests(unittest.TestCase):
    def setUp(self):
        self.host = fixture.ManagementTest()
        self.addCleanup(self.host.doCleanups)
        self.host.setUp()
        self.host.save({"wechat.account": fixture.BOT, "wechat.owner": fixture.OWNER,
                        "members.history_enabled": True},
                       groups=[*fixture.GROUPS, {"id": OTHER, "enabled": True}])
        self.api = self.host.api
        self.entry = self.bind(ROOM, FRIEND, "小满")
        self.plugin("voice_reply", "enable")

    def bind(self, room, wxid, name):
        result = self.api(dict(action="person", op="bind", room=room, wxid=wxid, name=name))
        return dict(room=room, id=result["id"], wxid=wxid)

    def plugin(self, name, op, **kwargs):
        self.api(dict(action="plugin", name=name, op=op, revision=self.host.m.store.load()["revision"], **kwargs))

    def change(self, enabled, **kwargs):
        return self.api({**self.entry, "action": "change_member_voice", "enabled": enabled, **kwargs})

    def enabled(self, room=ROOM):
        rows = self.api(dict(action="people", room=room, query="小满"))["items"]
        return rows[0]["fixed_voice"]

    def test_commands_and_panel_share_current_room_and_do_not_edit_preferences(self):
        self.bind(OTHER, FRIEND, "小满")
        second = self.bind(ROOM, "wxid_second", "小舟")
        with self.host.m.runtime.knowledge(ROOM) as knowledge:
            knowledge.members.room_state.put(ROOM, "reply_preference", {FRIEND: "text"})
        self.assertEqual({"fixed_voice": True}, self.change(True))
        self.assertTrue(self.enabled())
        self.assertFalse(self.enabled(OTHER))
        self.change(True, **second)
        voice = VoiceReply()
        self.addCleanup(voice.close)
        with self.host.m.runtime.knowledge(ROOM) as knowledge:
            members = knowledge.members
            responses = []
            ctx = SimpleNamespace(members=members, room_state=members.room_state,
                                  reply=lambda _, text: responses.append(text))
            msg = SimpleNamespace(chat_id=ROOM, sender_id=FRIEND, data={})
            self.assertTrue(voice.fixed(msg, ctx.room_state))
            voice.reply_command(msg, ctx, "小满 关闭")
            self.assertIn("只有管理员", responses[-1])
            msg.sender_id = fixture.OWNER
            voice.reply_command(msg, ctx, "")
            self.assertIn("小满", responses[-1])
            voice.reply_command(msg, ctx, "小满 关闭")
            self.assertEqual({"wxid_second": True}, ctx.room_state.get(ROOM, REPLY_FEATURE))
        self.assertFalse(self.enabled())
        self.change(False, **second)
        with self.host.m.runtime.knowledge(ROOM) as knowledge:
            state = knowledge.members.room_state
            self.assertIsNone(state.get(ROOM, REPLY_FEATURE))
            self.assertEqual({FRIEND: "text"}, state.get(ROOM, "reply_preference"))

    def test_rejects_wrong_group_stale_or_unbound_person_and_non_boolean(self):
        for changes in ({"room": OTHER}, {"room": fixture.OFF}, {"id": True}, {"wxid": "wxid_wrong"},
                        {"wxid": ""}, {"enabled": 1}, {"enabled": "false"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.change(**{"enabled": True, **changes})
        self.assertFalse(self.enabled())
        self.api(dict(action="person", op="unbind", room=ROOM, id=self.entry["id"]))
        with self.assertRaisesRegex(ValueError, "绑定"):
            self.change(True)

    def test_disabled_plugin_and_both_room_scopes_block_changes(self):
        self.plugin("voice_reply", "disable")
        with self.assertRaisesRegex(ValueError, "语音回答"):
            self.change(True)
        self.plugin("voice_reply", "enable")
        for plugin in ("voice_reply", "mention_chat"):
            with self.subTest(plugin=plugin):
                self.plugin(plugin, "save", exclude_rooms=[ROOM])
                with self.assertRaisesRegex(ValueError, "适用群聊"):
                    self.change(True)
                self.plugin(plugin, "save", exclude_rooms=[])
        self.assertFalse(self.enabled())
        self.change(True)
        self.assertTrue(self.enabled())
