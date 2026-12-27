"""从管理台切换配置后，核对已运行的实例、持久配置与各群权限。"""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_ajie_management as fixture
from support import wait_for
from wxbot_framework.integrations.jev import JevClient
from wxbot_framework.integrations.llm import LLMClient
from wxbot_framework.memory.worker import MemoryWorker
from wxbot_framework.messaging.message import Message


class LiveChanges(unittest.TestCase):
    save = fixture.ManagementTest.save
    start = fixture.ManagementTest.start

    def setUp(self):
        fixture.ManagementTest.setUp(self)
        fixture.ManagementTest.configure(self, history=True)

    def plugin(self, name, op, **extra):
        return self.api(dict(action="plugin", name=name, op=op, revision=self.m.store.load()["revision"], **extra))

    def receive(self, room, sequence):
        self.receiver.emit(Message("普通发言", room, sender_id=fixture.FRIEND, is_group=True,
                                   session_id=self.receiver.session_id, sequence=sequence))

    def media(self, name):
        path = self.temp / name
        path.mkdir()
        for filename in ("model.int8.onnx", "tokens.txt"):
            (path / filename).touch()
        (path / "曲库.json").write_text('{"songs":[]}', encoding="utf8")
        return {"media.asr": str(path), "media.songs": str(path)}

    def assert_media(self, paths):
        app = self.m.runtime.app
        for name, key in (("voice_recognition", "asr"), ("song_request", "songs")):
            expected = paths["media." + key]
            self.assertEqual(app.config["media"][key], expected)
            self.assertTrue(app.plugins.is_active(name), app.plugins.load_errors)
            self.assertEqual(app.plugins.records[name].context.media_paths[key], Path(expected))
        self.assertEqual(Path(app.plugins.records["song_request"].instance.songs.directory),
                         Path(paths["media.songs"]))

    def test_media_move_rebinds_consumer_and_reconnects(self):
        self.save(self.media("旧媒体"))
        self.plugin("voice_recognition", "enable")
        self.plugin("song_request", "enable")
        self.start()
        new = self.media("新媒体")
        self.receiver.connected.clear()
        self.save(new)
        self.assertTrue(self.receiver.connected.wait(3))
        self.assertEqual(self.receiver.starts, 2)
        self.assert_media(new)
        for key in new:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.save({key: str(self.temp / "缺失")})
            self.assertEqual(self.m.state()["config"][key], new[key])
            self.assert_media(new)

    def test_media_repaired_after_failed_load(self):
        self.plugin("voice_recognition", "enable")
        self.plugin("song_request", "enable")
        self.start()
        self.assertIn("song_request", self.m.runtime.app.plugins.load_errors)
        self.assertIn("voice_recognition", self.m.runtime.app.plugins.load_errors)
        paths = self.media("补全资源")
        self.save(paths)
        self.assert_media(paths)

    def test_judge_secret_follows_its_explicit_or_inherited_host(self):
        self.save({"llm.jev.api_key": "old-judge-only"})
        changes = {"llm.api_key": "new-primary", "llm.base_url": "https://new.invalid/v1"}
        with self.assertRaisesRegex(ValueError, "密钥"):
            self.save(changes)
        self.save({**changes, "llm.jev.api_key": None})
        judge = JevClient.from_file(self.m.store.path)
        self.assertEqual((judge.base_url, judge._api_key), (changes["llm.base_url"], "new-primary"))
        self.save({"llm.jev.base_url": "https://judge.invalid", "llm.jev.api_key": "independent"})
        self.save({"llm.api_key": "next", "llm.base_url": "https://next.invalid/v1"})
        judge = JevClient.from_file(self.m.store.path)
        self.assertEqual((judge.base_url, judge._api_key), ("https://judge.invalid", "independent"))
        with self.assertRaisesRegex(ValueError, "判断接口密钥"):
            self.save({"llm.jev.base_url": "", "llm.jev.api_key": "   "})
        with self.assertRaisesRegex(ValueError, "主模型密钥"):
            self.save({"llm.base_url": "https://other.invalid", "llm.api_key": "  "})
        self.save({"llm.jev.base_url": "", "llm.jev.api_key": None})
        judge = JevClient.from_file(self.m.store.path)
        self.assertEqual((judge.base_url, judge._api_key), ("https://next.invalid/v1", "next"))

    def test_provider_default_effort_reaches_active_writer(self):
        self.start()
        for name, expected in (("默认", None), ("low", "low")):
            self.save({"llm.reasoning_effort": name})
            self.assertEqual(self.m.state()["config"]["llm.reasoning_effort"], name)
            self.assertEqual(LLMClient.from_file(self.m.store.path).reasoning_effort, expected)
            current = self.m.runtime.app.plugins.records["mention_chat"].context.llm
            self.assertEqual(current.chat_reasoning_effort, expected)

    def test_reply_limits_follow_running_settings_for_both_kinds_of_mention(self):
        from wxbot_framework.integrations.reply_budget import CURRENT
        from wxbot_framework.integrations import llm

        self.start()
        changes = {"llm.reply_timeout_seconds": 143, "llm.detail_reply_timeout_seconds": 169,
                   "llm.chat_timeout_seconds": 150}
        self.save(changes)
        before = self.m.state()["revision"]
        for key, invalid in (("llm.reply_timeout_seconds", 74), ("llm.detail_reply_timeout_seconds", 601)):
            with self.assertRaises(ValueError):
                self.save({key: invalid})
        self.assertEqual(self.m.state()["revision"], before)
        observed = []
        original = llm.urlopen

        def capture(request, timeout):
            budget = CURRENT.get()
            if budget and request.full_url.endswith("/chat/completions"):
                observed.append((budget.deadline - budget.arrived, timeout))
            return original(request, timeout)

        with patch.object(llm, "urlopen", capture):
            for sequence, (query, limit) in enumerate((("一箱三个，两箱几个", 143), ("详细说说两箱怎么计算", 169)), start=15):
                observed.clear()
                self.receiver.receive("@A姐\u2005" + query, sequence=sequence)
                self.assertTrue(self.receiver.sent.wait(5))
                self.assertTrue(observed)
                self.assertAlmostEqual(observed[0][0], limit, delta=1e-6)
                cap = min(150, limit - 10)
                self.assertTrue(cap - 6 < observed[0][1] <= cap, observed)

    def test_tool_settings_reach_all_live_clients_and_refuse_busy_switch(self):
        self.save({"logs.trace": False})
        for name in ("web_search", "vision", "image_generation"):
            self.plugin(name, "enable")
        self.start()
        manager = self.m.runtime.plugins
        chat = manager.records["mention_chat"]
        changes = {"llm.magpie_tools.base_url": "http://127.0.0.1:39123",
                   "llm.magpie_tools.timeout_seconds": 17, "llm.magpie_tools.max_result_chars": 777,
                   "llm.magpie_tools.search_timeout_seconds": 124}
        old = self.m.store.load()["llm"]["magpie_tools"]
        for feature in ("tools.search", "tools.vision", "tools.image"):
            with self.subTest(feature=feature), manager.borrow_service(feature, fixture.ROOM) as current:
                self.assertIsNotNone(current)
                with self.assertRaisesRegex(ValueError, "正在处理任务"):
                    self.save(changes)
                self.assertEqual(self.m.store.load()["llm"]["magpie_tools"], old)
        self.save(changes)
        with manager.borrow_service("tools.search", fixture.ROOM) as search, \
                manager.borrow_service("tools.vision", fixture.ROOM) as vision, \
                manager.borrow_service("tools.image", fixture.ROOM) as images:
            self.assertEqual(search.search_timeout, 124)
            for client in (search, vision.client):
                self.assertEqual((client.base_url, client.timeout, client.max_result_chars),
                                 (changes["llm.magpie_tools.base_url"], 17, 777))
            self.assertEqual(images._client.endpoint.url, changes["llm.magpie_tools.base_url"] + "/mcp/magpie/image")
        self.assertIs(manager.records["mention_chat"], chat)
        self.assertEqual(self.receiver.starts, 1)

    def test_image_planner_rebinds_its_own_cached_writer_and_judge(self):
        self.save({"logs.trace": False})
        self.plugin("image_generation", "enable")
        self.start()
        manager = self.m.runtime.plugins
        with manager.borrow_service("tools.image", fixture.ROOM) as images:
            original = images._ctx.llm.model, images._ctx.jev.model
        self.save({"llm.model": "offline/writer", "llm.jev.model": "offline/judge"})
        with manager.borrow_service("tools.image", fixture.ROOM) as images:
            self.assertNotEqual((images._ctx.llm.model, images._ctx.jev.model), original)
            self.assertEqual((images._ctx.llm.model, images._ctx.jev.model), ("offline/writer", "offline/judge"))

    def test_local_optional_clients_follow_settings_and_failed_switch_restores_tools(self):
        self.save({"logs.trace": False})
        self.plugin("web_search", "enable")
        for service in ("llm", "jev", "magpie"):
            folder = self.temp / ("probe_" + service)
            folder.mkdir()
            (folder / "plugin.json").write_text(json.dumps({
                "name": folder.name, "dependencies": ["web_search"], "provides": ["probe." + service],
                "optional_services": [service],
            }), encoding="utf8")
            (folder / "__init__.py").write_text(f"""
class Plugin:
    def on_load(self, ctx):
        client = ctx.{service}
        if "{service}" == "magpie" and client.timeout == 13:
            raise ValueError("模拟工具配置冲突")
        ctx.provide("probe.{service}", client)
""", encoding="utf8")
            self.api({"action": "install", "path": str(folder), "trusted": True})
            self.plugin(folder.name, "enable")
        self.start()
        manager = self.m.runtime.plugins
        original = self.m.store.load()["llm"]["magpie_tools"]["base_url"]
        self.save({"llm.model": "offline/new", "llm.jev.model": "offline/judge"})
        for feature, model in (("probe.llm", "offline/new"), ("probe.jev", "offline/judge")):
            with manager.borrow_service(feature, fixture.ROOM) as client:
                self.assertEqual(client.model, model)
        with self.assertRaisesRegex(ValueError, "模拟工具配置冲突"):
            self.save({"llm.magpie_tools.base_url": "http://127.0.0.1:39123", "llm.magpie_tools.timeout_seconds": 13})
        self.assertEqual(self.m.store.load()["llm"]["magpie_tools"]["base_url"], original)
        for feature in ("tools.search", "probe.magpie"):
            with manager.borrow_service(feature, fixture.ROOM) as client:
                self.assertEqual(client.base_url, original)

    def test_learning_progress_follows_worker_scope(self):
        self.save({}, groups=[dict(g, enabled=True) for g in fixture.GROUPS])
        self.plugin("memory_learning", "save", exclude_rooms=[fixture.OFF])
        self.plugin("memory_learning", "enable")
        self.start()
        self.receive(fixture.OFF, 1)
        self.receive(fixture.ROOM, 2)
        state = self.m.state()["learning"]
        self.assertEqual(self.m.runtime.app.memory_worker.enabled_rooms, {fixture.ROOM})
        self.assertEqual([r["id"] for r in state["rooms"]], [fixture.ROOM])
        self.assertEqual(state["pending"], 1)
        self.plugin("memory_learning", "save", exclude_rooms=[fixture.ROOM, fixture.OFF])
        self.assertIsNone(self.m.runtime.app.memory_worker)
        self.assertEqual(self.m.state()["learning"]["pending"], 0)

    def test_restore_refreshes_log_policy_before_next_start(self):
        self.save({"logs.level": "WARNING", "logs.retention_days": 2})
        backup = self.api({"action": "backup"})
        self.save({"logs.level": "DEBUG", "logs.retention_days": 15})
        self.api({"action": "restore", "id": backup["id"]})
        self.assertEqual((self.m.log.level, self.m.log.retention), ("WARNING", 2))
        latest = self.api({"action": "settings_history"})["records"][0]
        self.assertIn({"key": "logs.level", "before": "DEBUG", "after": "WARNING"}, latest["items"])

    def test_invalid_greeting_never_reports_successful_start(self):
        with self.assertRaises((ValueError, RuntimeError)):
            self.save({"maintenance.startup_greeting": {"room": fixture.OFF, "text": "测试用问候"}})
            self.api({"action": "start"})
        self.assertFalse(self.m.runtime.running)
        self.assertEqual(self.receiver.starts, 0)

    def test_busy_mention_keeps_its_queue_while_voice_switches(self):
        self.start()
        plugins = self.m.runtime.app.plugins
        record = plugins.records["mention_chat"]
        record.ready.clear()
        try:
            self.receive(fixture.ROOM, 1)
            self.assertTrue(record.busy())
            wait = record.instance._wait
            self.plugin("voice_reply", "enable")
            self.assertIs(plugins.records["mention_chat"], record)
            self.assertIs(record.instance._wait, wait)
            with record.context.service("media.voice", fixture.ROOM) as voice:
                self.assertIs(plugins.records["voice_reply"].instance.voice, voice)
                result = self.plugin("voice_reply", "disable")
                self.assertEqual(result["plugin"]["state"], "draining")
                self.assertFalse(plugins.has_feature("media.voice", room=fixture.ROOM))
                self.assertFalse(voice._stopped)
            wait_for(lambda: voice._stopped)
            self.assertNotIn("voice_reply", plugins.records)
            self.assertIs(plugins.records["mention_chat"], record)
            self.assertIs(record.instance._wait, wait)
        finally:
            record.ready.set()

    def test_next_plugin_save_sees_changed_manifest_and_keeps_last_valid_settings(self):
        folder = self.temp / "limits"
        folder.mkdir()
        (folder / "__init__.py").write_text("class Plugin: pass\n", encoding="utf8")
        option = {"type": "integer", "maximum": 3, "default": 1}
        manifest = {"name": "limits", "options": {"size": option}}
        (folder / "plugin.json").write_text(json.dumps(manifest), encoding="utf8")
        self.api({"action": "install", "path": str(folder), "trusted": True})
        self.start()
        self.plugin("limits", "save", settings={"size": 2})
        installed = self.m.runtime.plugins.local_directory / "limits" / "plugin.json"
        option["maximum"] = 2
        installed.write_text(json.dumps(manifest), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "不能大于 2"):
            self.plugin("limits", "save", settings={"size": 3})
        self.assertEqual(self.m.store.load()["plugins"]["limits"]["size"], 2)

    def test_model_change_restarts_learning_only_once(self):
        self.plugin("memory_learning", "enable")
        self.start()
        original = MemoryWorker.start
        with patch.object(MemoryWorker, "start", autospec=True, side_effect=original) as starts:
            self.save({"llm.model": "test/new-main"})
        self.assertEqual(starts.call_count, 1)
        self.assertEqual(self.m.runtime.app.memory_worker.extractor.model, "test/new-main")

    def restore_and_start(self):
        saved = self.api({"action": "backup"})
        self.save({"members.history_enabled": False}, groups=fixture.GROUPS)
        self.api({"action": "restore", "id": saved["id"]})
        self.start()
        return self.m.runtime.app

    def test_restore_keeps_explicit_plugin_switches_without_unsolicited_messages(self):
        for name in ("knowledge", "idiom_chain", "chat_summary"):
            self.plugin(name, "enable")
        app = self.restore_and_start()
        for name in ("knowledge", "idiom_chain", "chat_summary"):
            self.assertTrue(app.plugins.is_active(name), name)
        for name in ("stickers", "proactive_chat", "repeat"):
            self.assertFalse(app.plugins.is_active(name), name)
        self.assertFalse(self.receiver.messages)

    def test_restore_keeps_voice_transcription_without_mentions(self):
        self.save(self.media("本地转写"))
        self.plugin("mention_chat", "disable")
        self.plugin("voice_recognition", "enable")
        app = self.restore_and_start()
        self.assertFalse(app.plugins.is_active("mention_chat"))
        self.assertTrue(app.plugins.has_feature("media.asr", room=fixture.ROOM))

    def test_restore_keeps_images_limited_after_renaming_and_switching_rooms(self):
        from wxbot_framework.integrations.wechat import NativeTextBackend
        self.save({}, groups=[dict(g, enabled=True, images=g["id"] == fixture.OFF) for g in fixture.GROUPS])
        self.restore_and_start()
        groups = self.m.state()["groups"]
        self.assertEqual({g["id"]: g["images"] for g in groups}, {fixture.ROOM: False, fixture.OFF: True})
        self.save({}, groups=[dict(g, name="改名") for g in groups])
        with self.assertRaisesRegex(ValueError, "停止"):
            self.save({}, groups=[dict(g, images=True) for g in groups])
        self.api({"action": "stop"})
        self.save({}, groups=[dict(g, enabled=g["id"] == fixture.ROOM) for g in groups])
        def allowed():
            return NativeTextBackend(Path(__file__).resolve().parents[1], self.m.store.load()).raw.image_allowlist
        self.assertEqual(allowed(), frozenset())
        self.save({}, groups=[dict(g, enabled=True) for g in self.m.state()["groups"]])
        self.assertEqual(allowed(), frozenset({fixture.OFF}))
        self.save({}, groups=[dict(g, images=True) for g in groups])
        self.assertEqual(allowed(), frozenset({fixture.ROOM, fixture.OFF}))

    def test_restored_tool_threshold_does_not_override_live_switches(self):
        self.plugin("mention_chat", "save", settings={"tools": {"vision_threshold": 0.8}})
        app = self.restore_and_start()
        for name, feature in (("web_search", "tools.search"), ("vision", "tools.vision")):
            self.assertFalse(app.plugins.has_feature(feature, room=fixture.ROOM))
            self.plugin(name, "enable")
            self.assertTrue(app.plugins.has_feature(feature, room=fixture.ROOM))
        tools = app.plugins.records["mention_chat"].instance.tools
        self.assertIsNotNone(tools)
        self.assertEqual(tools["vision_threshold"], 0.8)

    def test_restore_preserves_repeat_schedule_and_editable_room_filters(self):
        options = dict(start_hour=9, end_hour=18, quiet_seconds=6, max_wait_seconds=15, mention_aliases=["测试别名"])
        self.save({}, groups=[dict(g, enabled=True) for g in fixture.GROUPS])
        for name in ("proactive_chat", "repeat"):
            self.plugin(name, "save", include_rooms=[fixture.ROOM], settings=options)
            self.plugin(name, "enable")
        app = self.restore_and_start()
        for name in ("proactive_chat", "repeat"):
            context = app.plugins.records[name].context
            self.assertFalse(context.allows_room(fixture.OFF))
            self.assertEqual({k: context.config[k] for k in options}, options)
        self.plugin("proactive_chat", "save", include_rooms=[fixture.OFF])
        plugin = app.plugins.records["proactive_chat"]
        self.assertTrue(plugin.context.allows_room(fixture.OFF))
        self.assertTrue(plugin.instance._enabled_room(fixture.OFF))
