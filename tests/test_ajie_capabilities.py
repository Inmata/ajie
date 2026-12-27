"""用临时实例、模拟微信和本机替身验证官方插件的实际开关。"""
import base64
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import sys
from threading import Event
import time
from unittest import TestCase
from unittest.mock import Mock, patch

import test_ajie_live_changes as live
import test_image_generation as images
import test_proactive_chat as proactive
from test_ajie_management import BOT, FRIEND, OFF, OWNER, ROOM
from test_framework import wait_for
from wxbot_framework.messaging.message import Message


MENTION_FEATURES = {
    "cold_reply": "chat.cold", "image_generation": "tools.image", "song_request": "media.song",
    "vision": "tools.vision", "voice_reply": "media.voice", "web_search": "tools.search",
}
OFFICIAL = {
    **MENTION_FEATURES, "mention_chat": "chat.mention", "idiom_chain": "chat.idiom",
    "voice_recognition": "media.asr", "memory_recall": "memory.recall", "memory_learning": "memory.learning",
    "scheduled_chat": "timers.hourly", "proactive_chat": "chat.proactive", "repeat": "chat.repeat",
    "chat_summary": None, "knowledge": None, "stickers": None,
}


def current_game():
    return dict(current="一心一意", used=["一心一意"], updated_at=datetime.now(timezone.utc).isoformat())


