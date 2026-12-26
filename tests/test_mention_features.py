"""插件宿主按群调整能力后，同一插件实例的下一条消息使用新配置。"""
from time import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import test_image_generation as images
import test_web_search_contract as web
import test_maintenance as maintenance
import test_plugin_engine as engine
from plugins.mention_chat import COLD_COMMAND, IMAGE_COMMAND, Plugin, VOICE_COMMAND, VOICE_READ_COMMAND
from plugins.voice_reply.voice import VoiceReply
from support.media import bind_media
from wxbot_framework.app.ingress import MessageIngress
from wxbot_framework.conversation import cold_state
from wxbot_framework.conversation.room_state import RoomStateStore
from wxbot_framework.plugin_engine.context import PluginContext
from wxbot_framework.plugin_engine.manager import PluginManager


class ColdIngressTests(TestCase):
    def setUp(self):
        f = self.chat = maintenance.MaintenanceTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.addCleanup(f.tearDown)
        plugins = engine.EngineTests()
        plugins.setUp()
        self.addCleanup(plugins.doCleanups)
        plugins.plugin("ordinary")
        plugins.plugin("mention", engine.BASIC.replace("class Plugin:", "class Plugin:\n    handles_cold_messages = True"),
                       provides=["chat.mention"])
        plugins.plugin("quiet", engine.PASSIVE, provides=["chat.cold"])
        plugins.store.save({"ajie_version": 1, "plugins": {}})
        self.rooms = RoomStateStore(f.store)
        self.rooms.put(maintenance.ROOM, cold_state.FEATURE, {maintenance.OTHER: {"until": time() + 3600}})
        self.manager = PluginManager(plugins.official, plugins.store, f.service, {"text.receive"},
                                     room_state_store=self.rooms, member_store=f.store)
        self.addCleanup(self.manager.shutdown)
        self.manager.reload()
        self.router = maintenance.MaintenanceRouter(maintenance.MaintenanceService(f.kb()), f.service)
        self.addCleanup(self.router.close)
        self.ingress = MessageIngress(SimpleNamespace(config=plugins.store.load(), plugins=self.manager,
                                      members=f.store, room_state=self.rooms, maintenance_router=self.router))
        self.sequence = 0

    def check_routing(self, cold):
        self.sequence += 2
        self.ingress.submit(self.chat.message("/help", sender=maintenance.OTHER, sequence=self.sequence))
        self.assertEqual(self.router.queue.empty(), cold)
        if not cold:
            self.chat.backend.sent.clear()
            self.router.process(self.router.queue.get_nowait())
            self.assertTrue(self.chat.backend.sent)
            self.assertIn("/人格", "".join(row[1] for row in self.chat.backend.sent))
        ordinary = self.manager.records["ordinary"]
        ordinary.instance.calls.clear()
        self.manager.dispatch(self.chat.message("普通消息", sender=maintenance.OTHER, sequence=self.sequence + 1))
        for record in self.manager.records.values():
            record.queue.join()
        self.assertEqual(ordinary.instance.calls, [] if cold else ["普通消息"])

    def test_both_capabilities_must_be_active_and_allowed_in_the_room(self):
        self.check_routing(True)
        for plugin in ("quiet", "mention"):
            for off, restore in (({"enabled": False}, {"enabled": True}),
                                 ({"exclude_rooms": [maintenance.ROOM]}, {"exclude_rooms": []})):
                with self.subTest(plugin=plugin, off=off):
                    self.assertTrue(self.manager.configure(plugin, off)["ok"])
                    self.check_routing(False)
                    self.assertTrue(self.manager.configure(plugin, restore)["ok"])
                    self.check_routing(True)
        self.assertIn(maintenance.OTHER, self.rooms.get(maintenance.ROOM, cold_state.FEATURE))


