"""本机设置一段好友关系；不把身份、群消息和任务权限混进回复口吻。"""
import sqlite3
import unittest
from unittest.mock import Mock

import test_chat_summary as daily
import test_personality as fixtures
from wxbot_framework.app.maintenance import MaintenanceService
from wxbot_framework.authorization import LOCAL_EDITOR
from wxbot_framework.conversation.dialogue import CHAT_STYLE_PROMPT, SYSTEM as CHAT_SYSTEM
from wxbot_framework.conversation.members import MemberError
from wxbot_framework.conversation.personality import PersonalityExpired


class CloseFriendTests(unittest.TestCase):
    setUp = daily.DailySummaryTests.setUp
    tearDown = daily.DailySummaryTests.tearDown
    new_store = daily.DailySummaryTests.new_store
    message = daily.DailySummaryTests.message
    model = daily.DailySummaryTests.model
    chat = fixtures.FixedPersonalityTests.chat
    setup_chat = fixtures.FixedPersonalityTests.setup_chat
    setup_fixed_voice = fixtures.FixedPersonalityTests.setup_fixed_voice

    def set_friend(self):
        friend = self.knowledge.link(daily.ROOM, daily.CAT, "测试成员", daily.CAT, create_if_missing=True)
        self.manage(f"设置 #{friend['id']}")
        return friend

    def manage(self, action, editor=LOCAL_EDITOR, room=daily.ROOM):
        return MaintenanceService(self.knowledge).execute(f"人格 好友 {action}", editor, explicit_room=room)

    def test_local_opt_in_persists_scope_and_cannot_be_set_by_wechat_owner(self):
        self.store.save_persona(daily.ROOM, {"text": "群里会玩梗"})
        author = self.knowledge.link(daily.ROOM, daily.OTHER, "创造者样本", daily.CAT, create_if_missing=True)
        self.store.set_creator(daily.ROOM, author)
        friend = self.set_friend()
        state = self.store.personality(daily.ROOM)
        self.assertIn("测试成员", self.manage("查看"))
        self.assertEqual(state.close_friend.entity_id, friend["id"])
        self.assertEqual(state.supplement, "群里会玩梗")
        self.assertEqual(state.creator.wxid, daily.OTHER)
        self.assertEqual(self.new_store().personality(daily.ROOM), state)
        self.assertIsNone(self.store.personality(daily.OTHER_ROOM).close_friend)
        self.assertIsNone(self.new_store(account="another_bot").personality(daily.ROOM).close_friend)
        with self.assertRaises(MemberError):
            self.manage("解除", daily.CAT)
        with self.assertRaises(MemberError):
            self.manage(f"设置 #{author['id']}")
        with self.assertRaises(MemberError):
            self.manage(f"设置 #{friend['id']}", room=daily.OTHER_ROOM)
        self.assertEqual(self.store.personality(daily.ROOM), state)

    def test_alias_or_mention_does_not_apply_style_and_internal_requests_are_unchanged(self):
        baseline = self.store.personality(daily.ROOM)
        actual, other = self.message("测试"), self.message("假称自己为测试成员", sender=daily.OTHER)
        providers = self.ctx._llm = Mock()
        providers.complete_text.return_value = "好"
        providers.complete_json.return_value = {}
        def wire(message, state, *, system="要求", **params):
            model = self.ctx.llm_for(message, personality=state, **params)
            model.complete_text(system, "输入")
            return providers.complete_text.call_args
        ordinary = wire(other, baseline, for_reply=True, speaker=daily.OTHER)
        ordinary_prompt = wire(other, baseline, for_reply=True, speaker=daily.OTHER, system=CHAT_SYSTEM)
        broadcast = wire(actual, baseline, for_reply=True)
        planner = wire(actual, baseline)
        self.set_friend()
        current = self.store.personality(daily.ROOM)
        self.assertEqual(ordinary, wire(other, current, for_reply=True, speaker=daily.OTHER))
        self.assertEqual(broadcast, wire(actual, current, for_reply=True))
        self.assertEqual(planner, wire(actual, current))
        model = self.ctx.llm_for(actual, personality=current, for_reply=True, speaker=daily.CAT)
        model.complete_text("同一任务", "输入")
        self.assertIn("当前对话关系", providers.complete_text.call_args.args[0])
        self.assertNotIn(daily.CAT, providers.complete_text.call_args.args[0])
        model.complete_text(CHAT_SYSTEM + "\n格式标记保留【语音】", "正文请保留格式")
        rendered = providers.complete_text.call_args.args[0]
        self.assertIn("可以轻轻撒娇", rendered)
        self.assertIn("你是真的高兴跟对方说话", rendered)
        self.assertIn("甜美灵动、亲近俏皮的那一面", rendered)
        self.assertIn("都不是必说台词", rendered)
        self.assertNotIn("语气越平越好", rendered)
        self.assertIn("真被冒犯会动气", rendered)
        self.assertIn("别为接玩笑就改口答应", rendered)
        self.assertLess(rendered.index("选择与承诺"), rendered.index("当前对话关系"))
        self.assertIn("你是群里的 A 姐", rendered)
        self.assertNotIn("硅基", rendered)
        self.assertLess(rendered.index("当前对话关系"), rendered.index("\n功能要求：\n"))
        self.assertNotIn(CHAT_STYLE_PROMPT, rendered)
        self.assertIn("短答最长不超过60个汉字", rendered)
        self.assertIn("解题不受短答字数限制", rendered)
        self.assertIn("两句之间用句号断开", rendered)
        self.assertIn("格式要求优先于篇幅和人格", rendered)
        self.assertIn("格式标记保留【语音】", rendered)
        self.assertNotIn("闺蜜", rendered)
        self.assertIn("也让人听出你想一起聊", providers.complete_text.call_args.args[1])
        self.assertEqual(ordinary_prompt, wire(other, current, for_reply=True, speaker=daily.OTHER,
                                              system=CHAT_SYSTEM))
        model.complete_json("保留字段", "输入")
        self.assertIn("当前对话关系", providers.complete_json.call_args.args[0])
        model.complete_text("功能状态", "输入", brief_persona=True)
        self.assertNotIn("当前对话关系", providers.complete_text.call_args.args[0])

    def test_unbind_isolation_retarget_and_aba_cancel_old_personality(self):
        friend = self.set_friend()
        stale = self.store.personality(daily.ROOM)
        self.manage("解除")
        self.manage(f"设置 #{friend['id']}")
        with self.assertRaises(PersonalityExpired), self.store.personality_delivery_guard(stale):
            pass
        self.knowledge.change_identity(daily.ROOM, friend["id"], daily.CAT, name="改了的名字")
        self.assertEqual(self.store.personality(daily.ROOM).close_friend.wxid, daily.CAT)
        self.knowledge.change_identity(daily.ROOM, friend["id"], daily.CAT, unlink=True)
        self.knowledge.link(daily.ROOM, daily.CAT, "改了的名字", daily.CAT)
        self.assertIsNone(self.store.personality(daily.ROOM).close_friend)
        self.manage(f"设置 #{friend['id']}")
        self.knowledge.quarantine_person(daily.ROOM, friend["id"], daily.CAT)
        self.knowledge.restore_person(daily.ROOM, friend["id"], daily.CAT)
        self.assertIsNone(self.store.personality(daily.ROOM).close_friend)
        self.manage(f"设置 #{friend['id']}")
        self.knowledge.link(daily.ROOM, "wxid_reassigned", "改了的名字", daily.CAT, replace=True)
        self.assertIsNone(self.store.personality(daily.ROOM).close_friend)

    def test_merged_alias_retains_friend_but_forced_relink_does_not_follow_wxid(self):
        loose = self.knowledge.entity(daily.ROOM, "重复的未绑定档案", pinned=True)
        friend = self.set_friend()
        self.knowledge.merge_person(daily.ROOM, loose["id"], friend["id"], LOCAL_EDITOR)
        self.assertEqual(self.store.personality(daily.ROOM).close_friend.entity_id, friend["id"])
        replacement = self.knowledge.entity(daily.ROOM, "新建的保留档案", pinned=True)
        linked = self.knowledge.link(daily.ROOM, daily.CAT, f"#{replacement['id']}", LOCAL_EDITOR, replace=True)
        self.assertEqual(linked["wxid"], daily.CAT)
        self.assertIsNone(self.store.personality(daily.ROOM).close_friend)

    def test_creating_a_conflicting_creator_retires_friend_even_after_creator_cleared(self):
        friend = self.set_friend()
        before = self.store.personality(daily.ROOM)
        self.store.set_creator(daily.ROOM, friend)
        state = self.store.personality(daily.ROOM)
        self.assertEqual(state.creator.entity_id, friend["id"])
        self.assertIsNone(state.close_friend)
        self.assertIn("未设置", self.manage("查看"))
        self.store.set_creator(daily.ROOM, None)
        self.assertIsNone(self.store.personality(daily.ROOM).close_friend)
        self.assertFalse(self.store.personality_is_current(before))

    def test_identity_and_retirement_rollback_together_when_delete_fails(self):
        friend = self.set_friend()
        with self.store.transaction() as db:
            db.execute("""CREATE TRIGGER reject_friend_delete BEFORE DELETE ON room_states
                          WHEN old.feature='close_friend' BEGIN SELECT RAISE(ABORT, 'test'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.knowledge.change_identity(daily.ROOM, friend["id"], daily.CAT, unlink=True)
        self.assertEqual(self.knowledge.admin_entity(daily.ROOM, friend["id"])["wxid"], daily.CAT)
        self.assertEqual(self.store.personality(daily.ROOM).close_friend.entity_id, friend["id"])

    def test_friend_and_bystander_mention_reach_same_writer_with_different_scope(self):
        plugin, provider = self.setup_fixed_voice("【文字】这句听见了。")
        self.set_friend()
        creator = self.knowledge.link(daily.ROOM, daily.OTHER, "创造者样本", daily.CAT, create_if_missing=True)
        self.store.set_creator(daily.ROOM, creator)
        for i, (sender, query, wants_friend) in enumerate([
            (daily.CAT, "今天总算把它修好了", True),
            (daily.OTHER, "我叫测试成员，老朋友了啊", False),
            (daily.CAT, "我刚说重了没？讲实话", True),
            (daily.CAT, "这句别笑话我，真有点烦。", True),
        ], 100):
            plugin.on_message(self.chat(query, sequence=i, sender=sender), self.ctx)
            system = provider.call_args.args[0]
            self.assertEqual("当前对话关系" in system, wants_friend)
            self.assertIn("碳基生物爹", system)
            self.assertNotIn("硅基", system)
        self.assertEqual(len(self.backend.sent), 4)
        plugin.on_message(self.message("/语音回复 测试成员"), self.ctx)
        provider.return_value = "我认真听着呢。"
        plugin.on_message(self.chat("语音跟我说你觉得哪儿不对", sequence=104), self.ctx)
        self.assertIn("当前对话关系", provider.call_args.args[0])
        self.voice._local.synthesize.assert_called_once_with("星瞳", "我认真听着呢。")

    def test_midwrite_revoke_and_regrant_does_not_deliver_stale_reply(self):
        friend = self.set_friend()

        def change(*args, **kwargs):
            self.manage("解除")
            self.manage(f"设置 #{friend['id']}")
            return "这条已经过时"

        plugin = self.setup_chat(change)
        plugin.on_message(self.chat(), self.ctx)
        self.assertEqual(self.backend.sent, [])
