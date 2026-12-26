"""用实际图像插件和临时成员库验证服务的启停与后台任务归属。"""
import json
import shutil
import time
from test_framework import wait_for
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import test_plugin_engine as engine
from support.empty_database import empty_database
from wxbot_framework.conversation.members import MemberStore
from wxbot_framework.plugin_engine.manager import PluginManager
from wxbot_framework.sdk import Message


class ImageProviderTests(TestCase):
    def setUp(self):
        case = engine.EngineTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.plugin("mention_chat", provides=["chat.mention"])
        shutil.copytree(engine.ROOT / "plugins/image_generation", case.official / "image_generation")
        config = case.root / "members.json"
        (case.root / "members.db").write_bytes(empty_database())
        config.write_text(json.dumps({"database_file": "members.db", "history_enabled": True,
                                      "daily_clear": False, "groups": {engine.ROOM: []}}), encoding="utf-8")
        self.members = MemberStore(config, "wxid_robot")
        self.members.initialize()
        self.addCleanup(self.members.close)
        self.models = case.root / "llm_config.json"
        self.models.write_text("{}", encoding="utf-8")
        case.store.save({"ajie_version": 1, "history_enabled": self.members.history_enabled,
                         "plugins": {"image_generation": {"enabled": True}}})
        self.manager = PluginManager(case.official, case.store, case.manager.service,
                                     {"text.receive", "group.image.send"}, member_store=self.members)
        self.addCleanup(self.manager.shutdown)
        for result in self.manager.reload():
            self.assertTrue(result["ok"], result["error"])
        self.record = self.manager.records["image_generation"]
        self.caller = self.manager.records["mention_chat"].context
        self.message = Message("/生图 海边", engine.ROOM, sender_id="wxid_member", is_group=True,
                               sequence=1, session_id="offline")
        self.members.record(self.message)

    def test_live_service_owns_profiles_output_and_worker_lifetime(self):
        with self.caller.service("tools.image", engine.ROOM) as original:
            profiles = original.profiles(self.members.conversation_snapshot(self.message))
            self.assertIs(profiles.ctx, self.record.context)
            self.assertEqual(original._client.output_dir, self.record.context.data_dir / "generated_images")
            self.assertTrue(original._thread.is_alive())
        self.models.write_text('{"magpie_tools":false}', encoding="utf-8")
        self.assertFalse(self.manager.reload("image_generation")[0]["ok"])
        with self.caller.service("tools.image", engine.ROOM) as current:
            self.assertIs(current, original)
        self.models.write_text("{}", encoding="utf-8")
        self.assertTrue(self.manager.reload("image_generation")[0]["ok"])
        self.assertFalse(original._thread.is_alive())
        self.assertTrue(self.record.instance.status.queue.stopped.is_set())
        with self.caller.service("tools.image", engine.ROOM) as replacement:
            self.assertIsNot(replacement, original)
            self.assertTrue(replacement._thread.is_alive())
        self.assertTrue(self.manager.disable("image_generation")["ok"])
        self.assertFalse(replacement._thread.is_alive())
        with self.caller.service("tools.image", engine.ROOM) as absent:
            self.assertIsNone(absent)

    def test_async_render_and_status_each_prevent_switch_after_borrow_ends(self):
        self.record.context._jev = SimpleNamespace(choice=lambda *a, **kw: {"direct": 1})
        provider = self.record.instance
        rendering, release_render = Event(), Event()
        notifying, release_notice = Event(), Event()

        def render(prompt, **options):
            rendering.set()
            release_render.wait(5)
            raise TimeoutError("合成的绘图服务超时")

        def compose(message, ctx, facts, **options):
            if "结果" in facts:
                notifying.set()
                release_notice.wait(5)
            return ""

        with (patch.object(provider.images._client, "submit", render),
              patch.object(provider.status, "compose", compose)):
            try:
                with self.caller.service("tools.image", engine.ROOM) as images:
                    self.assertTrue(images.request(self.message, self.caller, "海边"))
                self.assertTrue(rendering.wait(2))
                self.assertEqual(self.manager.disable("image_generation")["state"], "draining")
                with self.caller.service("tools.image", engine.ROOM) as later:
                    self.assertIsNone(later)
                self.assertFalse(self.manager.records["mention_chat"].busy())
                release_render.set()
                self.assertTrue(notifying.wait(2))
                self.wait_idle(provider.images)
                self.assertTrue(self.manager.reload("image_generation")[0]["busy"])
            finally:
                release_render.set()
                release_notice.set()
            self.wait_idle(provider.status)
        wait_for(lambda: "image_generation" not in self.manager.records)

    def test_draining_completes_render_and_next_members_queued_image(self):
        self.record.context._jev = SimpleNamespace(choice=lambda *a, **kw: {"direct": 1})
        images = self.record.instance.images
        other = Message("/生图 夕阳", engine.ROOM, sender_id="wxid_second", is_group=True,
                        sequence=2, session_id="offline")
        self.members.record(other)
        rendering, release = Event(), Event()
        sent = []

        def render(prompt, **options):
            rendering.set()
            release.wait(5)
            return SimpleNamespace(path=images._client.output_dir / options["filename"], task_id="offline")

        def deliver(room, path, *, delivery_guard, **options):
            with delivery_guard():
                sent.append((room, path))
                return True

        with (patch.object(images._client, "submit", render),
              patch.object(self.manager.service, "send_image", deliver),
              patch.object(self.record.instance.status, "compose", return_value="")):
            try:
                with self.caller.service("tools.image", engine.ROOM) as borrowed:
                    self.assertTrue(borrowed.request(self.message, self.caller, "海边"))
                    self.assertTrue(rendering.wait(2))
                    self.assertTrue(borrowed.request(other, self.caller, "夕阳"))
                self.assertEqual(self.manager.disable("image_generation")["state"], "draining")
            finally:
                release.set()
            wait_for(lambda: "image_generation" not in self.manager.records)
            self.assertEqual([room for room, _ in sent], [engine.ROOM, engine.ROOM])
            self.assertNotEqual(sent[0][1], sent[1][1])

    def wait_idle(self, worker):
        deadline = time.monotonic() + 2
        while worker.busy() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertFalse(worker.busy())
