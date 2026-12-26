"""在临时插件目录内验证服务的借用、切换和资源释放。"""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest import TestCase

import test_plugin_engine as engine
from test_plugin_engine import ROOM, OTHER
from test_framework import wait_for
from wxbot_framework.sdk import Message, PluginContext


PROVIDER = """class Plugin:
    def on_load(self, ctx):
        self.closed = False
        ctx.provide("demo.render", self.render)
        ctx.provide("demo.state", self)
    def render(self, text):
        if self.closed:
            raise RuntimeError("服务已释放")
        return "甲" + text
    def on_unload(self, ctx):
        self.closed = True
"""
FEATURES = ["demo.render", "demo.state"]
CONSUMER = """class Plugin:
    def on_load(self, ctx):
        self.results = []
    def on_message(self, message, ctx):
        with ctx.service("demo.render", message.chat_id) as render:
            self.results.append(render(message.text) if render else None)
"""


class PluginServiceTests(TestCase):
    def setUp(self):
        case = engine.EngineTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.case, self.manager = case, case.manager
        case.plugin("chat", CONSUMER, provides=["chat.mention"])
        self.assertTrue(self.manager.enable("chat")["ok"])
        self.consumer = self.manager.records["chat"]
        self.ctx = self.consumer.context

    def request(self, room=ROOM):
        self.manager.dispatch(Message("稿", room, is_group=True))
        self.consumer.queue.join()
        return self.consumer.instance.results[-1]

    def test_same_consumer_gets_live_provider_by_room_and_keeps_old_service_on_failure(self):
        self.assertIsNone(self.request())
        source = self.case.plugin("renderer", PROVIDER, provides=FEATURES)
        self.assertTrue(self.manager.configure("renderer", {"include_rooms": [ROOM]})["ok"])
        self.assertEqual(self.request(), "甲稿")
        self.assertIsNone(self.request(OTHER))
        with self.ctx.service("demo.state", ROOM) as old:
            self.assertFalse(old.closed)
        replacement = PROVIDER.replace("甲", "乙")
        broken = replacement.replace("    def render", '        raise RuntimeError("加载中断")\n    def render')
        (source / "__init__.py").write_text(broken, encoding="utf-8")
        self.assertFalse(self.manager.reload("renderer")[0]["ok"])
        self.assertFalse(old.closed)
        self.assertEqual(self.request(), "甲稿")
        (source / "__init__.py").write_text(replacement, encoding="utf-8")
        self.assertTrue(self.manager.reload("renderer")[0]["ok"])
        self.assertTrue(old.closed)
        self.assertEqual(self.request(), "乙稿")
        self.assertTrue(self.manager.configure("renderer", {"include_rooms": [], "exclude_rooms": [ROOM]})["ok"])
        self.assertIsNone(self.request())
        self.assertEqual(self.request(OTHER), "乙稿")
        self.assertTrue(self.manager.disable("renderer")["ok"])
        self.assertIsNone(self.request(OTHER))
        self.assertIs(self.manager.records["chat"], self.consumer)

    def test_unregistered_features_and_room_exclusions_do_not_grant_access(self):
        self.case.plugin("renderer", PROVIDER, provides=FEATURES + ["demo.absent"])
        self.assertTrue(self.manager.enable("renderer")["ok"])
        self.assertTrue(self.manager.configure("chat", {"exclude_rooms": [OTHER]})["ok"])
        ctx = self.manager.records["chat"].context
        offline = PluginContext("replay", {}, None, ())
        self.assertTrue(ctx.has_feature("demo.absent", room=ROOM))
        for borrow in (ctx.service("demo.absent", ROOM), ctx.service("demo.state", OTHER),
                       offline.service("demo.state", ROOM)):
            with borrow as service:
                self.assertIsNone(service)
                self.assertFalse(self.case.row("renderer")["busy"])
        with self.assertRaisesRegex(ValueError, "on_load"):
            self.manager.records["renderer"].context.provide("demo.absent", object())

    def test_invalid_registration_is_rejected_before_publishing(self):
        for bad in ('ctx.provide("undeclared", self)', 'ctx.provide("demo.state", None)',
                    'ctx.provide("demo.render", self)'):
            with self.subTest(bad=bad):
                source = PROVIDER.replace('ctx.provide("demo.state", self)', bad)
                self.case.plugin("renderer", source, provides=FEATURES)
                self.assertFalse(self.manager.enable("renderer")["ok"])
                self.assertIsNone(self.request())

    def test_borrow_blocks_only_provider_even_with_overlapping_calls_and_exception(self):
        source = self.case.plugin("renderer", PROVIDER, folder=self.case.root / "input", provides=FEATURES)
        self.assertTrue(self.manager.install(source, trusted=True)["ok"])
        self.assertTrue(self.manager.enable("renderer")["ok"])
        self.case.plugin("other")

        def concurrent_call():
            with self.assertRaisesRegex(RuntimeError, "调用中断"):
                with self.ctx.service("demo.render", ROOM) as render:
                    self.assertEqual(render("稿"), "甲稿")
                    raise RuntimeError("调用中断")
            self.assertTrue(self.case.row("renderer")["busy"])
            self.assertFalse(self.case.row("chat")["busy"])
            self.assertTrue(self.manager.enable("other")["ok"])
            self.assertEqual(self.request(), "甲稿")
            self.assertTrue(self.manager.disable("other")["ok"])
            self.assertEqual(self.manager.disable("renderer")["state"], "draining")
            self.assertIsNone(self.request())
            for result in (self.manager.enable("renderer"), self.manager.reload("renderer")[0],
                           self.manager.update("renderer", source, trusted=True), self.manager.uninstall("renderer")):
                self.assertEqual(result["state"], "busy")

        with ThreadPoolExecutor(1) as pool:
            with self.ctx.service("demo.state", ROOM) as provider:
                pool.submit(concurrent_call).result(timeout=5)
                self.assertFalse(provider.closed)
        wait_for(lambda: self.case.row("renderer")["state"] == "disabled")
        self.assertTrue(provider.closed)
        self.assertTrue(self.manager.uninstall("renderer")["ok"])
        self.assertTrue(provider.closed)
        self.assertIsNone(self.request())

    def waiting_provider(self):
        self.manager.service.preparing = Event()
        self.manager.service.resume = Event()
        return PROVIDER.replace("甲", "乙").replace("    def render", """        ctx._service.preparing.set()
        ctx._service.resume.wait(5)
    def render""")

    def test_service_acquired_during_preparation_prevents_commit(self):
        self.case.plugin("renderer", PROVIDER, provides=FEATURES)
        self.assertTrue(self.manager.enable("renderer")["ok"])
        self.case.plugin("renderer", self.waiting_provider(), provides=FEATURES)
        with ThreadPoolExecutor(1) as pool:
            reload = pool.submit(self.manager.reload, "renderer")
            try:
                self.assertTrue(self.manager.service.preparing.wait(2))
                with self.ctx.service("demo.render", ROOM) as render:
                    self.manager.service.resume.set()
                    self.assertEqual(reload.result(timeout=2)[0]["state"], "busy")
                    self.assertEqual(render("稿"), "甲稿")
            finally:
                self.manager.service.resume.set()
        self.assertEqual(self.request(), "甲稿")

    def test_local_update_pauses_borrowing_until_old_package_is_restored(self):
        folder = self.case.root / "input"
        source = self.case.plugin("renderer", PROVIDER, folder=folder, provides=FEATURES)
        self.assertTrue(self.manager.install(source, trusted=True)["ok"])
        self.assertTrue(self.manager.enable("renderer")["ok"])
        broken = self.waiting_provider().replace("    def render", '        raise RuntimeError("更新失败")\n    def render')
        self.case.plugin("renderer", broken, folder=folder, provides=FEATURES)
        with ThreadPoolExecutor(1) as pool:
            update = pool.submit(self.manager.update, "renderer", source, trusted=True)
            try:
                self.assertTrue(self.manager.service.preparing.wait(2))
                with self.ctx.service("demo.render", ROOM) as unavailable:
                    self.assertIsNone(unavailable)
            finally:
                self.manager.service.resume.set()
            self.assertEqual(update.result(timeout=2)["state"], "failed")
        self.assertEqual(self.request(), "甲稿")
        self.assertTrue(self.manager.reload("renderer")[0]["ok"])
        self.assertEqual(self.request(), "甲稿")

    def test_busy_chat_without_voice_borrow_does_not_prevent_voice_switch(self):
        self.case.plugin("speaker", PROVIDER.replace("demo.render", "media.voice"),
                         provides=["media.voice", "demo.state"])
        self.consumer.ready.clear()
        try:
            self.manager.dispatch(Message("文字", ROOM, is_group=True))
            self.assertTrue(self.consumer.busy())
            self.assertTrue(self.manager.enable("speaker")["ok"])
            with self.ctx.service("media.voice", ROOM) as speak:
                self.assertEqual(speak("稿"), "甲稿")
                self.assertEqual(self.manager.disable("speaker")["state"], "draining")
                self.assertEqual(speak("稿"), "甲稿")
            wait_for(lambda: self.case.row("speaker")["state"] == "disabled")
        finally:
            self.consumer.ready.set()
        self.consumer.queue.join()
        self.assertEqual(self.consumer.instance.results, [None])

    def test_shutdown_waits_for_borrower_before_releasing_resources(self):
        self.case.plugin("renderer", PROVIDER, provides=FEATURES)
        self.assertTrue(self.manager.enable("renderer")["ok"])
        record = self.manager.records["renderer"]
        with ThreadPoolExecutor(1) as pool:
            with self.manager.borrow_service("demo.state", ROOM) as provider:
                shutdown = pool.submit(self.manager.shutdown)
                self.assertTrue(record.stop_event.wait(2))
                with self.manager.borrow_service("demo.state", ROOM) as unavailable:
                    self.assertIsNone(unavailable)
                self.assertEqual(provider.render("稿"), "甲稿")
            self.assertEqual(shutdown.result(timeout=2), [])
        self.assertTrue(provider.closed)
