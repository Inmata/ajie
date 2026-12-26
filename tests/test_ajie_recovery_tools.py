"""合成实例上的维护锁、只读预览与恢复范围。"""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ajie.settings import Settings, update_groups
from tools.cleanup_memory import cleanup
from tools.recover_bridge import recover, stopped_profile
from wxbot_framework.app.bootstrap import open_knowledge
from wxbot_framework.locking import InstanceLock


ACCOUNT = "wxid_fixture_tool_bot"
ROOM = "10001@chatroom"
OTHER = "10002@chatroom"


@unittest.skipUnless(os.name == "nt", "实例文件锁在 Windows 验证")
class RecoveryToolTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.local = self.root / "local-app-data"
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(self.local)))
        self.profile = self.root / "profile"
        self.store = Settings(self.profile)
        config = self.store.load()
        config.update(wechat_account=ACCOUNT, history_enabled=True)
        update_groups(config, [{"id": room, "enabled": True} for room in (ROOM, OTHER)])
        self.store.save(config)

    def test_maintenance_respects_console_and_cross_instance_account_locks(self):
        for path in (self.profile / ".runtime/console.lock", self.local / f"Ajie/locks/user-{ACCOUNT}.lock"):
            with self.subTest(lock=path.name), InstanceLock(path), self.assertRaises(RuntimeError):
                with stopped_profile(self.profile):
                    self.fail("已有实例锁仍然进入维护")
        absent = self.root / "absent"
        with self.assertRaises(ValueError), stopped_profile(absent):
            self.fail("缺失实例进入维护")
        self.assertFalse(absent.exists())

    def test_recover_checks_selected_install_and_live_account_before_remove(self):
        installation = self.root / "installed"
        native = installation / "_internal/native"
        dll = native / "build_text/text_bridge.dll"
        dll.parent.mkdir(parents=True)
        for path in (installation / "Ajie.exe", dll, *(native / file for file in (
            "run_selftest.py", "text_service.py", "filehelper_service.py",
        ))):
            path.touch()
        state = {dll.name: (0, str(dll))}

        def remove(*args, **opts):
            state.clear()
            return {"code": 0, "dll_unloaded": True}

        bridge = SimpleNamespace(TEXT_DLL=dll, modules=lambda pid: dict(state), run=Mock(side_effect=remove))
        text = SimpleNamespace(find_account_process=Mock(return_value=123), inspect_account=Mock(return_value="另一个账号"))
        with patch.dict(sys.modules, run_selftest=bridge, text_service=text):
            with self.assertRaisesRegex(RuntimeError, "账号"):
                recover(self.profile, installation)
            bridge.run.assert_not_called()
            text.inspect_account.return_value = ACCOUNT
            self.assertTrue(recover(self.profile, installation)["clean"])
        text.find_account_process.assert_called_with(ACCOUNT)
        bridge.run.assert_called_once_with("--remove", pid=123, bridge_path=dll, preserve_report=False)

    def test_preview_and_explicit_cleanup_only_touch_selected_room_and_ids(self):
        members, knowledge = open_knowledge(self.store.load(), self.profile, seed=False)
        try:
            empty = knowledge.entity(ROOM, "不应出现在预览中的名字", pinned=True)["id"]
            pinned = knowledge.entity(ROOM, "手工保留", pinned=True)["id"]
            external = knowledge.entity(OTHER, "另一群空档案", pinned=True)["id"]
            group = knowledge.group_entity(ROOM)["id"]
            with knowledge.database.transaction() as db:
                memory = knowledge.put(ROOM, group, "样例甲", "群内玩笑", "回复格式是本次测试")
                untouched = knowledge.put(ROOM, group, "样例乙", "群内玩笑", "测试机器人是今日的话题")
                db.execute("UPDATE knowledge_entities SET pinned=0 WHERE id IN (?,?)", (empty, external))
                db.execute("UPDATE knowledge_items SET status='active' WHERE id IN (?,?)", (memory, untouched))
        finally:
            members.close()
        before = self.store.database.read_bytes()
        preview = cleanup(self.profile, ROOM)
        self.assertEqual(preview["quarantine"], [empty])
        self.assertEqual([row["id"] for row in preview["disable"]], [memory, untouched])
        self.assertNotIn("不应出现在预览", json.dumps(preview, ensure_ascii=False))
        with self.assertRaises(ValueError):
            cleanup(self.profile, ROOM, dry_run=False, quarantine=(external,))
        self.assertEqual(self.store.database.read_bytes(), before)
        result = cleanup(self.profile, ROOM, dry_run=False, quarantine=(empty,), forget=(memory,))
        self.assertTrue((self.store.database.parent / "backups" / result["backup"]).is_file())
        members, knowledge = open_knowledge(self.store.load(), self.profile, seed=False)
        try:
            self.assertEqual(knowledge.admin_entity(ROOM, empty)["status"], "quarantined")
            self.assertEqual(knowledge.admin_entity(ROOM, pinned)["status"], "active")
            self.assertEqual(knowledge.admin_entity(OTHER, external)["status"], "active")
            self.assertEqual(knowledge.admin_item(ROOM, memory)["status"], "forgotten")
            self.assertEqual(knowledge.admin_item(ROOM, untouched)["status"], "active")
        finally:
            members.close()
