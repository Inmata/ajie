"""从管理台保存参数，核对真实插件和运行中的设置。接收器与模型接口均为本机替身。"""
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from threading import Event
import unittest
from unittest.mock import patch

import test_ajie_live_changes as live
import test_ajie_management as fixture
from ajie.fields import checked
from wxbot_framework.commands import IMAGE_COMMAND
from wxbot_framework.settings_file import model_settings
from wxbot_framework.messaging.message import Message


class SettingsContracts(unittest.TestCase):
    setUp = live.LiveChanges.setUp
    save = live.LiveChanges.save
    start = live.LiveChanges.start
    plugin = live.LiveChanges.plugin

    def row(self, name):
        return next(item for item in self.m.state()["plugins"] if item["name"] == name)

    def test_settings_history_only_records_commits_and_omits_private_values(self):
        history = lambda: self.api({"action": "settings_history"})["records"]
        original = history()
        self.save({"logs.level": "ERROR", "persona.prompt": fixture.PRIVATE,
                   "system.plugin_queue_size": 137, "llm.api_key": "private-key-update"})
        first = history()
        self.assertEqual(first[1:], original)
        changes = {entry["key"]: entry for entry in first[0]["items"]}
        self.assertEqual(changes["persona.prompt"], {"key": "persona.prompt"})
        self.assertEqual(changes["llm.api_key"], {"key": "llm.api_key"})
        self.assertEqual(changes["system.plugin_queue_size"]["before"], 128)
        self.assertEqual(changes["system.plugin_queue_size"]["after"], 137)
        self.assertEqual(changes["logs.level"]["after"], "ERROR")
        self.save({"system.plugin_queue_size": 137})
        with self.assertRaises(ValueError):
            self.save({"system.plugin_queue_size": -1})
        self.assertEqual(history(), first)
        self.plugin("proactive_chat", "save", settings={"limit": 4}, include_rooms=[fixture.ROOM])
        changed = history()[0]["items"]
        self.assertIn({"plugin": "proactive_chat", "key": "include_rooms"}, changed)
        entry, = [item for item in changed if item["key"] == "limit"]
        self.assertEqual((entry["plugin"], entry["after"]), ("proactive_chat", 4))
        from ajie.logbook import Logbook
        opened = Logbook(self.m.directory, 14, "ERROR")
        self.assertEqual(opened.settings_history(), history())
        stored = "".join(p.read_text(encoding="utf8") for p in opened.directory.glob("settings-*.jsonl"))
        for secret in (fixture.PRIVATE, fixture.ROOM, fixture.BOT, fixture.OWNER, "private-key-update", fixture.SECRET):
            self.assertNotIn(secret, stored)

    def test_setting_entries_follow_log_retention_and_limit_reads_to_a_hundred(self):
        log = self.m.log
        old = log.directory / "settings-2000-01-01.jsonl"
        old.write_text("{}\n", encoding="utf8")
        self.save({"logs.retention_days": 1})
        self.assertFalse(old.exists())
        for n in range(101):
            self.save({"system.plugin_queue_size": n + 1})
        rows = self.api({"action": "settings_history"})["records"]
        self.assertEqual([row["items"][0]["after"] for row in rows], list(range(101, 1, -1)))

    def test_plugin_save_while_model_configuration_is_open(self):
        store = self.m.store
        before = store.load()
        opened, release = Event(), Event()
        original_open = Path.open

        def hold_reader(path, *args, **kwargs):
            stream = original_open(path, *args, **kwargs)
            if path == store.path and not opened.is_set():
                opened.set()
                release.wait(4)
            return stream

        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(Path, "open", hold_reader):
            reader = pool.submit(model_settings, store.path)
            self.assertTrue(opened.wait(3))
            writer = pool.submit(store.set_plugin_options, "proactive_chat", {"limit": 3})
            wait([writer], timeout=0.15)
            release.set()
            self.assertEqual(reader.result()["model"], before["llm"]["model"])
            saved = writer.result(timeout=3)
        self.assertEqual(store.load()["revision"], saved["revision"])
        self.assertEqual(store.load()["plugins"]["proactive_chat"]["limit"], 3)

    def test_contextual_routing_requires_explicit_in_scope_rooms_and_can_be_disabled(self):
        request = {"contextual_routing": True}
        original = self.m.store.load()
        for rooms, scope in (([], {}), ([fixture.OFF], {}), ([fixture.ROOM], {"exclude_rooms": [fixture.ROOM]})):
            with self.subTest(rooms=rooms, scope=scope), self.assertRaisesRegex(ValueError, "上下文判断"):
                self.plugin("mention_chat", "save", settings={**request, "contextual_rooms": rooms}, **scope)
            self.assertEqual(self.m.store.load(), original)

        self.save({}, groups=[{**room, "enabled": True} for room in fixture.GROUPS])
        self.start()
        self.plugin("mention_chat", "save", settings={**request, "contextual_rooms": [fixture.ROOM]})
        records = self.m.runtime.app.plugins.records
        command = Message(IMAGE_COMMAND, fixture.ROOM, sender_id=fixture.FRIEND, is_group=True,
                          data={"quote": {"svrid": "123456789"}})
        other = Message(IMAGE_COMMAND, fixture.OFF, sender_id=fixture.FRIEND, is_group=True, data=command.data)
        self.assertTrue(records["mention_chat"].instance._quoted_image_command(command))
        self.assertFalse(records["mention_chat"].instance._quoted_image_command(other))
        self.plugin("mention_chat", "save", settings={"contextual_routing": False})
        self.assertFalse(records["mention_chat"].instance._quoted_image_command(command))
        self.assertEqual(self.target.inputs, [])

    def test_contextual_quote_is_counted_by_the_plugin_owning_the_judge(self):
        from support import wait_for

        self.target.picks = {}
        self.plugin("mention_chat", "save", settings={"contextual_routing": True,
                    "contextual_rooms": [fixture.ROOM], "contextual_model": "local/quote-judge"})
        self.start()
        record = self.m.runtime.app.plugins.records["mention_chat"]
        self.receiver.emit(Message("前天的那一张", fixture.ROOM, sender_id=fixture.FRIEND, is_group=True,
                                   session_id=self.receiver.session_id, sequence=1,
                                   data={"native_message_id": "8071", "self_wxid": fixture.BOT}))
        self.receiver.emit(Message("@A姐\u2005她说的啥", fixture.ROOM, sender_id=fixture.FRIEND, is_group=True,
                                   session_id=self.receiver.session_id, sequence=2,
                                   data={"native_message_id": "8072", "self_wxid": fixture.BOT,
                                         "is_at_self": True, "at_members": (fixture.BOT,),
                                         "quote": {"svrid": "8071", "ref_type": "1", "fromusr": fixture.FRIEND,
                                                   "text": "前天的那一张"}}))
        wait_for(lambda: any(row["model"] == "local/quote-judge" for row in self.target.inputs), seconds=5)
        wait_for(lambda: not record.busy(), seconds=5)
        self.assertEqual(self.row("mention_chat")["model_requests"], len(self.target.inputs))
        self.assertNotEqual(record.context.jev.model, "local/quote-judge")
        self.plugin("mention_chat", "reload")
        fresh = self.m.runtime.app.plugins.records["mention_chat"].context.jev
        self.assertIsNot(fresh, record.context.jev)
        self.assertEqual(self.row("mention_chat")["model_requests"], 0)

    def test_empty_existing_selection_has_an_actionable_status_and_can_be_turned_off(self):
        data = self.m.store.load()
        data["plugins"]["mention_chat"].update(contextual_routing=True, contextual_rooms=[])
        self.m.store.save(data)
        self.assertIn("插件参数", self.row("mention_chat")["scope_note"])
        self.plugin("mention_chat", "save", settings={"contextual_routing": False})
        self.assertFalse(self.row("mention_chat")["scope_note"])

    def test_summary_limit_reloads_without_affecting_the_chat_plugin(self):
        field = next(f for f in self.row("chat_summary")["fields"] if f["key"] == "chunk_chars")
        self.assertEqual((field["min"], field["default"], field["max"], field["step"]), (4000, 16000, 64000, 1))
        self.plugin("chat_summary", "enable")
        self.start()
        records = self.m.runtime.app.plugins.records
        mention = records["mention_chat"]
        self.plugin("chat_summary", "save", settings={"chunk_chars": 4000})
        self.assertEqual(records["chat_summary"].instance.chunk_chars, 4000)
        self.assertIs(records["mention_chat"], mention)
        for invalid in (3999, 64001, 4000.5):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.plugin("chat_summary", "save", settings={"chunk_chars": invalid})
        self.assertEqual(self.row("chat_summary")["settings"]["chunk_chars"], 4000)

    def test_stopped_only_edits_keep_revision_until_stop_and_save(self):
        self.start()
        fields = {row["key"]: row["apply"] for row in self.m.state()["fields"]}
        self.assertEqual({key for key, policy in fields.items() if policy == "stop"},
                         {"wechat.account", "wechat.owner", "members.history_enabled", "members.daily_clear",
                          "logs.trace", "logs.trace_budget_mib", "logs.capture_scene",
                          "maintenance.announcements", "maintenance.startup_greeting"})
        self.assertEqual(fields["wechat.reconnect_seconds"], "restart")
        self.save({"wechat.reconnect_seconds": 1.5})
        self.assertTrue(self.m.runtime.restart_required)
        self.save({}, groups=[{**fixture.GROUPS[0], "name": "改名后"}, *fixture.GROUPS[1:]])
        self.assertEqual(self.m.store.load()["group_names"][fixture.ROOM], "改名后")
        revision = self.m.store.load()["revision"]
        active = [{**room, "enabled": True} for room in fixture.GROUPS]
        announcement = {"id": "startup", "room": fixture.ROOM, "text": "新公告"}
        greeting = {"room": fixture.ROOM, "text": "问候"}
        for changes, extra in (({"maintenance.announcements": [announcement]}, {}),
                               ({"maintenance.startup_greeting": greeting}, {}),
                               ({"members.daily_clear": True}, {}), ({"members.history_enabled": False}, {}),
                               ({"logs.trace": False}, {}), ({"logs.trace_budget_mib": 96}, {}),
                               ({"logs.capture_scene": True}, {}),
                               ({"wechat.owner": fixture.FRIEND}, {}), ({}, {"groups": active})):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "先停止"):
                self.save(changes, **extra)
        self.api({"action": "stop"})
        self.api({"action": "save", "revision": revision,
                  "changes": {"wechat.owner": fixture.FRIEND, "maintenance.announcements": [announcement],
                              "maintenance.startup_greeting": greeting}, "groups": active})
        data = self.m.store.load()
        self.assertEqual(data["owner_wxid"], fixture.FRIEND)
        self.assertEqual(data["maintenance"]["startup_greeting"], greeting)
        self.assertEqual(data["maintenance"]["announcements"][0]["text"], announcement["text"])
        self.assertIn(fixture.OFF, data["groups"])
        self.assertFalse(self.m.runtime.running)

    def test_field_boundaries_and_decimal_seconds_reach_running_consumers(self):
        fields = {field["key"]: field for field in self.m.state()["fields"]}
        for key, field in fields.items():
            if field["type"] != "number" or field["group"] not in ("记忆", "定时"):
                continue
            with self.subTest(key=key):
                self.assertEqual(checked(key, field["min"]), field["min"])
                with self.assertRaises(ValueError):
                    checked(key, field["min"] - 1)
                if key != "memory.flush_seconds":
                    self.assertEqual(field["step"], 1)
                    with self.assertRaises(ValueError):
                        checked(key, field["max"] + 1)
                    with self.assertRaisesRegex(ValueError, "整数"):
                        checked(key, field["min"] + 0.5)

        self.start()
        self.assertEqual(self.m.runtime.app.plugins.records["mention_chat"].context.llm.chat_timeout, 75)
        self.save({"llm.jev.timeout_seconds": 119.5, "llm.chat_timeout_seconds": 60.25,
                   "llm.magpie_tools.max_result_chars": 200, "memory.flush_seconds": 1.125,
                   "hourly_chat.end_hour": 24, "text_send_delay.characters_per_group": 10000})
        app = self.m.runtime.app
        ctx = app.plugins.records["mention_chat"].context
        self.assertEqual(ctx.jev.timeout, 119.5)
        self.assertEqual(ctx.llm.chat_timeout, 60.25)
        self.assertEqual(ctx.magpie.max_result_chars, 200)
        self.assertEqual(app.memory_options["flush_seconds"], 1.125)
        self.assertEqual(app.hourly_options["end_hour"], 24)
        self.assertEqual(app.service.text_delay.characters_per_group, 10000)
        self.assertFalse(self.m.runtime.restart_required)
        self.assertEqual(self.target.inputs, [])
