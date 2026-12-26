"""隔离回放才使用合成账号和房间，新宿主启用实际插件授权。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ajie.settings import Settings
from tools.acceptance.replay import BOT, setup
from wxbot_framework.app.runtime import BotApplication
from wxbot_framework.config import ConfigStore
from wxbot_framework.plugin_engine.context import PluginContext


ROOT = Path(__file__).resolve().parents[1]
ROOM = "10001@chatroom"
OTHER = "10002@chatroom"


class ReplaySettingsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def test_managed_fixture_borrows_media_only_in_selected_room(self):
        store = setup(ROOT, [{"room": ROOM}], self.root / "isolated")
        self.assertIsInstance(store, Settings)
        config = store.load()
        self.assertEqual(config["chat_allowlist"], [ROOM])
        self.assertEqual(config["wechat_account"], BOT)
        self.assertEqual(config["database_file"], "data/chat.sqlite3")
        self.assertTrue(config["history_enabled"])
        self.enterContext(patch.object(PluginContext, "llm", property(lambda ctx: object())))
        app = BotApplication(ROOT, store, backend_factory=lambda: self.fail("隔离测试不启动后端"))
        self.addCleanup(app.members.close)
        self.addCleanup(app.plugins.shutdown)
        app.plugins.reload()
        chat = app.plugins.records["mention_chat"].context
        self.assertTrue(chat.managed_features)
        for feature in ("media.song", "media.voice", "tools.image", "tools.search", "tools.vision", "memory.recall"):
            with self.subTest(feature=feature):
                self.assertTrue(chat.feature_enabled(feature, room=ROOM))
                self.assertFalse(chat.feature_enabled(feature, room=OTHER))
        with chat.service("media.song", ROOM) as player:
            self.assertIsNotNone(player)
            self.assertEqual(player.catalog(), [])
        with chat.service("media.song", OTHER) as player:
            self.assertIsNone(player)

    def test_helper_fixture_keeps_split_config_and_original_gateway_reference(self):
        source = self.root / "helper"
        (source / "plugins/mention_chat").mkdir(parents=True)
        (source / "plugins/mention_chat/plugin.json").write_text("{}", encoding="utf-8")
        (source / "bot_config.example.json").write_text('{"plugins": {}, "text_send_delay": {}}', encoding="utf-8")
        home = self.root / "isolated"
        home.mkdir()
        gateway = self.root / "external-gateway.json"
        store = setup(source, [{"room": ROOM}], home, gateway)
        self.assertIs(type(store), ConfigStore)
        config = store.load()
        self.assertNotIn("ajie_version", config)
        self.assertEqual(config["llm_config_file"], str(gateway))
        self.assertFalse(config["plugins"]["mention_chat"]["tools"]["enabled"])
        members = json.loads((home / "members_config.json").read_text(encoding="utf-8"))
        self.assertEqual(members["groups"], {ROOM: []})
        self.assertEqual(members["database_file"], "snapshot.db")