class FeatureTests(TestCase):
    def setUp(self):
        h = self.h = web.SearchContracts()
        h.setUp()
        self.addCleanup(h.doCleanups)
        f = h.f
        self.allowed = set()

        def feature(name, *, room):
            self.assertEqual(room, web.ROOM)
            return {} if name in self.allowed else None

        ctx = PluginContext("mention_chat", {}, f.service, f.ctx.capabilities, member_store=f.members,
                            feature_options=feature, managed_features=True)
        ctx._magpie, ctx._jev, ctx._llm = h.web, h.model, h.model
        bind_media(ctx)
        f.ctx = ctx

    def test_memory_disabled_still_answers_and_search_can_return_without_reload(self):
        h = self.h
        h.public_turn("图书馆 周五 开放公告", web.OPEN)
        h.model.topics = ((web.OPEN, web.OPEN),)
        h.model.local = True
        prompts = []
        write = h.model.complete_text

        def capture(system, payload, **options):
            prompts.append(system)
            return write(system, payload, **options)

        h.model.complete_text = capture
        h.say("帮我核实图书馆周五开放的公告。")
        self.assertFalse(h.web.queries)
        self.assertFalse(h.model.plan_inputs)
        self.assertTrue(h.answers())
        self.assertIn("本群当前关闭了", prompts[0])
        self.assertIn("查档和翻历史记录", prompts[0])
        self.allowed.add("tools.search")
        h.say("请再查一次图书馆官网的周五公告。")
        self.assertTrue(h.web.queries)
        self.assertIn(web.OPEN, h.answers()[-1])

    def test_disabled_media_commands_and_cold_state_do_not_reach_handlers(self):
        h = self.h
        plugin, ctx = h.f.plugin, h.f.ctx
        songs, voice = Mock(), Mock()
        cold = Mock()
        cold.active.return_value = False
        bind_media(ctx, songs=songs, voice=voice, cold=cold)
        for command in (IMAGE_COMMAND+" 画小熊", "/点歌", "/想听清单", VOICE_READ_COMMAND+" 你好",
                        COLD_COMMAND+" 甲 5m"):
            plugin.on_message(h.f.message(command), ctx)
        h.flush()
        self.assertFalse(h.f.server.calls)
        self.assertFalse(h.f.backend.images)
        self.assertFalse(songs.mock_calls)
        self.assertFalse(voice.mock_calls)
        self.assertFalse(cold.mock_calls)
        self.assertFalse(h.model.plan_inputs)
        self.allowed.add("media.song")
        plugin.on_message(h.f.message("/想听清单"), ctx)
        songs.show_wishes.assert_called_once()
        self.assertFalse(voice.mock_calls)

    def test_disabled_action_not_offered_to_context_judge(self):
        h = self.h
        seen = []
        choose = h.model.choices

        def record(state, questions, **kwargs):
            if "next" in questions:
                seen.append(set(questions["next"][1]))
            return choose(state, questions, **kwargs)

        h.model.choices = record
        h.seed("今天的活动主题是拼图")
        h.say("活动主题是什么？")
        self.assertTrue(seen)
        self.assertFalse({"create", "edit", "song", "song_list", "song_any"} & seen[0])
        self.allowed.add("media.song")
        h.say("活动主题我知道了，曲库里有些什么？")
        self.assertIn("song", seen[-1])
        self.assertNotIn("create", seen[-1])

    def test_voice_starts_once_on_first_enabled_use_with_the_host_resource_directory(self):
        f = self.h.f
        f.ctx.capabilities = frozenset({"voice.send"})
        plugin = Plugin()
        voice = VoiceReply(media_paths=f.ctx.media_paths)
        bind_media(f.ctx, voice=voice)
        self.addCleanup(voice.close)
        plugin.on_load(f.ctx)
        self.addCleanup(plugin.on_unload, f.ctx)
        with (patch("plugins.voice_reply.voice.LocalVoice.available_voices", return_value=()),
              patch.object(voice, "start", wraps=voice.start) as start,
              patch.object(voice, "command", wraps=voice.command) as command):
            plugin.on_message(f.message(VOICE_COMMAND), f.ctx)
            start.assert_not_called()
            self.allowed.add("media.voice")
            for _ in range(2):
                plugin.on_message(f.message(VOICE_COMMAND), f.ctx)
            start.assert_called_once_with(f.ctx.logger, directory=f.ctx.media_paths.get("voice"))
            self.assertEqual(command.call_count, 2)


class ImageControlsTests(TestCase):
    def test_enabling_image_does_not_grant_archive_access_or_vision(self):
        f = images.ImageGenerationTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.addCleanup(f.tearDown)
        allowed = set()
        ctx = f.ctx
        ctx._managed_features = True
        ctx._feature_options = lambda name, *, room: {} if name in allowed else None
        plans = []
        complete = ctx._llm.complete_json

        def inspect_plan(system, payload, **options):
            plans.append((system, payload))
            return complete(system, payload, **options)

        ctx._llm.complete_json = inspect_plan
        f.plugin.on_message(f.message(), ctx)
        f.wait_done()
        self.assertFalse(f.server.calls)
        allowed.add("tools.image")
        f.plugin.on_message(f.message("/生图 三只松鼠"), ctx)
        f.wait_done()
        self.assertEqual(f.backend.images, [(images.ROOM, images.PNG)])
        self.assertTrue(plans)
        for system, payload in plans:
            self.assertNotIn("read_profile", system + payload)
            self.assertNotIn("inspect_image", system + payload)
            self.assertNotIn("find_images", system + payload)
        self.assertFalse(any(row["name"] == "analyze_image" for row in f.server.calls))
