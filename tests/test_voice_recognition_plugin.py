"""用合成微信语音包经过接收队列和本地识别入口，不连接微信或加载真实模型。"""
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from test_framework import wait_for
from ajie.runtime import Runtime
from ajie.settings import Settings
from support.recyclable_tempdir import RecyclableTemporaryDirectory
from wxbot_framework.app.bootstrap import startup_services
from wxbot_framework.app.runtime import BotApplication
from wxbot_framework.integrations.wechat import NativeTextBackend


ROOT = Path(__file__).resolve().parents[1]
ROOM, OTHER = "10001@chatroom", "20002@chatroom"
BOT, HUMAN = "wxid_voice_fixture", "wxid_voice_speaker"
PLUGIN = "voice_recognition"


class VoiceRecognitionTests(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(RecyclableTemporaryDirectory())).resolve()
        self.directory = self.resources(self.home / "media" / "voice-asr")
        self.loaded, self.decoded, self.received = [], [], []
        self.started, self.release = threading.Event(), threading.Event()
        self.release.set()
        self.failure = None
        self.enterContext(patch.dict(sys.modules, {
            "pysilk": SimpleNamespace(decode=self.decode),
            "sherpa_onnx": SimpleNamespace(OfflineRecognizer=SimpleNamespace(from_sense_voice=self.model)),
        }))
        self.store = Settings(self.home)
        data = self.store.load()
        data.update(wechat_account=BOT, groups={ROOM: [], OTHER: []}, chat_allowlist=[ROOM, OTHER],
                    history_enabled=True, daily_clear=False)
        for options in data["plugins"].values():
            options["enabled"] = False
        self.store.save(data)
        self.app = BotApplication(ROOT, self.store)
        self.addCleanup(self.app.stop)
        startup_services(self.app)
        self.plugins = self.app.plugins

    def resources(self, path):
        path.mkdir(parents=True)
        for name in ("model.int8.onnx", "tokens.txt"):
            (path / name).write_bytes(b"synthetic")
        return path

    def model(self, model, tokens, **kwargs):
        self.loaded.append((Path(model), Path(tokens)))
        if self.failure:
            raise self.failure
        stream = SimpleNamespace(result=SimpleNamespace(text="合成语音正文"),
                                 accept_waveform=lambda rate, samples: None)
        return SimpleNamespace(create_stream=lambda: stream, decode_stream=lambda stream: None)

    def decode(self, source, target, rate):
        self.decoded.append((source.read(), rate))
        self.started.set()
        self.release.wait(3)
        target.write(b"\x00\x01")

    def connect(self):
        backend = self.app._make_backend()
        self.addCleanup(backend.stop)
        raw = backend.raw
        raw._read_account = lambda: BOT
        raw.start = raw._prepare_channel
        backend.start(self.received.append)
        self.app._connection_ready = True
        return backend

    def offer(self, backend, room=ROOM, *, sender=HUMAN, body=None):
        from filehelper_service import ReceivedMediaMessageV5

        audio = b"#!SILK_V3"
        packet = ReceivedMediaMessageV5(
            type=34 if body is None else 1, sender=room.encode(), receiver=BOT.encode(),
            text=(sender + ":\n" + (body or "<voicemsg/>")).encode(), sequence=9, native_message_id=9)
        if body is None:
            packet.payload_size = len(audio)
            packet.payload[:len(audio)] = audio
        mapped = backend.raw._map_message(packet)
        if mapped:
            backend.raw._publish_message(mapped)

    def drain(self, backend):
        backend.raw._voice_worker.submit(lambda: None).result(timeout=3)

    def test_native_receiver_only_transcribes_permitted_rooms_and_never_own_messages(self):
        self.assertTrue(self.plugins.configure(PLUGIN, {"enabled": True, "exclude_rooms": [ROOM, OTHER]})["ok"])
        silent = self.connect()
        self.assertIsNone(silent.raw.transcriber)
        self.assertFalse(silent.raw.voice_rooms)
        self.assertFalse(self.loaded)
        self.assertTrue(self.plugins.configure(PLUGIN, {"exclude_rooms": [ROOM]})["ok"])
        self.assertTrue(self.app.reconnect_event.is_set())
        backend = self.connect()
        self.assertEqual(backend.raw.voice_rooms, {OTHER})
        self.assertEqual(backend.raw.trace_rooms, {ROOM, OTHER})
        self.offer(backend, ROOM)
        self.offer(backend, OTHER, sender=BOT)
        self.offer(backend, OTHER)
        self.drain(backend)
        self.assertEqual(self.loaded, [(self.directory / "model.int8.onnx", self.directory / "tokens.txt")])
        self.assertEqual(self.decoded, [(b"#!SILK_V3", 16000)])
        message, = self.received
        self.assertEqual((message.chat_id, message.sender_id, message.data["context_kind"], message.text),
                         (OTHER, HUMAN, "voice", "合成语音正文"))

    def test_reconnect_reuses_model_and_old_queue_cannot_run_after_room_change(self):
        self.assertTrue(self.plugins.enable(PLUGIN)["ok"])
        first = self.connect()
        recognizer = first.raw.transcriber.recognizer
        first.stop()
        self.assertIsNotNone(recognizer._recognizer)
        second = self.connect()
        self.assertIs(second.raw.transcriber.recognizer, recognizer)
        self.assertEqual(len(self.loaded), 1)
        queued = threading.Event()
        self.addCleanup(queued.set)
        second.raw._voice_worker.submit(queued.wait, 3)
        self.offer(second, ROOM)
        self.assertTrue(self.plugins.configure(PLUGIN, {"include_rooms": [OTHER]})["ok"])
        self.assertIsNone(recognizer._recognizer)
        queued.set()
        self.drain(second)
        self.assertFalse(self.decoded)
        third = self.connect()
        self.assertEqual(third.raw.voice_rooms, {OTHER})
        self.assertEqual(len(self.loaded), 2)
        self.offer(second, OTHER)
        self.offer(third, OTHER)
        self.drain(second)
        self.drain(third)
        self.assertEqual(len(self.received), 1)
        self.assertEqual(self.received[0].session_id, third.session_id)

    def test_busy_decode_refuses_release_then_disable_invalidates_old_listener(self):
        self.assertTrue(self.plugins.enable(PLUGIN)["ok"])
        backend = self.connect()
        recognizer = backend.raw.transcriber.recognizer
        self.release.clear()
        self.addCleanup(self.release.set)
        self.offer(backend)
        self.assertTrue(self.started.wait(2))
        self.assertEqual(self.plugins.disable(PLUGIN)["state"], "draining")
        self.assertFalse(self.plugins.has_feature("media.asr", room=ROOM))
        self.assertEqual(self.plugins.reload(PLUGIN)[0]["state"], "busy")
        self.assertIsNotNone(recognizer._recognizer)
        self.release.set()
        self.drain(backend)
        self.assertEqual(len(self.received), 1)
        wait_for(lambda: recognizer._recognizer is None)
        self.assertNotIn(PLUGIN, self.plugins.records)
        self.offer(backend)
        self.drain(backend)
        self.assertEqual(len(self.decoded), 1)
        disabled = self.connect()
        self.assertIsNone(disabled.raw.transcriber)
        self.assertFalse(disabled.raw.voice_rooms)

    def test_resource_replacement_rejects_missing_files_and_loads_new_model_only_when_connected(self):
        self.assertTrue(self.plugins.enable(PLUGIN)["ok"])
        previous = self.connect()
        recognizer = previous.raw.transcriber.recognizer
        data = self.store.load()
        new = self.home / "new-asr"
        data["media"]["asr"] = str(new)
        self.store.save(data)
        with self.assertLogs("Plugins", "ERROR"):
            self.assertFalse(self.plugins.reload(PLUGIN)[0]["ok"])
        self.offer(previous)
        self.drain(previous)
        self.assertEqual(len(self.received), 1)
        self.assertIsNotNone(recognizer._recognizer)
        self.resources(new)
        self.assertTrue(self.plugins.reload(PLUGIN)[0]["ok"])
        self.assertIsNone(recognizer._recognizer)
        self.assertEqual(len(self.loaded), 1)
        current = self.connect()
        self.assertEqual(self.loaded[-1], (new / "model.int8.onnx", new / "tokens.txt"))
        self.assertEqual(len(self.loaded), 2)
        self.assertTrue(self.plugins.disable(PLUGIN)["ok"])
        self.assertIsNone(current.raw.transcriber.recognizer._recognizer)

    def test_failed_model_does_not_interrupt_text_and_next_connection_can_recover(self):
        runtime = Runtime(self.store)
        self.assertEqual(runtime.voice_recognition_status(), {"state": "stopped", "rooms": 0, "failure": ""})
        runtime.app = self.app
        runtime.thread = SimpleNamespace(is_alive=lambda: True)
        self.assertEqual(runtime.voice_recognition_status(), {"state": "disabled", "rooms": 0, "failure": ""})
        self.assertTrue(self.plugins.enable(PLUGIN)["ok"])
        self.assertEqual(runtime.voice_recognition_status(), {"state": "waiting", "rooms": 0, "failure": ""})
        self.failure = RuntimeError("fixture-private-model-details")
        with self.assertLogs("Plugin.voice_recognition", "WARNING") as logs:
            text_only = self.connect()
        self.assertNotIn("fixture-private", str(logs.output))
        self.assertIsNone(text_only.raw.transcriber)
        self.assertFalse(text_only.raw.voice_rooms)
        self.assertEqual(runtime.voice_recognition_status(), {"state": "failed", "rooms": 0, "failure": "model"})
        self.offer(text_only, body="普通文字")
        self.assertEqual([m.text for m in self.received], ["普通文字"])
        self.failure = None
        recovered = self.connect()
        self.assertEqual(runtime.voice_recognition_status(), {"state": "ready", "rooms": 2, "failure": ""})
        self.offer(recovered)
        self.drain(recovered)
        self.assertEqual([m.text for m in self.received], ["普通文字", "合成语音正文"])
        self.assertTrue(self.plugins.disable(PLUGIN)["ok"])
        self.assertEqual(runtime.voice_recognition_status(), {"state": "disabled", "rooms": 0, "failure": ""})

    def test_removed_resources_and_dependency_failures_have_distinct_safe_statuses(self):
        self.assertTrue(self.plugins.enable(PLUGIN)["ok"])
        model_path = self.directory / "model.int8.onnx"
        model_path.unlink()
        with self.assertLogs("Plugin.voice_recognition", "WARNING"):
            self.connect()
        self.assertEqual(self.app.transcription, (0, "resources"))
        model_path.write_bytes(b"synthetic")
        self.failure = ImportError("private-target")
        with self.assertLogs("Plugin.voice_recognition", "WARNING") as logs:
            self.connect()
        self.assertNotIn("private-target", str(logs.output))
        self.assertEqual(self.app.transcription, (0, "dependency"))

        self.failure = OSError("private-path")
        with self.assertLogs("Plugin.voice_recognition", "WARNING"):
            self.connect()
        self.assertEqual(self.app.transcription, (0, "io"))

    def test_standalone_backend_still_releases_its_own_recognizer(self):
        backend = NativeTextBackend(ROOT, {"media": {"asr": str(self.directory)}}, voice_rooms={ROOM})
        recognizer = backend.raw.transcriber
        self.assertIsNotNone(recognizer._recognizer)
        backend.stop()
        self.assertIsNone(recognizer._recognizer)
