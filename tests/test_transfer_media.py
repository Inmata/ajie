"""用合成实例核对本机备份、恢复预检和资料隔离。"""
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
from ajie.settings import Settings
from ajie.transfer import DB_FILE, backup, restore
from wxbot_framework.app.bootstrap import open_knowledge, startup_services
from wxbot_framework.app.checks import check_runtime
from wxbot_framework.app.runtime import BotApplication
from wxbot_framework.conversation.members import MemberStore
from wxbot_framework.diagnostics.reply_archive import FILE, archive
from wxbot_framework.integrations.media_resources import media_paths, portraits
from wxbot_framework.messaging.message import Message
from wxbot_framework.storage.diagnostic_sqlite import diagnostic_reader


ROOM = "10001@chatroom"
BOT = "wxid_fixture_bot"


class BackupRestoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.profile = self.root / "ajie"
        self.store = Settings(self.profile)

    def configure(self, *, daily=False):
        return self.store.apply(self.store.load()["revision"], {
            "wechat.account": BOT, "members.history_enabled": True, "members.daily_clear": daily,
        }, groups=[{"id": ROOM, "enabled": True}])

    def record(self, *, now=None):
        with closing(MemberStore(self.store.path, BOT, now=now)) as members:
            members.initialize()
            members.record(Message("交班记录", ROOM, sender_id="wxid_fixture_sender", is_group=True,
                                   session_id="synthetic", sequence=1))

    def test_history_recall_follows_restored_speakers_without_mentions(self):
        other = "10002@chatroom"
        for name, proactive, scheduled, rooms in (
                ("proactive", True, False, [ROOM]),
                ("scheduled", False, True, [ROOM, other]),
                ("silent", False, False, [])):
            with self.subTest(name=name):
                store = Settings(self.root / name)
                data = store.apply(store.load()["revision"], {"wechat.account": BOT, "members.history_enabled": True},
                                   groups=[{"id": room, "enabled": True} for room in (ROOM, other)])
                data["plugins"].update(mention_chat={"enabled": False}, memory_recall={"enabled": True},
                                       proactive_chat={"enabled": proactive, "include_rooms": [ROOM]})
                data["hourly_chat"]["enabled"] = scheduled
                store.save(data)
                saved = backup(store)
                store.apply(store.load()["revision"], {"members.history_enabled": False})
                restore(store, saved["id"])
                rows = {item["name"]: item for item in present_plugins(offline_plugins(store))}
                self.assertFalse(rows["mention_chat"]["enabled"])
                self.assertEqual(rows["memory_recall"]["effective_rooms"], rooms)

    def test_restore_keeps_applied_records_without_replaying_archived_changes(self):
        data = self.configure()
        archive_file = self.profile / "resources/applied_upgrade.json"
        archive_file.parent.mkdir()
        payload = {"id": "pending", "account": BOT, "room": ROOM,
                   "remove_aliases": {"示例甲": ["保留称呼"]}, "profiles": [{"name": "未导入的新人物"}]}
        archive_file.write_text(json.dumps(payload), encoding="utf8")
        members, knowledge = open_knowledge(data, self.profile, seed=False)
        with closing(members):
            entity = knowledge.entity(ROOM, "示例甲", aliases=["保留称呼"], pinned=True)
            prior = (BOT, "script-from-earlier-version", "2025-01-02T03:04:05Z")
            with members.connection() as db:
                db.execute("INSERT INTO applied_upgrades VALUES(?,?,?)", prior)
        saved = backup(self.store)
        archive_file.write_text("{}", encoding="utf8")
        restore(self.store, saved["id"])
        self.assertEqual(json.loads(archive_file.read_text("utf8")), payload)
        data = self.store.load()
        self.assertNotIn("upgrade_file", data["maintenance"])
        # 旧键可能随手工配置一起恢复，实际启动也不得执行归档。
        data["maintenance"]["upgrade_file"] = "resources/applied_upgrade.json"
        self.store.save(data)
        app = BotApplication(Path(__file__).resolve().parents[1], self.store)
        self.addCleanup(app.members.close)
        check_runtime(app, self.store, data)
        startup_services(app)
        self.assertEqual(app.knowledge.find_person(ROOM, "保留称呼")["id"], entity["id"])
        self.assertIsNone(app.knowledge.resolve_person(ROOM, "未导入的新人物"))
        rows = app.knowledge.connection().execute("SELECT account, upgrade_id, applied_at FROM applied_upgrades")
        self.assertEqual([tuple(row) for row in rows], [prior])

    def test_restore_keeps_selected_catalog_and_does_not_attach_downloads(self):
        empty = backup(self.store)
        chosen = self.root / "explicit-songs"
        for folder in (chosen, self.root / "Downloads" / "星瞳点歌库"):
            folder.mkdir(parents=True)
            (folder / "曲库.json").write_text('{"songs": []}', encoding="utf-8")
        self.store.apply(self.store.load()["revision"], {"media.songs": str(chosen)})
        selected = backup(self.store)
        with patch.object(Path, "home", return_value=self.root):
            restore(self.store, empty["id"])
            self.assertFalse(self.store.load()["media"]["songs"])
            self.assertEqual(media_paths(self.store.load(), self.profile)["songs"], self.profile / "media/songs")
            restore(self.store, selected["id"])
            self.assertEqual(media_paths(self.store.load(), self.profile)["songs"], chosen)

    def test_restoring_stopped_wal_keeps_the_backup_untouched(self):
        self.configure()
        self.record()
        with closing(sqlite3.connect(self.store.database)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        saved = backup(self.store)
        source = self.profile / "backups" / saved["id"] / "data"
        before = {p.name: p.read_bytes() for p in source.iterdir()}
        self.assertNotIn("chat.sqlite3-wal", before)
        restore(self.store, saved["id"])
        self.assertEqual({p.name: p.read_bytes() for p in source.iterdir()}, before)

    def test_online_backup_and_detached_wal_restore_keep_committed_messages(self):
        self.configure()
        with closing(MemberStore(self.store.path, BOT)) as members:
            members.initialize()
            db = members.connection()
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            members.record(Message("留在日志里的那条", ROOM, sender_id="wxid_fixture_sender", is_group=True,
                                   session_id="synthetic-wal", sequence=1))
            saved = backup(self.store)
            self.assertEqual(saved["counts"]["messages"], 1)
            archived = self.profile / "backups" / saved["id"] / DB_FILE
            # 用同一时刻的主库和独立 WAL 验证恢复时也会带上尚未写回的事务。
            for suffix in ("", "-wal"):
                shutil.copyfile(str(self.store.database) + suffix, str(archived) + suffix)
        restore(self.store, saved["id"])
        with diagnostic_reader(self.store.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0], 1)
        self.assertFalse(archived.with_name(archived.name + "-shm").exists())

    def test_profile_photos_never_follow_a_different_account(self):
        configured = self.store.apply(self.store.load()["revision"], {"wechat.account": BOT})
        saved = backup(self.store)
        prior = self.store.apply(configured["revision"], {"wechat.account": "wxid_previous"})
        image = self.profile / "media/images/example.png"
        image.parent.mkdir(parents=True)
        image.write_bytes(b"previous")
        with self.assertRaisesRegex(ValueError, "账号"):
            restore(self.store, saved["id"])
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

    def test_restore_keeps_the_database_when_all_groups_are_inactive(self):
        data = self.configure()
        self.record()
        stopped = self.store.apply(data["revision"], {}, groups=[{"id": ROOM, "enabled": False}])
        saved = backup(self.store)
        self.store.apply(stopped["revision"], {}, groups=[{"id": ROOM, "enabled": True}])
        restore(self.store, saved["id"])
        data = self.store.load()
        self.assertEqual(data["groups"], {})
        self.assertEqual(data["chat_allowlist"], [])
        self.assertIn(ROOM, data["inactive_groups"])
        self.assertEqual(saved["counts"]["messages"], 1)
        with diagnostic_reader(self.store.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0], 1)
        with self.assertRaisesRegex(ValueError, "至少启用一个群"):
            operate(Runtime(self.store), "people", {"room": ROOM})

    def test_restore_and_rollback_keep_plugins_avatar_and_database_together(self):
        data = self.configure()
        data["plugins"]["local_extra"] = {"enabled": True, "count": 6}
        self.store.save(data)
        files = {"avatar.png": b"portrait", "local_plugins/local_extra/__init__.py": b"class Plugin: pass",
                 "plugin_data/local_extra/note.txt": b"current"}
        for name, content in files.items():
            path = self.profile / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        self.record()
        saved = backup(self.store)
        self.store.set_enabled("local_extra", False)
        for name in files:
            (self.profile / name).write_bytes(b"changed")
        with closing(sqlite3.connect(self.store.database)) as db, db:
            db.execute("DELETE FROM messages")
        result = restore(self.store, saved["id"])
        for name, content in files.items():
            self.assertEqual((self.profile / name).read_bytes(), content)
        self.assertEqual(self.store.load()["plugins"]["local_extra"], {"enabled": True, "count": 6})
        with diagnostic_reader(self.store.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0], 1)
        restore(self.store, result["rollback"])
        self.assertFalse(self.store.load()["plugins"]["local_extra"]["enabled"])
        for name in files:
            self.assertEqual((self.profile / name).read_bytes(), b"changed")
        with diagnostic_reader(self.store.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0], 0)

    def test_restore_rejects_incomplete_database_before_replacing_the_instance(self):
        self.configure()
        self.record()
        saved = backup(self.store)
        archived = self.profile / "backups" / saved["id"] / DB_FILE
        with closing(sqlite3.connect(archived)) as db, db:
            db.execute("DELETE FROM messages")
        live = self.store.load()
        with self.assertRaisesRegex(ValueError, "库内记录数"):
            restore(self.store, saved["id"])
        self.assertEqual(self.store.load(), live)
        with diagnostic_reader(self.store.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0], 1)
        self.assertEqual(len(list((self.profile / "backups").iterdir())), 1)

    def test_busy_scene_rolls_back_the_entire_restore(self):
        saved = backup(self.store)
        live = self.configure()
        self.record()
        avatar = self.profile / "avatar.png"
        avatar.write_bytes(b"current")
        directory = self.profile / ".runtime/local-trace"
        with archive(directory):
            pass
        with closing(sqlite3.connect(directory / FILE)) as lock:
            lock.execute("BEGIN EXCLUSIVE")
            with self.assertRaises(sqlite3.OperationalError):
                restore(self.store, saved["id"])
        self.assertEqual(self.store.load(), live)
        self.assertEqual(avatar.read_bytes(), b"current")
        with diagnostic_reader(self.store.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0], 1)

    def test_daily_clear_is_deferred_until_use_after_restore(self):
        self.configure(daily=True)
        old_day = datetime(2025, 1, 2, 6, tzinfo=timezone.utc)
        self.record(now=lambda: old_day)
        saved = backup(self.store)
        restore(self.store, saved["id"])
        self.assertTrue(self.store.load()["daily_clear"])
        runtime = Runtime(self.store)
        for page in ("people", "room_voice", "room_persona", "memories"):
            operate(runtime, page, {"room": ROOM})
        with diagnostic_reader(self.store.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0], 1)
        new_day = datetime(2025, 1, 3, 6, tzinfo=timezone.utc)
        with closing(MemberStore(self.store.path, BOT, now=lambda: new_day)) as installed:
            installed.initialize()
            self.assertEqual(installed.connection().execute("SELECT count(*) FROM messages").fetchone()[0], 0)
