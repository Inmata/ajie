"""插件管理台按群覆盖参数，使用内存收发和合成记录，不请求模型。"""
import json
import unittest
from unittest.mock import Mock, patch

import test_ajie_live_changes as live
import test_ajie_management as fixture
from wxbot_framework.messaging.message import Message

FIRST, SECOND = fixture.ROOM, fixture.OFF


class RoomPluginOptions(unittest.TestCase):
    save = live.LiveChanges.save
    start = live.LiveChanges.start
    plugin = live.LiveChanges.plugin

    def setUp(self):
        live.LiveChanges.setUp(self)
        self.save({}, groups=[{**room, "enabled": True} for room in fixture.GROUPS])
        self.addCleanup(self.assertEqual, self.target.inputs, [])

    def row(self, name):
        return next(item for item in self.m.state()["plugins"] if item["name"] == name)

    def test_limits_follow_global_changes_unless_pinned_then_resume_after_clear_and_restart(self):
        feature = "chat.proactive"
        self.plugin("proactive_chat", "save", settings={"limit": 2, "gap_seconds": 0},
                    room_overrides={FIRST: {"limit": 2}, SECOND: {"quiet_seconds": 1}})
        self.plugin("proactive_chat", "enable")
        self.start()
        manager = self.m.runtime.app.plugins
        budget = self.m.runtime.app.members.speak_budget
        for room in (FIRST, SECOND):
            budget.record(room)
            self.assertIsNone(budget.check(room))

        self.plugin("proactive_chat", "save", settings={"limit": 1})
        self.assertIsNone(budget.check(FIRST))
        self.assertEqual(budget.check(SECOND), "quota")
        self.assertEqual(manager.feature_options(feature, room=FIRST)["limit"], 2)
        self.assertNotIn("room_overrides", manager.feature_options(feature, room=SECOND))
        self.assertEqual(self.row("proactive_chat")["room_overrides"],
                         {FIRST: {"limit": 2}, SECOND: {"quiet_seconds": 1}})
        self.api({"action": "restart"})
        manager = self.m.runtime.app.plugins
        self.assertEqual(manager.feature_options(feature, room=FIRST)["limit"], 2)
        self.assertEqual(manager.feature_options(feature, room=SECOND)["limit"], 1)

        self.plugin("proactive_chat", "save", room_overrides={FIRST: {"limit": None}})
        self.assertEqual(manager.feature_options(feature, room=FIRST)["limit"], 1)
        self.assertEqual(self.row("proactive_chat")["room_overrides"], {SECOND: {"quiet_seconds": 1}})
        self.plugin("proactive_chat", "save", settings={"limit": 3})
        self.assertEqual(manager.feature_options(feature, room=FIRST)["limit"], 3)

    def test_exclusion_disable_and_failed_replacement_release_only_their_own_limits(self):
        self.plugin("proactive_chat", "save", settings={"limit": 2}, room_overrides={FIRST: {"limit": 1}})
        self.plugin("proactive_chat", "enable")
        self.start()
        app = self.m.runtime.app
        budget = app.members.speak_budget
        budget.record(FIRST)
        self.assertEqual(budget.check(FIRST), "quota")
        with patch.object(self.m.store, "set_plugin_options", side_effect=ValueError("模拟保存失败")):
            with self.assertRaisesRegex(ValueError, "模拟保存失败"):
                self.plugin("proactive_chat", "save", room_overrides={FIRST: {"limit": 5}})
        self.assertEqual(budget.check(FIRST), "quota")
        self.plugin("proactive_chat", "save", exclude_rooms=[FIRST])
        self.assertIsNone(app.plugins.feature_options("chat.proactive", room=FIRST))
        self.assertIsNone(app.plugins.records["proactive_chat"].context.config_for(FIRST))
        self.assertEqual(budget.check(FIRST), "gap")
        with self.assertRaises(ValueError):
            self.plugin("proactive_chat", "save", room_overrides={FIRST: {"limit": 5}})
        self.plugin("proactive_chat", "save", exclude_rooms=[])
        self.assertEqual(budget.check(FIRST), "quota")
        self.plugin("proactive_chat", "disable")
        self.assertEqual(budget.check(FIRST), "gap")
        self.plugin("proactive_chat", "save", exclude_rooms=[FIRST], room_overrides={FIRST: {"limit": None}})
        self.assertEqual(self.row("proactive_chat")["room_overrides"], {})

    def test_only_allowed_numeric_parameters_may_be_overridden_and_pairs_are_checked_after_merge(self):
        self.plugin("proactive_chat", "save", room_overrides={FIRST: {"quiet_seconds": 7}})
        previous = self.m.store.load()
        for body in (
            {"settings": {"room_overrides": {FIRST: {"limit": 4}}}},
            {"settings": {"max_wait_seconds": 6}},
            {"room_overrides": {SECOND: {"start_hour": 12, "end_hour": 12}}},
            {"room_overrides": {SECOND: {"enabled": True}}},
            {"room_overrides": {SECOND: {"mention_aliases": ["别名"]}}},
            {"room_overrides": {SECOND: {"include_rooms": None}}},
            {"room_overrides": {SECOND: {"limit": 31}}},
            {"room_overrides": {SECOND: {"limit": True}}},
            {"room_overrides": {"333000@chatroom": {"limit": 3}}},
            {"room_overrides": {SECOND: {"limit": 3}}, "include_rooms": [FIRST]},
        ):
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.plugin("proactive_chat", "save", **body)
            self.assertEqual(self.m.store.load(), previous)
        self.plugin("proactive_chat", "save", settings={"max_wait_seconds": 6},
                    room_overrides={FIRST: {"quiet_seconds": None}})
        self.assertEqual(self.row("proactive_chat")["room_overrides"], {})

    def test_summary_command_consumes_the_chosen_chunk_size(self):
        self.plugin("chat_summary", "save", room_overrides={FIRST: {"chunk_chars": 4000}})
        self.plugin("chat_summary", "enable")
        self.start()
        app = self.m.runtime.app
        record = app.plugins.records["chat_summary"]
        for number, room in enumerate((FIRST, SECOND)):
            for i in range(8):
                app.members.record(Message(str(i) + "甲" * 730, room, sender_id=fixture.FRIEND, is_group=True,
                                           session_id=self.receiver.session_id, sequence=10 * number + i + 1))
            prompt = Message("/总结群聊", room, sender_id=fixture.FRIEND, is_group=True,
                             session_id=self.receiver.session_id, sequence=10 * number + 10)
            app.members.record(prompt)
            client = record.context._llm = Mock()
            client.complete_json.return_value = {"summary": "八项安排均已记录。"}
            record.instance.on_message(prompt, record.context)
            self.assertIn("八项安排", self.receiver.messages[-1][1])
            self.assertEqual(self.receiver.messages[-1][0], room)
            tasks = [json.loads(call.args[1])["task"] for call in client.complete_json.call_args_list]
            if room == FIRST:
                self.assertIn("分批笔记", tasks)
                self.assertEqual(tasks[-1], "合并为最终总结")
            else:
                self.assertEqual(tasks, ["最终总结"])

    def test_disabled_plugin_keeps_dormant_and_removed_room_values_until_explicit_clear(self):
        name = "chat_summary"
        overrides = {FIRST: {"chunk_chars": 8500}, SECOND: {"chunk_chars": 6500}}
        self.plugin(name, "save", room_overrides=overrides)
        self.assertFalse(self.row(name)["enabled"])
        self.save({}, groups=[fixture.GROUPS[1]])
        self.plugin(name, "save", settings={"chunk_chars": 17000})
        self.assertEqual(self.row(name)["room_overrides"], overrides)
        for room in (FIRST, SECOND):
            with self.subTest(room=room), self.assertRaises(ValueError):
                self.plugin(name, "save", room_overrides={room: {"chunk_chars": 4500}})
        self.assertEqual(self.row(name)["room_overrides"], overrides)
        self.plugin(name, "save", room_overrides={FIRST: {"chunk_chars": None}})
        self.save({}, groups=[{**room, "enabled": True} for room in fixture.GROUPS])
        self.start()
        self.assertNotIn(name, self.m.runtime.app.plugins.records)
        self.plugin(name, "enable")
        context = self.m.runtime.app.plugins.records[name].context
        self.assertEqual(context.config_for(FIRST)["chunk_chars"], 17000)
        self.assertEqual(context.config_for(SECOND)["chunk_chars"], 6500)

    def test_idiom_game_keeps_its_original_rules_until_the_next_round(self):
        name = "idiom_chain"
        self.plugin(name, "save", settings={"target_rounds": 6, "bot_rescues": 0},
                    room_overrides={FIRST: {"idle_seconds": 60, "target_rounds": 3, "bot_rescues": 1}})
        self.plugin(name, "enable")
        self.start()

        def send(room, text):
            record = self.m.runtime.app.plugins.records[name]
            message = Message(text, room, sender_id=fixture.FRIEND, is_group=True, session_id=self.receiver.session_id)
            record.instance.on_message(message, record.context)
            self.assertEqual(self.receiver.messages[-1][0], room)
            return record.instance.games.get(room)

        first = send(FIRST, "成语接龙")
        self.assertEqual((first.goal, first.rescues_left, first.idle_seconds), (3, 1, 60))
        second = send(SECOND, "成语接龙")
        self.assertEqual((second.goal, second.rescues_left), (6, 0))
        self.assertIn("还能续接 0 次", self.receiver.messages[-1][1])
        self.assertNotIn("换个开头继续", self.receiver.messages[-1][1])
        self.plugin(name, "save", settings={"target_rounds": 7, "bot_rescues": 2},
                    room_overrides={FIRST: {"idle_seconds": 300, "target_rounds": None, "bot_rescues": 0}})
        game = send(FIRST, "接龙状态")
        self.assertEqual((game.goal, game.rescues_left, game.idle_seconds), (3, 1, 60))
        self.api({"action": "restart"})
        game = send(SECOND, "接龙状态")
        self.assertEqual((game.goal, game.rescues_left), (6, 0))
        for room in (FIRST, SECOND):
            self.assertIsNone(send(room, "退出接龙"))
        game = send(FIRST, "成语接龙")
        self.assertEqual((game.goal, game.rescues_left, game.idle_seconds), (7, 0, 300))
        game = send(SECOND, "成语接龙")
        self.assertEqual((game.goal, game.rescues_left), (7, 2))

    def test_timers_and_gap_longer_than_quota_window_use_room_values(self):
        self.plugin("proactive_chat", "save", room_overrides={
            FIRST: {"quiet_seconds": 1, "gap_seconds": 90, "window_seconds": 60, "wait_recheck_seconds": 10},
        })
        self.plugin("proactive_chat", "enable")
        self.plugin("repeat", "save", room_overrides={FIRST: {"quiet_seconds": 1}})
        self.plugin("repeat", "enable")
        self.start()
        app = self.m.runtime.app
        now = [100.0]
        for name in ("proactive_chat", "repeat"):
            record = app.plugins.records[name]
            plugin = record.instance
            plugin._stop.set()
            plugin._thread.join(1)
            plugin.clock = lambda: now[0]
            for room in (FIRST, SECOND):
                msg = Message("明天想去看展", room, sender_id=fixture.FRIEND, is_group=True)
                plugin.on_message(msg, record.context)
            now[0] += 1.1
            due = plugin._due()
            self.assertEqual([item[0] for item in due], [FIRST])
            now[0] += 2.1
            self.assertEqual([item[0] for item in plugin._due()], [SECOND])
            if name == "proactive_chat":
                plugin._schedule_recheck(*due[0][:3], record.context)
                now[0] += 10.1
                self.assertEqual([item[0] for item in plugin._due()], [FIRST])
        budget = app.members.speak_budget
        budget.clock = lambda: now[0]
        for room in (FIRST, SECOND):
            budget.record(room)
        now[0] += 61
        self.assertEqual(budget.count(FIRST), 0)
        self.assertEqual(budget.check(FIRST), "gap")
        self.assertIsNone(budget.check(SECOND))

    def test_same_decision_score_and_human_reply_have_room_specific_effects(self):
        self.plugin("proactive_chat", "save", settings={"gap_seconds": 0, "max_streak": 1},
                    room_overrides={FIRST: {"threshold_percent": 90, "streak_reset_messages": 1}})
        self.plugin("proactive_chat", "enable")
        self.start()
        app = self.m.runtime.app
        record = app.plugins.records["proactive_chat"]
        plugin, ctx = record.instance, record.context
        plugin.clock = lambda: 100.0
        budget = app.members.speak_budget
        with patch.object(ctx.jev, "choice", return_value={"reply_called": 0.2, "silent_irrelevant": 0.8}) as vote:
            for seq, room in enumerate((FIRST, SECOND), 1):
                msg = Message("周末打算散步", room, sender_id=fixture.FRIEND, is_group=True,
                              session_id=self.receiver.session_id, sequence=seq)
                app.members.record(msg)
                self.assertFalse(plugin.consider(room, msg, ctx))
                budget.record(room)
                self.assertEqual(budget.check(room), "streak")
                app.members.record(Message("下次一起吧", room, sender_id=fixture.FRIEND, is_group=True,
                                           session_id=self.receiver.session_id, sequence=seq + 2))
            self.assertEqual(vote.call_count, 2)
        self.assertEqual(set(plugin._waiting), {SECOND})
        self.assertIsNone(budget.check(FIRST))
        self.assertEqual(budget.check(SECOND), "streak")
        self.assertEqual(self.receiver.messages, [])
