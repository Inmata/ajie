"""动态插件的文件、配置和消息切换。全部连接只指向测试临时目录。"""
from __future__ import annotations

import json
import logging
import os
import py_compile
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from support.recyclable_tempdir import RecyclableTemporaryDirectory
from test_framework import wait_for

from wxbot_framework.app.control import RuntimeControl
from wxbot_framework.app.maintenance import MaintenanceService
from wxbot_framework.authorization import LOCAL_EDITOR
from wxbot_framework.config import ConfigStore
from wxbot_framework.conversation.members import MemberStore
from wxbot_framework.memory.knowledge import KnowledgeStore
from wxbot_framework.plugin_engine.manager import PluginManager
from wxbot_framework.sdk import Message, ServiceFacade

ROOT = Path(__file__).resolve().parent.parent
SCRATCH = ROOT / ".runtime/tests"
ROOM = "123@chatroom"
OTHER = "456@chatroom"
BASIC = """class Plugin:
    def on_load(self, ctx):
        self.calls = []
    def on_message(self, message, ctx):
        self.calls.append(message.text)
"""
PASSIVE = "class Plugin:\n    pass\n"


class BlockableStore(ConfigStore):
    blocked = False

    def save(self, data):
        if self.blocked:
            raise OSError("测试写入失败")
        return super().save(data)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(logging.disable, logging.root.manager.disable)
        logging.disable(logging.CRITICAL)
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(RecyclableTemporaryDirectory(dir=SCRATCH))).resolve()
        self.official = self.root / "plugins"
        self.official.mkdir()
        self.store = BlockableStore(self.root / "bot_config.json")
        self.store.save({"plugins": {}})
        self.manager = PluginManager(self.official, self.store, ServiceFacade(), {"text.receive", "text.send"})
        self.addCleanup(self.manager.shutdown)

    def plugin(self, name, source=BASIC, *, folder=None, **manifest):
        directory = (folder or self.official) / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "__init__.py").write_text(source, encoding="utf-8")
        (directory / "plugin.json").write_text(json.dumps({"name": name, **manifest}), encoding="utf-8")
        return directory

    def row(self, name):
        return next(row for row in self.manager.status() if row["name"] == name)

    def test_maintenance_reports_actual_failed_and_missing_results_without_exception_details(self):
        path = self.root / "members.json"
        path.write_text(json.dumps({"database_file": "db.sqlite3", "history_enabled": True,
                                    "owner_wxid": None, "groups": {ROOM: []}}), encoding="utf-8")
        members = MemberStore(path, "wxid_bot")
        self.addCleanup(members.close)
        control = RuntimeControl(SimpleNamespace(plugins=self.manager, config=self.store.load()))
        service = MaintenanceService(KnowledgeStore(members), control=control)
        self.plugin("working")
        self.plugin("broken")
        self.manager.reload()
        self.plugin("broken", "raise RuntimeError('private-config-details')")
        text = service.execute("插件 重载", LOCAL_EDITOR)
        self.assertIn("working 已启用，运行中", text)
        self.assertIn("broken 失败，已启用，运行中", text)
        self.assertNotIn("private-config-details", text)
        self.assertIn("broken 失败", service.execute("插件 列表", LOCAL_EDITOR))
        self.assertIn("未找到插件", service.execute("插件 重载 absent", LOCAL_EDITOR))
        self.assertIn("已停用，未运行", service.execute("插件 停用 broken", LOCAL_EDITOR))
        self.assertIn("失败，已停用，未运行", service.execute("插件 启用 broken", LOCAL_EDITOR))
        self.assertFalse(self.store.load()["plugins"]["broken"]["enabled"])

    def slow_plugin(self):
        self.plugin("slow", """import threading
class Plugin:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = []
        self.pending = False
    def on_message(self, message, ctx):
        self.started.set()
        self.release.wait(5)
        self.calls.append(message.text)
        self.pending = True
    def has_pending_callbacks(self):
        return self.pending
    def on_unload(self, ctx):
        self.calls.append("停用")
""", provides=["test.drain"])
        self.assertTrue(self.manager.enable("slow")["ok"])
        record = self.manager.records["slow"]
        self.addCleanup(record.instance.release.set)
        return record

    def test_busy_queue_and_async_work_preserve_original_and_disk(self):
        record = self.slow_plugin()
        self.manager.dispatch(Message("一", ROOM, is_group=True))
        self.assertTrue(record.instance.started.wait(2))
        try:
            self.manager.dispatch(Message("二", ROOM, is_group=True))
            self.assertEqual(self.manager.reload("slow")[0]["state"], "busy")
            self.assertTrue(self.row("slow")["busy"])
            self.assertTrue(self.store.load()["plugins"]["slow"]["enabled"])
        finally:
            record.instance.release.set()
        record.queue.join()
        self.assertEqual(record.instance.calls, ["一", "二"])
        self.assertEqual(self.manager.reload("slow")[0]["state"], "busy")
        self.assertIs(self.manager.records["slow"], record)
        record.instance.pending = False
        self.assertTrue(self.manager.reload("slow")[0]["ok"])
        self.assertFalse(record.thread.is_alive())

    def test_disabling_busy_plugin_finishes_accepted_work_without_admitting_another_message(self):
        record = self.slow_plugin()
        self.manager.dispatch(Message("甲", ROOM, is_group=True))
        self.assertTrue(record.instance.started.wait(2))
        self.manager.dispatch(Message("乙", ROOM, is_group=True))
        row = self.manager.disable("slow")
        self.assertTrue(row["ok"], row)
        self.assertEqual(row["state"], "draining")
        self.assertIn("正在停用", MaintenanceService._plugin_results("停用", [row]))
        self.assertIn("已停止接收新任务", MaintenanceService._plugin_results("列表", [self.row("slow")]))
        self.assertFalse(self.store.load()["plugins"]["slow"]["enabled"])
        self.assertFalse(self.manager.has_feature("test.drain", room=ROOM))
        self.assertFalse(self.manager.is_active("slow"))
        self.assertFalse(self.manager.reload("slow")[0]["ok"])
        self.assertFalse(self.manager.enable("slow")["ok"])
        self.manager.dispatch(Message("丙", ROOM, is_group=True))
        record.instance.release.set()
        record.queue.join()
        self.assertEqual(record.instance.calls, ["甲", "乙"])
        self.assertEqual(self.row("slow")["state"], "draining")
        record.instance.pending = False
        wait_for(lambda: self.row("slow")["state"] == "disabled")
        self.assertFalse(record.thread.is_alive())
        self.assertEqual(record.instance.calls, ["甲", "乙", "停用"])
        self.assertTrue(self.manager.enable("slow")["ok"])

    def test_failed_config_write_and_load_both_release_only_candidate(self):
        self.plugin("safe", """class Plugin:
    def on_load(self, ctx):
        self.value = ctx.config["value"]
        ctx.on_cleanup((ctx.data_dir / self.value).write_text, "free")
        if self.value == "bad":
            raise RuntimeError("无法加载")
    def on_message(self, message, ctx):
        pass
""")
        self.store.set_plugin_options("safe", {"enabled": False, "value": "first"})
        self.manager.enable("safe")
        original = self.manager.records["safe"]
        data = original.context.data_dir
        self.assertFalse(self.manager.configure("safe", {"value": "bad"})["ok"])
        self.assertTrue((data / "bad").exists())
        self.store.blocked = True
        result = self.manager.configure("safe", {"value": "second"})
        self.assertEqual(result["state"], "failed")
        self.assertTrue((data / "second").exists())
        self.assertFalse(self.manager.disable("safe")["ok"])
        self.assertIs(self.manager.records["safe"], original)
        self.assertTrue(original.active)
        self.assertFalse((data / "first").exists())
        self.assertEqual(self.store.load()["plugins"]["safe"], {"enabled": True, "value": "first"})
        self.store.blocked = False
        self.assertTrue(self.manager.disable("safe")["ok"])
        self.assertTrue((data / "first").exists())
        self.assertFalse(self.row("safe")["error"])

    def test_schema_defaults_validation_and_room_filter(self):
        self.plugin("room", options={
            "limit": {"type": "integer", "minimum": 1, "maximum": 8, "default": 3},
            "mode": {"type": "string", "enum": ["fast", "normal"], "default": "normal"},
            "tools": {"type": "object", "default": {},
                      "properties": {"scale": {"type": "number", "default": 0.5}}},
        })
        initial = self.row("room")
        self.assertEqual(initial["options"]["tools"], {"scale": 0.5})
        self.assertEqual(initial["schema"]["limit"]["maximum"], 8)
        self.assertIn("include_rooms", initial["schema"])
        self.assertTrue(self.manager.configure("room", {
            "include_rooms": [ROOM, OTHER], "exclude_rooms": [OTHER], "limit": 4,
        })["ok"])
        record = self.manager.records["room"]
        for patch in ({"limit": True}, {"limit": 9}, {"mode": "auto"}, {"tools": {"scale": float("nan")}},
                      {"extra": 1}, {"include_rooms": "all"}, {"exclude_rooms": ["filehelper"]},
                      {"include_rooms": [42]}, {"enabled": 0}):
            with self.subTest(patch=patch):
                self.assertFalse(self.manager.configure("room", patch)["ok"])
                self.assertIs(self.manager.records["room"], record)
        self.assertEqual(self.store.load()["plugins"]["room"]["limit"], 4)
        for target in (ROOM, OTHER, "789@chatroom", "wxid_user"):
            self.manager.dispatch(Message(target, target, is_group=target.endswith("@chatroom")))
        record.queue.join()
        self.assertEqual(record.instance.calls, [ROOM])

    def test_provider_is_dynamic_isolated_and_conflict_free(self):
        self.plugin("provider", PASSIVE, provides=["sample.feature"], default_enabled=False,
                    options={"config": {"type": "object", "default": {"limit": 3}}})
        self.plugin("consumer")
        self.plugin("second", "raise RuntimeError('禁止导入冲突插件')", provides=["sample.feature"],
                    default_enabled=False)
        self.manager.reload()
        ctx = self.manager.records["consumer"].context
        self.assertFalse(ctx.has_feature("sample.feature", room=ROOM))
        self.assertTrue(self.manager.configure("provider", {"enabled": True, "include_rooms": [ROOM]})["ok"])
        self.assertFalse(self.manager.records["provider"].thread.is_alive())
        self.assertTrue(ctx.has_feature("sample.feature", room=ROOM))
        self.assertFalse(ctx.has_feature("sample.feature", room=OTHER))
        returned = ctx.feature_options("sample.feature", room=ROOM)
        returned["config"]["limit"] = 20
        self.assertEqual(ctx.feature_options("sample.feature", room=ROOM)["config"]["limit"], 3)
        self.assertIn("同名功能", self.manager.enable("second")["error"])
        self.assertTrue(self.manager.disable("provider")["ok"])
        self.assertFalse(ctx.has_feature("sample.feature", room=ROOM))

    def test_batch_orders_dependencies_rejects_cycles_and_isolates_failures(self):
        self.plugin("consumer", dependencies=["storage"])
        self.plugin("storage")
        self.plugin("first", dependencies=["second"])
        self.plugin("second", dependencies=["first"])
        self.plugin("missing", dependencies=["other"])
        self.plugin("unsupported", requires=["absent"])
        self.store.set_enabled("gone", True)
        results = {row["name"]: row for row in self.manager.reload()}
        self.assertTrue(results["consumer"]["active"])
        self.assertEqual(results["gone"]["state"], "missing")
        self.assertIn("循环", results["first"]["error"])
        self.assertIn("循环", results["second"]["error"])
        self.assertEqual(self.row("missing")["missing_dependencies"], ["other"])
        self.assertEqual(self.row("unsupported")["missing_capabilities"], ["absent"])
        self.assertFalse(self.manager.disable("storage")["ok"])
        self.assertTrue(self.manager.records["storage"].active)
        self.store.set_enabled("storage", False)
        self.store.set_enabled("consumer", False)
        self.manager.reload()
        self.assertEqual(self.manager.records, {})

    def test_direct_discovery_invalid_manifest_missing_and_cached_sibling(self):
        plugin = self.plugin("new", "from .worker import Plugin\n")
        worker = plugin / "worker.py"
        worker.write_text(BASIC.replace("self.calls = []", "self.calls = [1]"), encoding="utf-8")
        py_compile.compile(str(worker), doraise=True)
        original = worker.stat()
        self.manager.reload()
        first = self.manager.records["new"]
        worker.write_text(BASIC.replace("self.calls = []", "self.calls = [2]"), encoding="utf-8")
        os.utime(worker, ns=(original.st_atime_ns, original.st_mtime_ns))
        self.assertTrue(self.manager.reload("new")[0]["ok"])
        self.assertNotIn(first.module_name + ".worker", sys.modules)
        second = self.manager.records["new"]
        self.assertEqual(second.instance.calls, [2])
        (plugin / "plugin.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.manager.reload("new")[0]["state"], "failed")
        self.assertIs(self.manager.records["new"], second)
        plugin.rename(self.root / "moved")
        self.assertEqual(self.manager.reload("new")[0]["state"], "missing")
        self.assertTrue(second.active)
        self.assertTrue(self.manager.disable("new")["ok"])
        self.assertFalse(second.active)

    def test_install_update_rollback_and_uninstall_preserve_data(self):
        self.plugin("unrelated")
        self.manager.reload()
        other = self.manager.records["unrelated"]
        source = self.plugin("sample", """from pathlib import Path
Path(__file__).with_name("executed").touch()
class Plugin:
    def on_load(self, ctx):
        self.version = 1
        self.root = Path(__file__).parent
        self.data = ctx.data_dir / "state.txt"
        self.data.write_text("saved")
    def on_message(self, message, ctx):
        pass
""", folder=self.root / "input", version="1.0")
        self.assertFalse(self.manager.install(source)["ok"])
        self.assertFalse(self.manager.install(source, trusted=1)["ok"])
        self.assertEqual(self.manager.install(source, trusted=True)["state"], "disabled")
        local = self.manager.local_directory / "sample"
        self.assertFalse((local / "executed").exists())
        self.assertFalse(self.manager.install(source, trusted=True)["ok"])
        self.assertTrue(self.manager.enable("sample")["ok"])
        original = self.manager.records["sample"]
        self.assertEqual(original.instance.root, local)
        data = original.instance.data
        self.assertEqual(self.row("sample")["source"], "local")
        self.plugin("sample", "class Plugin(:", folder=source.parent, version="2.0")
        self.assertFalse(self.manager.update("sample", source, trusted=True)["ok"])
        self.plugin("sample", "raise SystemExit('failed')", folder=source.parent, version="2.0")
        self.assertFalse(self.manager.update("sample", source, trusted=True)["ok"])
        self.assertIs(self.manager.records["sample"], original)
        self.assertEqual(self.row("sample")["version"], "1.0")
        self.assertTrue((local / "executed").exists())
        self.plugin("sample", BASIC, folder=source.parent, version="2.1")
        self.assertFalse(self.manager.update("sample", source)["ok"])
        self.assertTrue(self.manager.update("sample", source, trusted=True)["ok"])
        self.assertEqual(self.row("sample")["version"], "2.1")
        self.assertFalse(original.thread.is_alive())
        self.assertIs(self.manager.records["unrelated"], other)
        self.store.blocked = True
        current = self.manager.records["sample"]
        self.assertFalse(self.manager.uninstall("sample")["ok"])
        self.assertTrue(local.is_dir())
        self.assertIs(self.manager.records["sample"], current)
        self.store.blocked = False
        self.assertTrue(self.manager.uninstall("sample")["ok"])
        self.assertFalse(current.active)
        self.assertFalse(local.exists())
        self.assertEqual(data.read_text(), "saved")
        self.assertNotIn("sample", self.store.load()["plugins"])
        self.assertNotIn("sample", self.manager.discover())
        self.assertTrue(self.manager.install(source, trusted=True)["ok"])
        self.assertTrue(self.manager.enable("sample")["ok"])
        self.assertEqual(self.manager.records["sample"].context.data_dir, data.parent)

    def test_package_permissions_and_unmanaged_directories(self):
        official = self.plugin("system")
        source = self.plugin("system", folder=self.root / "input")
        self.assertFalse(self.manager.install(source, trusted=True)["ok"])
        self.assertFalse(self.manager.update("system", source, trusted=True)["ok"])
        self.assertFalse(self.manager.uninstall("system")["ok"])
        self.assertTrue(official.exists())
        unknown = self.manager.local_directory / "unknown"
        unknown.mkdir(parents=True)
        marker = unknown / "private"
        marker.write_text("untouched")
        self.assertFalse(self.manager.uninstall("unknown")["ok"])
        self.assertFalse(self.manager.uninstall("../plugins/system")["ok"])
        self.assertTrue(marker.exists())
        for manifest in ({"name": "../system"}, {"name": "x", "entry": "../outside.py"}):
            (source / "plugin.json").write_text(json.dumps(manifest))
            self.assertFalse(self.manager.install(source, trusted=True)["ok"])
        self.plugin("system", "raise RuntimeError('被遮盖')", folder=self.manager.local_directory)
        self.assertTrue(self.manager.enable("system")["ok"])
        self.assertEqual(self.row("system")["source"], "official")

    def test_install_from_windows_short_name(self):
        from win32api import GetShortPathName

        with tempfile.TemporaryDirectory(prefix="Ajie plugin source ") as root:
            source = self.plugin("shortname", folder=Path(root))
            short_name = Path(GetShortPathName(str(source)))
            installed = self.manager.install(short_name, trusted=True)
            self.assertTrue(installed["ok"], installed)
            self.assertTrue((self.manager.local_directory / "shortname" / "plugin.json").is_file())

    def test_package_refuses_links_in_source_target_and_nested_directory(self):
        def link(path, destination):
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(destination), str(path))
                self.addCleanup(path.rmdir)
            else:
                path.symlink_to(destination, target_is_directory=True)
                self.addCleanup(path.unlink)

        outside = self.plugin("outside", folder=self.root / "source")
        external = self.root / "linked"
        link(external, outside)
        self.assertFalse(self.manager.install(external, trusted=True)["ok"])
        self.plugin("child", folder=outside)
        self.assertFalse(self.manager.install(external / "child", trusted=True)["ok"])
        sample = self.plugin("local", folder=self.root / "source")
        link(sample / "nested", outside)
        self.assertFalse(self.manager.install(sample, trusted=True)["ok"])
        self.manager.local_directory.mkdir(exist_ok=True)
        link(self.manager.local_directory / "outside", outside)
        self.assertFalse(self.manager.uninstall("outside")["ok"])
        self.assertFalse(self.manager.enable("outside")["ok"])
        self.assertTrue((outside / "__init__.py").is_file())

    def test_local_package_is_discovered_but_never_imported_by_default(self):
        self.plugin("manual", "raise RuntimeError('尚未授权')", folder=self.manager.local_directory,
                    default_enabled=True)
        result = self.manager.reload()[0]
        self.assertTrue(result["ok"])
        self.assertFalse(result["active"])
        self.assertFalse(self.row("manual")["enabled"])

    def test_service_changes_publish_once_after_commit_with_real_state_and_failure(self):
        self.plugin("one", PASSIVE, provides=["sample.first"], commands={"/help": "帮助"},
                    admin_commands={"/manage": "管理"})
        self.plugin("two", PASSIVE, provides=["sample.second"])
        self.plugin("plain")
        self.store.save({"ajie_version": 1, "plugins": {}})
        seen = []

        def publish(features):
            seen.append((features, manager.has_feature("sample.first")))
            if not manager.has_feature("sample.second"):
                raise RuntimeError("后台停止失败")

        manager = PluginManager(self.official, self.store, None, {"text.receive"}, on_features_changed=publish)
        self.addCleanup(manager.shutdown)
        manager.reload()
        ctx = manager.records["plain"].context
        self.assertEqual(seen, [(frozenset({"sample.first", "sample.second"}), True)])
        self.assertTrue(ctx.feature_enabled("sample.first"))
        self.assertFalse(ctx.feature_enabled("absent"))
        self.assertEqual(ctx.media_paths["asr"], self.root / "media/voice-asr")
        with self.assertRaises(TypeError):
            ctx.media_paths["asr"] = self.root
        row = next(r for r in manager.status() if r["name"] == "one")
        self.assertEqual(row["commands"], {"/help": "帮助"})
        self.assertEqual(row["admin_commands"], {"/manage": "管理"})
        manager.disable("one")
        self.assertEqual(seen[-1], (frozenset({"sample.first"}), False))
        self.assertFalse(ctx.feature_enabled("sample.first"))
        result = manager.disable("two")
        self.assertFalse(result["ok"])
        self.assertFalse(result["active"])
        self.assertIn("后台停止失败", result["error"])
        self.assertEqual(len(seen), 3)

    def test_package_replacement_does_not_block_other_plugins_or_lose_new_messages(self):
        self.plugin("other")
        self.manager.reload()
        source = self.plugin("sample", folder=self.root / "input")
        self.manager.install(source, trusted=True)
        self.manager.enable("sample")
        original = self.manager.records["sample"]
        self.assertTrue(original.context.feature_enabled("absent"))
        self.assertFalse(original.context.has_feature("absent"))
        self.plugin("sample", """class Plugin:
    def on_load(self, ctx):
        ctx._service.preparing.set()
        ctx._service.release.wait(5)
    def on_message(self, message, ctx):
        pass
""", folder=source.parent)
        self.manager.service.preparing = threading.Event()
        self.manager.service.release = threading.Event()
        result = []
        update = threading.Thread(target=lambda: result.append(
            self.manager.update("sample", source, trusted=True)))
        update.start()
        try:
            self.assertTrue(self.manager.service.preparing.wait(2))
            self.manager.dispatch(Message("新消息", ROOM, is_group=True))
            other = self.manager.records["other"]
            other.queue.join()
            self.assertEqual(other.instance.calls, ["新消息"])
            self.assertEqual(original.instance.calls, [])
        finally:
            self.manager.service.release.set()
            update.join(5)
        original.queue.join()
        self.assertEqual(result[0]["state"], "busy")
        self.assertIs(self.manager.records["sample"], original)
        self.assertEqual(original.instance.calls, ["新消息"])

    def test_disabled_update_checks_saved_settings_and_keeps_old_package_usable(self):
        original = {"greeting": {"type": "string", "default": "你好"}}
        renamed = {"salutation": {"type": "string", "default": "早安"}}
        source = self.plugin("greet", folder=self.root / "input", options=original, version="1")
        self.assertTrue(self.manager.install(source, trusted=True)["ok"])
        self.assertTrue(self.manager.configure("greet", {"greeting": "欢迎回来"})["ok"])
        self.plugin("greet", folder=source.parent, options=renamed, version="2")
        dormant = PluginManager(self.official, self.store, None, {"text.receive"}, dormant=True)
        for manager in (dormant, self.manager):
            with self.subTest(dormant=manager.dormant):
                result = manager.update("greet", source, trusted=True)
                self.assertFalse(result["ok"])
                self.assertIn("greeting", result["error"])
                self.assertEqual(self.manager.discover()["greet"].version, "1")
        self.assertTrue(self.manager.enable("greet")["ok"])
        self.assertEqual(self.manager.records["greet"].context.config["greeting"], "欢迎回来")
        self.assertTrue(self.manager.disable("greet")["ok"])
        self.plugin("greet", folder=source.parent, options=original, version="3")
        self.assertTrue(dormant.update("greet", source, trusted=True)["ok"])
        self.assertFalse(self.row("greet")["enabled"])
        self.assertTrue(self.manager.enable("greet")["ok"])
        self.assertEqual(self.row("greet")["version"], "3")
        self.assertEqual(self.manager.records["greet"].context.config["greeting"], "欢迎回来")

    def test_dormant_install_configure_and_update_never_import_code(self):
        manager = PluginManager(self.official, self.store, None, {"text.receive"}, dormant=True)
        self.addCleanup(manager.shutdown)
        trap = "from pathlib import Path\nPath(__file__).with_name('imported').touch()\nraise SystemExit('被执行')\n"
        options = {"size": {"type": "integer", "minimum": 1, "default": 2}}
        source = self.plugin("offline", trap, folder=self.root / "input", options=options, version="1")
        self.plugin("dependency", trap, default_enabled=False)
        self.assertTrue(manager.install(source, trusted=True)["ok"])
        self.assertTrue(manager.configure("offline", {"size": 5})["ok"])
        self.assertFalse(manager.configure("offline", {"size": 0})["ok"])
        self.assertEqual(manager.enable("offline")["state"], "enabled")
        self.plugin("offline", trap, folder=source.parent, dependencies=["dependency"],
                    options=options, version="2")
        self.assertIn("依赖", manager.update("offline", source, trusted=True)["error"])
        self.assertEqual(manager.discover()["offline"].version, "1")
        self.assertTrue(manager.enable("dependency")["ok"])
        self.assertTrue(manager.update("offline", source, trusted=True)["ok"])
        self.assertFalse(manager.disable("dependency")["ok"])
        self.assertEqual(manager.discover()["offline"].version, "2")
        self.assertTrue(all(row["state"] == "enabled" for row in manager.reload()))
        self.assertTrue(all(not row["active"] and not row["missing_dependencies"] for row in manager.status()))
        self.assertEqual(self.store.load()["plugins"]["offline"], {"enabled": True, "size": 5})
        self.assertEqual(manager.records, {})
        self.assertEqual(list(self.root.rglob("imported")), [])
        self.assertTrue(manager.uninstall("offline")["ok"])
        self.assertTrue(manager.disable("dependency")["ok"])

    def test_switch_when_message_arrives_during_preparation_retains_original(self):
        self.plugin("coordinated", """import threading
class Plugin:
    def on_load(self, ctx):
        self.running = threading.Event()
        self.done = threading.Event()
        if ctx.config.get('wait'):
            ctx._service.preparing.set()
            ctx._service.continue_prepare.wait(5)
    def on_message(self, message, ctx):
        self.running.set()
        self.done.wait(5)
""")
        self.manager.service.preparing = threading.Event()
        self.manager.service.continue_prepare = threading.Event()
        self.manager.reload()
        record = self.manager.records["coordinated"]
        outcome = []
        worker = threading.Thread(target=lambda: outcome.append(
            self.manager.configure("coordinated", {"wait": True})))
        worker.start()
        try:
            self.assertTrue(self.manager.service.preparing.wait(2))
            self.manager.dispatch(Message("新消息", ROOM, is_group=True))
            self.assertTrue(record.instance.running.wait(2))
            self.manager.service.continue_prepare.set()
            worker.join(2)
            self.assertEqual(outcome[0]["state"], "busy")
            self.assertIs(self.manager.records["coordinated"], record)
            self.assertNotIn("coordinated", self.store.load()["plugins"])
        finally:
            self.manager.service.continue_prepare.set()
            record.instance.done.set()
            worker.join(5)


if __name__ == "__main__":
    unittest.main()