class OfficialPlugins(TestCase):
    def setUp(self):
        self.host = live.LiveChanges()
        self.addCleanup(self.host.doCleanups)
        self.host.setUp()
        self.host.save(self.host.media("模拟媒体"), groups=[dict(id=r, enabled=True) for r in (ROOM, OFF)])
        self.plugin = self.host.plugin
        self.receiver = self.host.receiver
        self.sequence = 0

    def start(self):
        self.host.start()
        self.app = self.host.m.runtime.app
        self.manager = self.app.plugins

    def rows(self):
        return {p["name"]: p for p in self.host.m.state()["plugins"]}

    def send(self, text, *, room=ROOM, sender=FRIEND, mention=False):
        self.sequence += 1
        before = len(self.receiver.messages)
        if mention:
            self.receiver.receive(text, room=room, sender=sender, sequence=self.sequence)
        else:
            self.receiver.emit(Message(text, room, sender_id=sender, is_group=True, sequence=self.sequence,
                                       session_id=self.receiver.session_id,
                                       data={"self_wxid": BOT, "native_message_id": str(9000 + self.sequence)}))
        until = time.monotonic() + 5
        while self.app.maintenance_router.queue.unfinished_tasks or any(r.busy() for r in self.manager.records.values()):
            self.assertLess(time.monotonic(), until, text)
            time.sleep(.005)
        return "".join(body for target, body in self.receiver.messages[before:] if target == room)

    def assert_released(self, record):
        self.assertFalse(record.active)
        self.assertFalse(record.thread.is_alive())
        self.assertNotIn(record.module_name, sys.modules)

    def change_when_idle(self, name, op, **options):
        # 学习插件启用和换群后会立即跑首批任务，期间管理接口按约定拒绝变更。
        def apply():
            try:
                self.plugin(name, op, **options)
            except ValueError as error:
                if str(error) != f"插件 {name} 正在处理消息或提供服务，请稍后重试":
                    raise
                return False
            return True

        wait_for(apply)

    def test_official_plugins_switch_reload_release_and_follow_room_permissions(self):
        self.start()
        self.assertEqual(set(self.rows()), set(OFFICIAL))
        for name, feature in OFFICIAL.items():
            with self.subTest(enable=name):
                if not self.manager.is_active(name):
                    self.change_when_idle(name, "enable")
                self.change_when_idle(name, "save", include_rooms=[ROOM])
                old = self.manager.records[name]
                self.change_when_idle(name, "reload")
                self.assert_released(old)
                self.assertTrue(self.manager.is_active(name))
                if feature:
                    self.assertTrue(self.manager.has_feature(feature, room=ROOM))
                    self.assertFalse(self.manager.has_feature(feature, room=OFF))
        self.assertEqual(self.app.memory_worker.enabled_rooms, {ROOM})
        self.assertEqual(self.app.hourly_scheduler.rooms, {ROOM})
        self.assertTrue(all(p["effective_rooms"] == [ROOM] for p in self.rows().values()))
        public = self.send("/help")
        admin = self.send("/help", sender=OWNER)
        excluded = self.send("/help", sender=OWNER, room=OFF)
        for command in ("/接龙", "/总结", "/表情", "/档案", "/记忆", "/语音", "/生图", "/点歌"):
            self.assertEqual(public.count(command + "："), 1, public)
            self.assertNotIn(command, excluded)
        for command in ("/冷处理", "/想听清单"):
            self.assertNotIn(command, public)
            self.assertIn(command, admin)
            self.assertNotIn(command, excluded)
        self.assertIn("仅维护者", self.send("/冷处理列表"))
        self.assertIn("没有正在冷处理", self.send("/冷处理列表", sender=OWNER))
        self.assertFalse(self.send("/冷处理列表", room=OFF, sender=OWNER))
        self.assertIn("当前音色", self.send("/音色"))
        self.assertIn("成语接龙", self.send("/接龙"))
        self.receiver.send_image = Mock(return_value=True)
        self.send("/表情 吃瓜")
        self.send("/表情 吃瓜", room=OFF)
        self.receiver.send_image.assert_called_once()
        self.assertTrue(Path(self.receiver.send_image.call_args.args[1]).is_file())
        self.assertFalse(self.host.target.inputs)
        for name, feature in OFFICIAL.items():
            with self.subTest(disable=name):
                old = self.manager.records[name]
                self.assertEqual(old.errors, 0, old.last_error)
                self.change_when_idle(name, "disable")
                self.assert_released(old)
                if feature:
                    self.assertFalse(self.manager.has_feature(feature, room=ROOM))
        self.assertFalse(self.manager.records)
        self.assertIsNone(self.app.memory_worker)
        self.assertIsNone(self.app.hourly_scheduler)
        self.send("/表情 吃瓜")
        self.receiver.send_image.assert_called_once()

    def test_active_timer_has_to_finish_before_disabling_or_reloading(self):
        self.start()
        for sequence, name in enumerate(("proactive_chat", "repeat"), 1):
            with self.subTest(name=name):
                self.plugin(name, "enable")
                instance = self.manager.records[name].instance
                started, release = Event(), Event()

                def generate(*args, **kwargs):
                    started.set()
                    release.wait(5)

                with (patch.object(instance, "clock", return_value=0) as clock,
                      patch.object(instance, "consider", side_effect=generate) as consider):
                    try:
                        self.host.receive(ROOM, sequence)
                        wait_for(lambda: ROOM in instance._pending)
                        clock.return_value = 3600
                        self.assertTrue(started.wait(2))
                        self.assertEqual(self.manager.reload(name)[0]["state"], "busy")
                        self.assertEqual(self.manager.disable(name)["state"], "draining")
                        self.assertFalse(instance._stop.is_set())
                    finally:
                        release.set()
                    wait_for(lambda: not instance._thread.is_alive())
                    consider.assert_called_once()

    def test_command_scope_follows_member_and_room_without_expanding_authority(self):
        self.start()
        self.plugin("knowledge", "enable")
        self.plugin("chat_summary", "enable")
        self.assertIn("/总结", self.send("/help"))
        self.plugin("chat_summary", "save", include_rooms=[ROOM], settings={"sender_scope": "仅维护者"})
        self.assertNotIn("/总结", self.send("/help"))
        self.assertIn("/总结", self.send("/help", sender=OWNER))
        self.assertNotIn("/总结", self.send("/help", sender=OWNER, room=OFF))
        self.assertFalse(self.send("/总结群聊 20"))
        self.assertIn("sender_scope", {f["key"] for f in self.rows()["chat_summary"]["fields"]})
        self.assertNotIn("sender_scope", {f["key"] for f in self.rows()["image_generation"]["fields"]})
        for ids in ([], [ROOM], ["filehelper"]):
            with self.subTest(members=ids), self.assertRaises(ValueError):
                self.plugin("chat_summary", "save", settings={"sender_scope": "指定成员", "sender_ids": ids})
        self.assertNotIn("/总结", self.send("/help"))
        self.plugin("chat_summary", "save", settings={"sender_scope": "指定成员", "sender_ids": [FRIEND]})
        self.assertIn("/总结", self.send("/help"))
        self.assertNotIn("/总结", self.send("/help", sender=OWNER))
        self.assertNotIn("/总结", self.send("/help", room=OFF))
        with self.assertRaisesRegex(ValueError, "指令发送人"):
            self.plugin("image_generation", "save", settings={"sender_scope": "仅维护者"})

    def test_command_corrections_follow_the_live_menu_and_local_extensions(self):
        self.start()
        self.plugin("knowledge", "enable")
        self.assertIn("/help", self.send("/点个歌"))
        self.plugin("song_request", "save", include_rooms=[ROOM])
        self.plugin("song_request", "enable")
        self.assertIn("/点歌", self.send("/点个歌"))
        self.assertIn("/help", self.send("/点个歌", room=OFF))
        self.plugin("song_request", "disable")
        self.assertIn("/help", self.send("/点个歌"))

        src = self.host.temp / "local_demo"
        src.mkdir()
        (src / "__init__.py").write_text(
            'class Plugin:\n    def on_message(self, message, ctx):\n'
            '        if message.text == "/下班提醒":\n            ctx.reply(message, "本地插件已接收")\n', encoding="utf8")
        manifest = dict(name="local_demo", api="v1", version="1.0", commands={"/下班提醒": "查看下班提醒"},
                        admin_commands={"/清除排班": "管理排班"})
        (src / "plugin.json").write_text(json.dumps(manifest), encoding="utf8")
        self.host.api(dict(action="install", path=str(src), trusted=True))
        self.plugin("local_demo", "enable")
        self.assertIn("/下班提醒", self.send("/help"))
        count = len(self.host.target.inputs)
        self.assertEqual(self.send("/下班提醒"), "本地插件已接收")
        self.assertEqual(len(self.host.target.inputs), count)
        self.assertIn("/下班提醒", self.send("/下班提醒啦"))
        self.assertIn("/help", self.send("/清除排班啦"))
        self.assertIn("/清除排班", self.send("/清除排班啦", sender=OWNER))
        self.plugin("local_demo", "save", settings={"sender_scope": "仅维护者"})
        self.assertNotIn("/下班提醒", self.send("/help"))
        self.assertNotIn("/下班提醒", self.send("/下班提醒啦"))
        self.assertNotIn("本地插件已接收", self.send("/下班提醒"))
        self.assertEqual(self.send("/下班提醒", sender=OWNER), "本地插件已接收")
        self.plugin("local_demo", "save", settings={"sender_scope": "全部成员"})
        installed = self.host.m.directory / "local_plugins" / "local_demo"
        manifest.update(commands={"/未装入的命令": "新版本"})
        (installed / "plugin.json").write_text(json.dumps(manifest), encoding="utf8")
        (installed / "__init__.py").write_text("class Broken(:\n", encoding="utf8")
        with self.assertRaises(ValueError):
            self.plugin("local_demo", "reload")
        menu = self.send("/help")
        self.assertNotIn("/未装入的命令", menu)
        self.assertIn("/下班提醒", menu)
        self.assertIn("/下班提醒", self.send("/下班提醒啦"))
        self.assertEqual(self.send("/下班提醒"), "本地插件已接收")
        self.plugin("local_demo", "disable")
        self.assertIn("/help", self.send("/下班提醒啦"))

    def test_search_and_vision_follow_installed_services_and_release_their_cache(self):
        for name in ("web_search", "vision"):
            self.plugin(name, "save", include_rooms=[ROOM])
            self.plugin(name, "enable")
        self.start()
        chat = self.manager.records["mention_chat"]
        message = Message("查开馆时间", ROOM, sender_id=FRIEND, is_group=True)
        tools = chat.instance._tools(chat.context, message)
        search = self.manager.records["web_search"].context.magpie
        answer = SimpleNamespace(text="周五夜场开放")
        with patch.object(search, "search", return_value=answer) as lookup:
            self.assertEqual(tools.search("周五夜场").text, answer.text)
            lookup.assert_called_once()
        self.plugin("web_search", "disable")
        self.assertFalse(tools.search("周五夜场").ok)
        for feature in ("tools.search", "tools.vision"):
            with chat.context.service(feature, OFF) as inactive:
                self.assertIsNone(inactive)

        def inspect():
            with chat.context.service("tools.vision", ROOM) as vision:
                self.assertEqual(self.rows()["vision"]["borrowed"], 1)
                return vision.analyze_image("synthetic.png", "上面有啥", room=ROOM, md5="1" * 32,
                                            max_chars=200, timeout=1).text

        old = self.manager.records["vision"]
        with patch.object(old.context.magpie, "analyze_image", return_value=answer) as analyze:
            self.assertEqual([inspect(), inspect()], [answer.text, answer.text])
            analyze.assert_called_once()
        self.plugin("vision", "reload")
        self.assert_released(old)
        with patch.object(self.manager.records["vision"].context.magpie, "analyze_image",
                          return_value=SimpleNamespace(text="夜场七点开放")):
            self.assertEqual(inspect(), "夜场七点开放")
        self.assertIs(self.manager.records["mention_chat"], chat)

    def test_cold_policy_survives_hot_reload_without_restarting_chat(self):
        self.plugin("cold_reply", "save", include_rooms=[ROOM])
        self.plugin("cold_reply", "enable")
        self.start()
        chat = self.manager.records["mention_chat"]
        old = self.manager.records["cold_reply"]
        message = Message("提问", ROOM, sender_id=FRIEND, is_group=True)
        self.assertIn("已设置", self.send(f"/冷处理 {FRIEND} 5m", sender=OWNER))
        with chat.context.service("chat.cold", OFF) as disabled:
            self.assertIsNone(disabled)
        with chat.context.service("chat.cold", ROOM) as first:
            self.assertTrue(first.active(message))
        self.plugin("cold_reply", "reload")
        self.assert_released(old)
        with chat.context.service("chat.cold", ROOM) as second:
            self.assertIsNot(first, second)
            self.assertTrue(second.active(message))
        self.plugin("cold_reply", "disable")
        with chat.context.service("chat.cold", ROOM) as disabled:
            self.assertIsNone(disabled)
        self.plugin("cold_reply", "enable")
        self.assertIn("已解除", self.send(f"/冷处理 {FRIEND} 0m", sender=OWNER))
        with chat.context.service("chat.cold", ROOM) as restored:
            self.assertFalse(restored.active(message))
        self.assertIs(self.manager.records["mention_chat"], chat)

    def test_consumer_scope_and_dependency_refusals_follow_live_state(self):
        self.plugin("mention_chat", "save", include_rooms=[ROOM])
        for name in (*MENTION_FEATURES, "memory_recall", "voice_recognition"):
            self.plugin(name, "enable")
        self.plugin("proactive_chat", "save", exclude_rooms=[ROOM])
        self.plugin("proactive_chat", "enable")
        for mode in ("ready", "active"):
            if mode == "active":
                self.start()
            rows = self.rows()
            for name in MENTION_FEATURES:
                with self.subTest(mode=mode, plugin=name):
                    self.assertEqual(rows[name]["state"], mode)
                    self.assertEqual(rows[name]["dependencies"], ["艾特对话"])
                    self.assertEqual(rows[name]["effective_rooms"], [ROOM])
                    self.assertIn("艾特对话", rows[name]["scope_note"])
            for name in ("memory_recall", "voice_recognition"):
                self.assertFalse(rows[name]["dependencies"])
                self.assertCountEqual(rows[name]["effective_rooms"], [ROOM, OFF])
            with self.assertRaisesRegex(ValueError, "请先停用.*识图"):
                self.plugin("mention_chat", "disable")
            self.assertEqual(self.rows()["mention_chat"]["state"], mode)
        self.plugin("voice_reply", "save", exclude_rooms=[ROOM])
        self.assertFalse(self.rows()["voice_reply"]["effective_rooms"])
        self.assertNotIn("/语音", self.send("/help"))
        for name in MENTION_FEATURES:
            self.plugin(name, "disable")
        self.plugin("mention_chat", "disable")
        self.assertEqual(self.rows()["memory_recall"]["effective_rooms"], [OFF])
        with self.assertRaisesRegex(ValueError, "请先启用.*艾特对话"):
            self.plugin("vision", "enable")
        self.plugin("mention_chat", "enable")
        self.assertEqual(self.rows()["vision"]["state"], "disabled")
        self.assertFalse(self.manager.load_errors)

    def test_media_only_config_can_recover_without_changing_other_switches(self):
        self.host.m.store.set_enabled("mention_chat", False)
        self.host.m.store.set_enabled("song_request", True)
        self.plugin("voice_recognition", "enable")
        self.assertEqual(self.rows()["song_request"]["missing"], ["艾特对话"])
        self.start()
        song = self.rows()["song_request"]
        self.assertTrue(song["enabled"])
        self.assertFalse(song["active"])
        self.assertIn("艾特对话", song["error"])
        self.assertTrue(self.manager.is_active("voice_recognition"))
        self.plugin("mention_chat", "enable")
        self.assertIn("重载", self.rows()["song_request"]["error"])
        self.plugin("song_request", "reload")
        self.assertIn("/点歌", self.send("/help"))
        self.assertFalse(self.manager.load_errors)

    def test_tool_thresholds_cannot_silently_override_live_switches(self):
        self.host.m.store.set_plugin_options("mention_chat", {"tools": {"enabled": False}})
        self.plugin("vision", "enable")
        self.assertIn("enabled", self.rows()["vision"]["scope_note"])
        self.start()
        with self.assertRaisesRegex(ValueError, "分别开关联网搜索和识图"):
            self.plugin("mention_chat", "save", settings={"tools": {"enabled": False}})
        self.plugin("mention_chat", "save", settings={"tools": {"vision_threshold": .8}})
        self.assertFalse(self.rows()["vision"]["scope_note"])
        self.assertEqual(self.manager.records["mention_chat"].instance.tools["vision_threshold"], .8)

    def test_suspended_game_no_longer_swallows_a_mention_and_can_resume(self):
        self.start()
        self.plugin("idiom_chain", "enable")
        self.app.room_state.put(ROOM, "idiom_chain", current_game())
        mention = self.manager.records["mention_chat"]
        self.assertTrue(mention.instance.room_game(ROOM, mention.context))
        self.plugin("idiom_chain", "save", exclude_rooms=[ROOM])
        self.assertIn("一共六个", self.send("意味深长", mention=True))
        self.plugin("idiom_chain", "disable")
        self.assertIn("一共六个", self.send("意义重大", mention=True))
        self.plugin("idiom_chain", "save", exclude_rooms=[])
        self.plugin("idiom_chain", "enable")
        self.assertEqual(mention.instance.room_game(ROOM, mention.context)["current"], "一心一意")

    def test_generated_image_lives_in_instance_and_survives_backup_restore(self):
        self.start()
        self.plugin("image_generation", "enable")
        record = self.manager.records["image_generation"]
        client = record.instance.images._client
        content = {"type": "image", "mimeType": "image/png", "data": base64.b64encode(images.PNG).decode()}
        with patch.object(client.endpoint, "call_raw", return_value={"content": [content]}):
            saved = client.submit("模拟测试", filename="sample").path
        self.assertEqual(saved.parent, record.context.data_dir / "generated_images")
        self.assertTrue(saved.is_relative_to(self.host.m.directory))
        self.host.api({"action": "stop"})
        backup = self.host.api({"action": "backup"})
        saved.write_bytes(b"previous")
        restored = self.host.api({"action": "restore", "id": backup["id"]})
        self.assertEqual(saved.read_bytes(), images.PNG)
        self.host.api({"action": "restore", "id": restored["rollback"]})
        self.assertEqual(saved.read_bytes(), b"previous")


