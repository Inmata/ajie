"""管理台从同一实例按页读取增量。只使用临时目录、回环 HTTP 和合成插件。"""
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_framework import wait_for
from ajie.management import Management
from ajie.server import serve
from wxbot_framework.plugin_engine.manager import PluginManager
from wxbot_framework.sdk import ServiceFacade


def cursors(state):
    return {key: str(state[key]) for key in ("profile", "plugin_version", "log_version")}


class LiveTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.m = Management(self.root / "instance", root=self.root)
        self.addCleanup(self.m.close)

    def plugin(self):
        source = self.root / "demo"
        source.mkdir()
        (source / "plugin.json").write_text('{"name":"demo","version":"1.0"}', encoding="utf-8")
        (source / "__init__.py").write_text(
            "class Plugin:\n"
            "    pending = False\n"
            "    def has_pending_callbacks(self): return self.pending\n"
            "    def on_message(self, message, ctx): pass\n", encoding="utf-8")
        self.m.action({"action": "install", "path": str(source), "trusted": True})

    def test_http_liveness_uses_session_and_only_the_current_view(self):
        (self.root / "index.html").write_text("test", encoding="utf-8")
        server = self.enterContext(serve(self.m, assets=self.root))
        headers = {}

        def read(path, status=200):
            client = HTTPConnection(server.address, timeout=3)
            try:
                client.request("GET", path, headers=headers)
                response = client.getresponse()
                self.assertEqual(response.status, status)
                return json.loads(response.read())
            finally:
                client.close()

        read("/api/live", 401)
        headers["X-Ajie-Token"] = server.token
        read("/api/live?view=invalid", 400)
        state = read("/api/state")
        headers.update({"X-Ajie-Profile": str(state["profile"]), "X-Ajie-Plugins": str(state["plugin_version"]),
                        "X-Ajie-Logs": str(state["log_version"])})
        with patch.object(self.m.store, "load", wraps=self.m.store.load) as read_config, \
                patch.object(PluginManager, "discover", autospec=True, side_effect=PluginManager.discover) as scan:
            basic = read("/api/live")
            for key in ("running", "connected", "theme", "revision", "restart_required"):
                self.assertEqual(basic[key], state[key])
            self.assertFalse({"config", "fields", "avatar", "tasks", "logs", "learning", "backups", "plugins"} & basic.keys())
            for view, keys in {"home": {"metrics", "tasks"}, "tasks": {"metrics", "tasks"},
                               "rooms": {"groups", "learning"}, "memory": {"groups", "learning"},
                               "media": {"transcription"}, "backups": {"backups"}, "logs": set(), "plugins": set()}.items():
                result = read("/api/live?view=" + view)
                self.assertEqual(result.keys() - basic.keys() - {"log_version"}, keys, view)
            read_config.assert_not_called()
            scan.assert_not_called()
            read("/api/state")
            scan.assert_called_once()

    def test_log_and_profile_versions_are_per_window(self):
        state = self.m.state()
        self.m.log.write("新事件")
        changed = self.m.state("logs", **cursors(state))
        self.assertEqual(changed["logs"][0]["message"], "新事件")
        self.assertNotIn("logs", self.m.state("logs", **cursors(changed)))
        self.assertEqual(self.m.state("logs", **cursors(state))["logs"], changed["logs"])
        self.m.store.apply(state["revision"], {"persona.name": "示例名字"})
        refreshed = self.m.state("status", **cursors(state))
        self.assertNotEqual(refreshed["revision"], state["revision"])
        self.assertEqual(refreshed["config"]["persona.name"], "示例名字")
        self.assertNotIn("config", self.m.state("status", **cursors(refreshed)))
        (self.m.directory / "avatar.png").write_bytes(b"sample")
        photo = self.m.state("home", **cursors(refreshed))
        self.assertTrue(photo["avatar"].startswith("data:image/png;base64,"))
        self.m.action({"action": "avatar", "data": ""})
        self.assertEqual(self.m.state("status", **cursors(photo))["avatar"], "")

    def test_install_and_remove_refresh_another_window(self):
        initial = self.m.state()
        self.plugin()
        installed = self.m.state("plugins", **cursors(initial))
        self.assertTrue(any(p["name"] == "demo" for p in installed["plugins"]))
        self.m.action({"action": "plugin", "name": "demo", "op": "remove"})
        after = self.m.state("plugins", **cursors(installed))
        self.assertFalse(any(p["name"] == "demo" for p in after["plugins"]))

    def test_record_counts_do_not_scan_and_pending_callbacks_stay_visible(self):
        self.plugin()
        manager = PluginManager(self.root / "plugins", self.m.store, ServiceFacade(), {"text.receive", "text.send"})
        self.addCleanup(manager.shutdown)
        self.assertTrue(manager.enable("demo")["ok"])
        record = manager.records["demo"]
        app = SimpleNamespace(plugins=manager, _connection_ready=True, _last_connection_error="", memory_worker=None,
                              transcription=(0, ""))
        with patch.object(type(self.m.runtime), "running", True), patch.object(self.m.runtime, "app", app), \
                patch.object(manager, "discover", wraps=manager.discover) as scan:
            state = self.m.state()
            record.handled += 3
            for _ in range(4):
                current = self.m.state("plugins", **cursors(state))
                self.assertNotIn("plugins", current)
                self.assertEqual(current["plugin_counts"]["demo"]["handled"], 3)
            scan.assert_called_once()
            record.instance.pending = True
            busy = self.m.state("plugins", **cursors(state))
            self.assertEqual(next(p["state"] for p in busy["plugins"] if p["name"] == "demo"), "busy")
            self.assertNotIn("config", busy)
            current = {**state, **busy}
            self.assertNotIn("plugins", self.m.state("plugins", **cursors(current)))
            record.instance.pending = False
            done = self.m.state("plugins", **cursors(current))
            self.assertEqual(next(p["state"] for p in done["plugins"] if p["name"] == "demo"), "active")
            self.assertEqual(scan.call_count, 3)

            record.instance.pending = True
            result = self.m.action({"action": "plugin", "name": "demo", "op": "disable"})
            self.assertIn("自动停用", result["message"])
            stopping = self.m.state("plugins", **cursors({**current, **done}))
            item = next(p for p in stopping["plugins"] if p["name"] == "demo")
            self.assertEqual((item["state"], item["active"], item["enabled"]), ("draining", False, False))
            record.instance.pending = False
            wait_for(lambda: "demo" not in manager.records)
            finished = self.m.state("plugins", **cursors({**current, **done, **stopping}))
            self.assertEqual(next(p["state"] for p in finished["plugins"] if p["name"] == "demo"), "disabled")
