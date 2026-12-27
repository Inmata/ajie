"""只用虚构旧配置和聊天库核对迁移来源与停用范围。"""
import json
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ajie.extensions import present_plugins
from ajie.community import operate
from ajie.runtime import Runtime, offline_plugins
from ajie.settings import Settings, update_groups
from ajie.transfer import DB_FILE, backup, migrate, restore
from wxbot_framework.app.bootstrap import open_knowledge, startup_services
from wxbot_framework.app.checks import check_runtime
from wxbot_framework.app.runtime import BotApplication
from wxbot_framework.conversation.members import MemberStore
from wxbot_framework.integrations.llm import LLMClient
from wxbot_framework.integrations.media_resources import media_paths, portraits
from wxbot_framework.memory.knowledge import KnowledgeStore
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

    def test_history_recall_follows_active_speakers_without_mentions(self):
        other = "10002@chatroom"
        for name, proactive, scheduled, daily, rooms in (
                ("proactive", True, False, False, [ROOM]),
                ("scheduled", False, True, False, [ROOM, other]),
                ("daily", False, True, True, []),
                ("silent", False, False, False, [])):
            with self.subTest(name=name):
                self.write("members_config", {"groups": {ROOM: [], other: []}, "history_enabled": True,
                                              "daily_clear": daily, "database_file": "old.db"})
                self.bot(plugins={"mention_chat": {"enabled": False},
                                  "proactive_chat": {"enabled": proactive, "rooms": [ROOM]}},
                         hourly_chat={"enabled": scheduled})
                store = Settings(self.root / name)
                migrate(store, str(self.source), False)
                rows = {item["name"]: item for item in present_plugins(offline_plugins(store))}
                self.assertFalse(rows["mention_chat"]["enabled"])
                self.assertEqual(rows["memory_recall"]["enabled"], bool(rooms))
                self.assertEqual(rows["memory_recall"]["effective_rooms"], rooms)

    def test_import_archives_old_upgrade_without_replaying_it_or_losing_applied_records(self):
        self.bot(maintenance={"upgrade_file": "upgrade.json"})
        payload = {"id": "pending", "account": BOT, "room": ROOM,
                   "remove_aliases": {"示例甲": ["保留称呼"]}, "profiles": [{"name": "未导入的新人物"}]}
        self.write("upgrade", payload)
        legacy = MemberStore(self.source / "members_config.json", BOT)
        try:
            legacy.initialize()
            knowledge = KnowledgeStore(legacy)
            knowledge.initialize()
            entity = knowledge.entity(ROOM, "示例甲", aliases=["保留称呼"], pinned=True)
            prior = (BOT, "script-from-earlier-version", "2025-01-02T03:04:05Z")
            with legacy.connection() as db:
                db.execute("INSERT INTO applied_upgrades VALUES(?,?,?)", prior)
        finally:
            legacy.close()

        migrate(self.store, str(self.source), True)
        archive = self.store.path.parent / "resources/applied_upgrade.json"
        self.assertFalse(archive.exists())
        migrate(self.store, str(self.source), False)
        self.assertEqual(archive.read_bytes(), (self.source / "upgrade.json").read_bytes())
        data = self.store.load()
        self.assertNotIn("upgrade_file", data["maintenance"])
        # 旧键可能随手工配置一起恢复，实际启动也不得执行归档。
        data["maintenance"]["upgrade_file"] = "resources/applied_upgrade.json"
        self.store.save(data)
        app = BotApplication(Path(__file__).resolve().parents[1], self.store)
        self.addCleanup(app.members.close)
        check_runtime(app, self.store, data)
        startup_services(app)

        members, reopened = open_knowledge(data, self.store.path.parent)
        try:
            self.assertEqual(reopened.find_person(ROOM, "保留称呼")["id"], entity["id"])
            self.assertIsNone(reopened.resolve_person(ROOM, "未导入的新人物"))
            rows = reopened.connection().execute("SELECT account, upgrade_id, applied_at FROM applied_upgrades")
            self.assertEqual([tuple(row) for row in rows], [prior])
        finally:
            members.close()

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

    def test_previous_downloads_library_requires_selection_and_is_rechecked(self):
        self.bot()
        folder = self.root / "Downloads" / "星瞳点歌库"
        self.catalog(folder)
        with patch.object(Path, "home", return_value=self.root):
            preview = migrate(self.store, str(self.source), True)
            self.assertEqual(preview["song_folder"], str(folder))
            self.assertFalse(self.store.load()["media"]["songs"])
            with self.assertRaisesRegex(ValueError, "重新预览"):
                migrate(self.store, str(self.source), False, song_folder=str(self.root))
            migrate(self.store, str(self.source), False, song_folder=preview["song_folder"])
            data = self.store.load()
            self.assertEqual(data["media"]["songs"], str(folder))
            self.assertTrue(data["plugins"]["song_request"]["enabled"])
            self.catalog(self.source / ".runtime" / "星瞳点歌库")
            self.assertEqual(migrate(self.store, str(self.source), True)["song_folder"], "")
            with self.assertRaisesRegex(ValueError, "重新预览"):
                migrate(self.store, str(self.source), False, song_folder=preview["song_folder"])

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

    def test_preview_and_apply_leave_stopped_wal_source_files_untouched(self):
        self.bot()
        members = MemberStore(self.source / "members_config.json", BOT)
        try:
            members.initialize()
        finally:
            members.close()
        source = self.source / "old.db"
        with closing(sqlite3.connect(source)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        before = {p.name: p.read_bytes() for p in self.source.iterdir()}
        self.assertNotIn("old.db-wal", before)
        for preview in (True, False):
            migrate(self.store, str(self.source), preview)
            self.assertEqual({p.name: p.read_bytes() for p in self.source.iterdir()}, before)

    def test_detached_wal_is_included_without_building_shared_memory_in_source(self):
        self.bot()
        template = self.source / "sample.sqlite3"
        (self.source / "seed.json").write_text(json.dumps({"database_file": template.name,
                                                        "groups": {ROOM: []}, "history_enabled": True}), "utf8")
        members = MemberStore(self.source / "seed.json", BOT)
        try:
            members.initialize()
            db = members.connection()
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            members.record(Message("留在日志里的那条", ROOM, sender_id="wxid_fixture_sender", is_group=True,
                                   session_id="synthetic-wal", sequence=1))
            self.write("members_config", {"database_file": "sample.sqlite3", "groups": {ROOM: []}, "history_enabled": True})
            active = migrate(Settings(self.root / "live-test"), str(self.source), False)
            self.write("members_config", {"database_file": "old.db", "groups": {ROOM: []}, "history_enabled": True})
            self.assertEqual(active["before"]["messages"], 1)
            for suffix in ("", "-wal"):
                shutil.copyfile(str(template) + suffix, self.source / ("old.db" + suffix))
        finally:
            members.close()
        result = migrate(self.store, str(self.source), False)
        self.assertEqual(result["before"]["messages"], 1)
        self.assertEqual(result["after"]["messages"], 1)
        self.assertFalse((self.source / "old.db-shm").exists())

    def test_profile_photos_never_follow_a_different_account(self):
        self.bot()
        prior = self.store.apply(self.store.load()["revision"], {"wechat.account": "wxid_previous"})
        image = self.store.path.parent / "media/images/example.png"
        image.parent.mkdir(parents=True)
        image.write_bytes(b"previous")
        for preview in (True, False):
            with self.assertRaisesRegex(ValueError, "账号"):
                migrate(self.store, str(self.source), preview)
        with self.assertRaisesRegex(ValueError, "账号"):
            self.store.apply(prior["revision"], {"wechat.account": BOT})
        self.assertEqual(image.read_bytes(), b"previous")
        self.assertEqual(self.store.load()["wechat_account"], "wxid_previous")

    def test_empty_backup_cannot_detach_the_owner_of_local_photos(self):
        empty = backup(self.store)
        profile = self.store.path.parent
        bound = self.store.apply(self.store.load()["revision"], {"wechat.account": BOT})
        original = backup(self.store)
        images = profile / "media/images"
        photo = images / ROOM / "1-synthetic/photo.png"
        photo.parent.mkdir(parents=True)
        photo.write_bytes(b"first account")
        with self.assertRaisesRegex(ValueError, r"media.*images"):
            restore(self.store, empty["id"])
        self.assertEqual(self.store.load(), bound)
        self.assertEqual(len(list((profile / "backups").iterdir())), 2)
        restore(self.store, original["id"])
        self.assertEqual(self.store.load()["wechat_account"], BOT)
        self.assertEqual(photo.read_bytes(), b"first account")
        images.replace(self.root / "photos-saved-separately")
        restore(self.store, empty["id"])
        self.assertFalse(self.store.load().get("wechat_account"))
        new = self.store.apply(self.store.load()["revision"], {"wechat.account": "wxid_next"})
        self.assertFalse(list(portraits(media_paths(new, profile)["images"], ROOM, 1024, {1})))

    def test_external_profile_photos_do_not_follow_an_account_change(self):
        images = self.root / "external"
        photo = images / ROOM / "1-person/photo.png"
        photo.parent.mkdir(parents=True)
        photo.write_bytes(b"original")
        draft = self.store.apply(self.store.load()["revision"], {
            "media.images": str(images), "media.voice": str(self.root / "voice")})
        empty = backup(self.store)
        bound = self.store.apply(draft["revision"], {"wechat.account": BOT})
        with self.assertRaisesRegex(ValueError, "图片资料目录"):
            restore(self.store, empty["id"])
        with self.assertRaisesRegex(ValueError, "图片资料目录"):
            self.store.apply(bound["revision"], {"wechat.account": "wxid_next"})
        self.assertEqual(self.store.load(), bound)
        changed = self.store.apply(bound["revision"], {"wechat.account": "wxid_next",
                                                      "media.images": str(self.root / "other")})
        self.assertEqual(changed["media"]["voice"], bound["media"]["voice"])
        self.assertFalse(list(portraits(media_paths(changed, self.store.path.parent)["images"], ROOM, 1024, {1})))
        self.assertEqual(photo.read_bytes(), b"original")

    def test_restore_respects_account_and_preserves_only_durable_voice_data(self):
        profile = self.store.path.parent
        self.store.apply(self.store.load()["revision"], {"wechat.account": BOT})
        voice = profile / "plugin_data/voice_reply"
        (voice / "cache").mkdir(parents=True)
        (voice / "cache/item").write_text("cache", "utf8")
        (voice / "prefs").write_text("durable", "utf8")
        saved = backup(self.store)
        payload = profile / "backups" / saved["id"] / "plugin_data/voice_reply"
        self.assertEqual((payload / "prefs").read_text("utf8"), "durable")
        self.assertFalse((payload / "cache").exists())
        self.store.apply(self.store.load()["revision"], {"wechat.account": "wxid_previous"})
        with self.assertRaisesRegex(ValueError, "账号"):
            restore(self.store, saved["id"])
        self.assertEqual(self.store.load()["wechat_account"], "wxid_previous")

    def test_missing_voice_preferences_stop_restore_before_replacing_the_instance(self):
        profile = self.store.path.parent
        external = str(self.root / "external-voice")
        original = self.store.apply(self.store.load()["revision"], {
            "wechat.account": BOT, "media.voice": external, "members.history_enabled": True},
            groups=[{"id": ROOM, "enabled": True}])
        with closing(MemberStore(self.store.path, BOT)) as members:
            members.initialize()
            members.record(Message("交班记录", ROOM, sender_id="wxid_fixture_sender", is_group=True,
                                   session_id="synthetic", sequence=1))
        relative = Path("plugin_data/voice_reply/prefs.json")
        prefs = profile / relative
        prefs.parent.mkdir(parents=True)
        prefs.write_bytes(b'{"speed":1}')
        saved = backup(self.store)
        live = self.store.apply(original["revision"], {"media.voice": ""})
        prefs.write_bytes(b'{"speed":2}')
        archived = profile / "backups" / saved["id"] / relative
        detached = self.root / "detached.json"
        archived.replace(detached)
        with self.assertRaisesRegex(ValueError, "备份是否完整"):
            restore(self.store, saved["id"])
        self.assertEqual(self.store.load(), live)
        self.assertEqual(prefs.read_bytes(), b'{"speed":2}')
        self.assertEqual(len(list((profile / "backups").iterdir())), 1)
        detached.replace(archived)
        result = restore(self.store, saved["id"])
        self.assertEqual(self.store.load()["media"]["voice"], external)
        self.assertEqual(prefs.read_bytes(), b'{"speed":1}')
        restore(self.store, result["rollback"])
        self.assertFalse(self.store.load()["media"]["voice"])
        self.assertEqual(prefs.read_bytes(), b'{"speed":2}')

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

    def test_config_import_preserves_installed_plugins_avatar_and_current_database(self):
        self.bot()
        self.write("llm_config", {"api_key": "synthetic-only"})
        profile = self.store.path.parent
        data = self.store.load()
        data.update(wechat_account=BOT, history_enabled=True, daily_clear=False)
        update_groups(data, [{"id": ROOM, "enabled": True}])
        data["plugins"]["local_extra"] = {"enabled": True, "count": 6}
        self.store.save(data)
        files = {"avatar.png": b"portrait", "local_plugins/local_extra/__init__.py": b"class Plugin: pass",
                 "plugin_data/local_extra/note.txt": b"current"}
        for name, content in files.items():
            path = profile / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        members, _ = open_knowledge(self.store.load(), profile, seed=False)
        try:
            members.record(Message("保留的原消息", ROOM, sender_id="wxid_test", is_group=True,
                                   session_id="offline", sequence=1))
        finally:
            members.close()
        before = self.store.database.read_bytes()
        preview = migrate(self.store, str(self.source), True)
        self.assertIn("保留当前实例的聊天", "".join(preview["details"]))
        result = migrate(self.store, str(self.source), False)
        self.assertEqual(before, self.store.database.read_bytes())
        for name, content in files.items():
            self.assertEqual((profile / name).read_bytes(), content)
        self.assertEqual(self.store.load()["plugins"]["local_extra"], {"enabled": False, "count": 6})
        original = LLMClient.from_file(self.source / "llm_config.json")
        imported = LLMClient.from_file(self.store.path)
        self.assertEqual(original.chat_timeout, imported.chat_timeout)
        self.assertEqual((original.base_url, original.model, original.chat_reasoning_effort),
                         (imported.base_url, imported.model, imported.chat_reasoning_effort))
        restore(self.store, result["rollback"])
        self.assertTrue(self.store.load()["plugins"]["local_extra"]["enabled"])
        with diagnostic_reader(self.store.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0], 1)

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
        runtime = Runtime(self.store)
        for page in ("people", "room_voice", "room_persona", "memories"):
            operate(runtime, page, {"room": ROOM})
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
