"""隔离回放才使用合成账号和房间，新宿主启用实际插件授权。"""
from contextlib import ExitStack, closing
import json
import sys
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

    def test_voice_worker_uses_the_requested_resources_and_only_writes_to_isolated_cache(self):
        from tools.acceptance.replay import Events, install_adapters
        from wxbot_framework.integrations import voice_local

        worker = self.root / "星瞳测试.py"
        worker.write_text(
            "from pathlib import Path\nimport sys, socket\n"
            "assert sys.argv[1] == '星瞳' and socket.getaddrinfo.__name__ == 'blocked'\n"
            "Path('loaded').write_text(sys.argv[2], encoding='utf8')\n"
            "sys.stdout.buffer.write(b'READY\\n')\nsys.stdout.flush()\nsys.stdin.buffer.read(1)\n", encoding="utf8")
        home = self.root / "isolated"
        data = self.root / "模型目录"
        with ExitStack() as stack:
            stack.enter_context(patch.object(voice_local, "__file__", str(worker)))
            stack.enter_context(patch.object(voice_local, "_PYTHON", Path(sys.executable)))
            stack.enter_context(patch.object(voice_local, "_RUNTIME", data))
            stack.enter_context(patch.object(voice_local.LocalVoice, "available_voices", return_value=("星瞳",)))
            self.assertTrue(install_adapters(stack, Events([], None), {}, True, True, set(), home=home))
            with closing(voice_local.LocalVoice("星瞳", cache_directory=home / "cache")) as voice:
                voice.wait_ready()
            self.assertEqual((home / "cache/loaded").read_text("utf8"), str(data))
            with self.assertRaisesRegex(OSError, "隔离回放"):
                voice_local.LocalVoice("星瞳", cache_directory=self.root)

    def test_only_synthetic_speech_is_kept_for_listening(self):
        from io import StringIO
        from tools.acceptance.replay import CASE, Events, Receiver, bound
        from wxbot_framework.integrations.voice_encode import TENCENT_HEADER

        cases = [{"case_id": key, "room": ROOM, "cohort": key} for key in ("synthetic", "history")]
        cases.append({"case_id": "song", "room": ROOM, "cohort": "synthetic",
                      "receipts": [{"kind": "voice", "status": "submitted", "output": "唱了测试（清唱）"}]})
        stream = StringIO()
        receiver = Receiver(Events(cases, stream), audio_out=self.root)
        packet = TENCENT_HEADER + b"\x01\x00\x10"
        for case in cases:
            with bound(CASE, case["case_id"]):
                receiver.send_voice(ROOM, packet)
        audio, = self.root.glob("*.silk")
        self.assertEqual(audio.name, "voice-1.silk")
        self.assertEqual(audio.read_bytes(), packet)
        seen = [row for row in map(json.loads, stream.getvalue().splitlines()) if row["kind"] == "received"]
        self.assertEqual([row["audio_ms"] for row in seen], [20, 20, 20])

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