class ConversationFeatures(TestCase):
    def test_proactive_chat_ignores_paused_game(self):
        f = proactive.PluginTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.plugin.room_state = Mock()
        f.plugin.room_state.get.return_value = current_game()
        f.ctx.feature_enabled.return_value = True
        self.assertFalse(f.consider())
        f.ctx.feature_enabled.return_value = False
        self.assertTrue(f.consider())

    def test_image_edit_must_not_inspect_candidates_when_vision_is_off(self):
        f = images.ImageGenerationTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.addCleanup(f.tearDown)
        allowed = {"tools.image", "memory.recall"}
        ctx = f.ctx
        ctx._managed_features = True
        ctx._feature_options = lambda name, *, room: {} if name in allowed else None
        f.portrait(f.knowledge.entity(images.ROOM, "小岚", pinned=True))
        f.reference_fixture("first")
        f.reference_fixture("second")
        decisions = [{"小岚": {"E1": 1}, "任务范围": {"direct": 1, "plan": 0}}, {"小岚": {"inspect": 1}}]
        with (patch.object(ctx.jev, "choices", side_effect=decisions),
              patch.object(ctx.magpie, "analyze_image") as inspect):
            f.plugin.on_message(f.message("/生图 小岚要用我发的两张里的背影照画头像"), ctx)
            f.wait_done()
        inspect.assert_not_called()
        self.assertFalse(f.server.calls)
        self.assertIn("引用", f.backend.texts[-1][1])
