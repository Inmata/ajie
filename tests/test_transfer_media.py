"""只用虚构旧配置和聊天库核对迁移来源与停用范围。"""
import json
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ajie.settings import Settings
from ajie.transfer import DB_FILE, migrate
from wxbot_framework.conversation.members import MemberStore
from wxbot_framework.messaging.message import Message
from wxbot_framework.storage.diagnostic_sqlite import diagnostic_reader


ROOM = "10001@chatroom"
BOT = "wxid_fixture_bot"


class LegacyTransferTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = self.root / "helper-copy"
        self.source.mkdir()
        self.store = Settings(self.root / "ajie")
        self.write("members_config", {"groups": {ROOM: []}, "history_enabled": True,
                                      "database_file": "old.db"})
        self.write("llm_config", {})

    def write(self, name, data):
        (self.source / (name + ".json")).write_text(json.dumps(data), encoding="utf-8")

    def bot(self, **changes):
        self.write("bot_config", {"wechat_account": BOT, "backend": "native_text", **changes})

    def catalog(self, folder):
        folder.mkdir(parents=True)
        (folder / "曲库.json").write_text('{"songs": []}', encoding="utf-8")

    def test_missing_source_catalog_never_attaches_the_current_users_downloads(self):
        self.bot()
        synthetic_home = self.root / "other-person"
        self.catalog(synthetic_home / "Downloads" / "星瞳点歌库")
        with patch.object(Path, "home", return_value=synthetic_home):
            preview = migrate(self.store, str(self.source), True)
            result = migrate(self.store, str(self.source), False)
        self.assertFalse(self.store.load()["media"]["songs"])
        self.assertFalse(self.store.load()["plugins"]["song_request"]["enabled"])
        for report in (preview, result):
            self.assertTrue(any("曲库" in line and "未找到" in line for line in report["details"]))

    def test_explicit_catalog_takes_precedence_over_directory_default(self):
        selected = self.root / "explicit-songs"
        self.catalog(selected)
        self.catalog(self.source / ".runtime" / "星瞳点歌库")
        (self.source / ".runtime" / "群友照片").mkdir()
        self.bot(media={"songs": str(selected)})
        migrate(self.store, str(self.source), False)
        data = self.store.load()
        self.assertEqual(Path(data["media"]["songs"]), selected)
        self.assertEqual(Path(data["media"]["images"]), self.source / ".runtime" / "群友照片")
        self.assertTrue(data["plugins"]["song_request"]["enabled"])

    def test_migration_keeps_the_database_when_all_original_groups_are_inactive(self):
        self.bot(chat_allowlist=["10002@chatroom"])
        members = MemberStore(self.source / "members_config.json", BOT)
        try:
            members.initialize()
            members.record(Message("只用于测试", ROOM, sender_id="wxid_fixture_sender", is_group=True,
                                   session_id="synthetic-old-session", sequence=1))
        finally:
            members.close()
        before = (self.source / "old.db").read_bytes()
        migrated = migrate(self.store, str(self.source), False)
        data = self.store.load()
        self.assertEqual(data["groups"], {})
        self.assertEqual(data["chat_allowlist"], [])
        self.assertIn(ROOM, data["inactive_groups"])
        self.assertEqual(migrated["before"]["messages"], 1)
        self.assertEqual(migrated["after"]["messages"], 1)
        with diagnostic_reader(self.store.path.parent / DB_FILE) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0], 1)
        self.assertEqual((self.source / "old.db").read_bytes(), before)

    def test_daily_clear_is_deferred_until_use_after_migration(self):
        self.bot()
        self.write("members_config", {"groups": {ROOM: []}, "history_enabled": True,
                                      "daily_clear": True, "database_file": "old.db"})
        old_day = datetime(2025, 1, 2, 6, tzinfo=timezone.utc)
        members = MemberStore(self.source / "members_config.json", BOT, now=lambda: old_day)
        try:
            members.initialize()
            members.record(Message("前一日记录", ROOM, sender_id="wxid_fixture_sender", is_group=True,
                                   session_id="synthetic-old-session", sequence=1))
        finally:
            members.close()
        before = (self.source / "old.db").read_bytes()
        migrated = migrate(self.store, str(self.source), False)
        self.assertTrue(self.store.load()["daily_clear"])
        self.assertEqual(migrated["before"]["messages"], 1)
        self.assertEqual(migrated["after"]["messages"], 1)
        with diagnostic_reader(self.store.path.parent / DB_FILE) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0], 1)
        self.assertEqual((self.source / "old.db").read_bytes(), before)

        new_day = datetime(2025, 1, 3, 6, tzinfo=timezone.utc)
        installed = MemberStore(self.store.path, BOT, now=lambda: new_day)
        try:
            installed.initialize()
            self.assertEqual(installed.connection().execute("SELECT count(*) FROM messages").fetchone()[0], 0)
        finally:
            installed.close()
