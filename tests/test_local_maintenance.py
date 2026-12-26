"""本机维护只使用临时实例，不需要微信、模型或管理台。"""
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

from unittest.mock import patch

from ajie.__main__ import main, profile_directory
from ajie.settings import Settings
from wxbot_framework.app.bootstrap import DEFAULT_SEED
from wxbot_framework.app.runtime import BotApplication
from wxbot_framework.authorization import LOCAL_EDITOR
from wxbot_framework.conversation.members import MemberStore
from wxbot_framework.locking import InstanceLock
from wxbot_framework.messaging.message import Message
from wxbot_framework.recent_images import RECENT_IMAGES


BOT = "wxid_local_fixture"
ROOM, SECOND = "10001@chatroom", "10002@chatroom"


class LocalMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / "临时 实例"
        self.store = Settings(self.folder)
        self.args = ["--data-dir", str(self.folder), "--manage"]
        self.configure(ROOM)

    def configure(self, *rooms, **changes):
        self.store.apply(self.store.load()["revision"], {"wechat.account": BOT, **changes},
                         [{"id": room, "enabled": True} for room in rooms])

    def invoke(self, command, *args, fails=False):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main([*self.args, command, *args])
        self.assertEqual(code, int(fails), out.getvalue() + err.getvalue())
        if fails:
            self.assertFalse(out.getvalue())
            self.assertIn("维护失败", err.getvalue())
            return err.getvalue()
        self.assertFalse(err.getvalue())
        return out.getvalue()

    def test_source_and_packaged_app_default_to_separate_profiles(self):
        with patch.object(sys, "frozen", False, create=True):
            dev = profile_directory()
        with patch.object(sys, "frozen", True, create=True):
            installed = profile_directory()
        self.assertEqual(dev.name, "sandbox")
        self.assertEqual(installed.name, "default")
        self.assertNotEqual(dev, installed)

    def test_module_entry_writes_and_rereads_as_local_editor(self):
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "ajie", *self.args, "人物 新建 雨燕"],
                              cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding="utf8", timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("雨燕", proc.stdout)
        self.assertIn("雨燕", self.invoke("人物 查看 雨燕"))
        self.assertIn("已绑定", self.invoke("绑定 wxid_fixture_friend 雨燕"))
        self.invoke("人格 好友 设置 雨燕")
        self.assertIn("雨燕", self.invoke("人格 好友 查看"))
        self.assertIn("未连接", self.invoke("状态"))

    def test_rooms_require_an_unambiguous_target_and_respect_override(self):
        self.configure(ROOM, SECOND)
        self.assertIn(SECOND, self.invoke("群 列表"))
        self.assertIn("指定", self.invoke("人物 新建 白鸥", fails=True))
        self.assertIn("尚未启用", self.invoke("人物 新建 白鸥", "--room", "99999@chatroom", fails=True))
        self.configure(ROOM, SECOND, **{"maintenance.default_room": ROOM})
        self.assertIn(ROOM, self.invoke("状态"))
        self.invoke("人物 新建 白鸥", "--room", SECOND)
        self.assertNotIn("白鸥", self.invoke("人物 列表"))
        self.assertIn("白鸥", self.invoke("人物 查看 白鸥", "--room", SECOND))

    def test_console_lock_prevents_access_until_released(self):
        with InstanceLock(self.folder / ".runtime" / "console.lock"):
            self.assertIn("实例已打开", self.invoke("人物 新建 云雀", fails=True))
            self.assertFalse(self.store.database.exists())
        self.assertNotIn("云雀", self.invoke("人物 列表"))

    def test_offline_sync_reports_disconnection_and_cached_list_stays_available(self):
        with closing(MemberStore(self.store.path, BOT)) as members:
            members.sync_room_directory(ROOM, wechat_names={"wxid_fixture_local": "本地松鼠"})
        for command in ("同步", "成员 同步"):
            with self.subTest(command=command):
                self.assertIn("微信未连接", self.invoke(command, fails=True))
        self.assertIn("本地松鼠", self.invoke("成员 列表"))

    def test_live_sync_updates_the_directory_and_never_claims_an_empty_read(self):
        reads = []

        def directory(room):
            reads.append(room)
            name = "山雀" if len(reads) == 1 else "黑鹂"
            return ["wxid_fixture_live"], {"wxid_fixture_live": name}

        app = BotApplication(self.folder, self.store)
        self.addCleanup(app.members.close)
        self.addCleanup(RECENT_IMAGES.unbind_observer, app.members)
        app.knowledge.initialize()
        app.backend = SimpleNamespace(read_room_directory=directory)
        app._connection_ready = True
        execute = app.maintenance.execute
        self.assertIn("成员 1 人，有效微信昵称 1 个", execute("同步", LOCAL_EDITOR))
        self.assertEqual(app.members.wechat_name("wxid_fixture_live"), "山雀")
        self.assertIn("黑鹂", execute("成员 同步", LOCAL_EDITOR))
        self.assertEqual(reads, [ROOM, ROOM])
        app.backend.read_room_directory = lambda room: ([], {})
        for command in ("同步", "成员 同步"):
            with self.assertRaisesRegex(ValueError, "没有读到"):
                execute(command, LOCAL_EDITOR)
        app._connection_ready = False
        for command in ("同步", "成员 同步"):
            with self.assertRaisesRegex(ValueError, "微信未连接"):
                execute(command, LOCAL_EDITOR)
        self.assertIn("黑鹂", execute("成员 列表", LOCAL_EDITOR))

    def test_offline_maintenance_does_not_load_seed_announce_or_clear_yesterday(self):
        self.configure(ROOM, **{"members.history_enabled": True, "members.daily_clear": True,
                               "maintenance.announcements": [{"id": "offline", "room": ROOM, "text": "合成公告"}]})
        seed = self.folder / DEFAULT_SEED
        seed.parent.mkdir(parents=True, exist_ok=True)
        seed.write_text(json.dumps({"groups": {ROOM: [{"name": "种子人物"}]}}), encoding="utf8")
        old_day = datetime(2025, 1, 2, 6, tzinfo=timezone.utc)
        with closing(MemberStore(self.store.path, BOT, now=lambda: old_day)) as members:
            members.initialize()
            members.record(Message("合成记录", ROOM, sender_id="wxid_fixture_sender", is_group=True,
                                   session_id="offline-fixture", sequence=1))
        self.assertNotIn("种子人物", self.invoke("人物 列表"))
        self.assertIn("运行中", self.invoke("公告 重发 offline", fails=True))
        with closing(sqlite3.connect(self.store.database)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM startup_notice_attempts").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0], 1)

    def test_invalid_command_and_options_never_start_the_desktop(self):
        self.assertIn("用法", self.invoke("纠错 无效", fails=True))
        self.invoke("未知维护动作", fails=True)
        self.assertIn("未连接", self.invoke("状态"))
        for args in (["--room", ROOM], ["--manage", "状态", "--serve"], ["--check", "--manage", "状态"]):
            with self.subTest(args=args), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as exit_code:
                main([*self.args[:2], *args])
            self.assertEqual(exit_code.exception.code, 2)

    def test_no_console_and_missing_profile_cannot_create_data(self):
        with redirect_stdout(None), redirect_stderr(StringIO()) as err:
            self.assertEqual(main([*self.args, "人物 新建 山雀"]), 1)
        self.assertIn("终端", err.getvalue())
        self.assertFalse(self.store.database.exists())
        missing = self.folder / "不存在"
        self.args = ["--data-dir", str(missing), "--manage"]
        self.assertIn("--data-dir", self.invoke("状态", fails=True))
        self.assertFalse(missing.exists())
