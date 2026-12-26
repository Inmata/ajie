"""仅用合成索引、占位资源和独立协议子进程验证媒体目录及卸载。"""
import json
import logging
import os
import subprocess
import sys
import unittest
from contextlib import nullcontext
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from support.recyclable_tempdir import RecyclableTemporaryDirectory
from test_voice_reply import WORKER

from plugins.image_generation.portraits import RoomPortraits
from plugins.song_request.songs import Songbook
from plugins.voice_reply.voice import VoiceReply, voice_parts
from wxbot_framework.integrations.media_resources import media_paths, media_status, portraits
from wxbot_framework.integrations.voice_asr import VoiceTranscriber
from wxbot_framework.integrations.voice_local import LocalVoice, _spoken_text, _voice_samples, speech_units
from wxbot_framework.integrations.voice_trace import VoiceTrace
from wxbot_framework.sdk import Message, PluginContext

SCRATCH = Path(__file__).resolve().parent.parent / ".runtime/tests"
ROOM = "123@chatroom"


class MediaTests(unittest.TestCase):
    def setUp(self):
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(RecyclableTemporaryDirectory(dir=SCRATCH))).resolve()
        self.paths = media_paths({"media": {"songs": "", "voice": ""}}, self.root)

    def role(self, directory):
        for folder in ("parrots-src", "deps-zh", "nltk-data", "parrots-chinese-roberta-wwm-ext-large",
                       "parrots-chinese-hubert-base", "venv/Scripts", "speakers/XingTong"):
            (directory / folder).mkdir(parents=True)
        (directory / "venv/Scripts/python.exe").write_bytes(b"fixture")
        for file in ("config.json", "ref.wav", "gpt.ckpt", "sovits.pth"):
            (directory / "speakers/XingTong" / file).write_bytes(b"fixture")

    def test_inventory_uses_instance_paths_and_never_starts_a_worker(self):
        self.assertEqual(self.paths["asr"], self.root / "media/voice-asr")
        self.assertTrue(all(not info["available"] for info in media_status({}, self.root).values()))
        self.assertFalse((self.root / "media").exists())
        albums = self.root / "custom"
        albums.mkdir()
        cfg = {"media": {"songs": str(albums)}}
        rows = [{"title": "测试标题", "artist": "测试者", "audio": "声道一.wav", "vocalAudio": "声道二.wav"}]
        (albums / "曲库.json").write_text(json.dumps({"songs": rows}), encoding="utf-8")
        for file in ("声道一.wav", "声道二.wav"):
            (albums / file).write_bytes(b"fixture")
        self.paths["asr"].mkdir(parents=True)
        for file in ("model.int8.onnx", "tokens.txt"):
            (self.paths["asr"] / file).write_bytes(b"fixture")
        self.role(self.paths["voice"])
        with patch.object(subprocess, "Popen", side_effect=AssertionError("检查时不得执行进程")):
            items = media_status(cfg, self.root)
        self.assertEqual(items["songs"]["path"], str(albums))
        self.assertEqual(items["songs"]["count"], 1)
        self.assertIn("清唱 1 项", items["songs"]["detail"])
        self.assertEqual(items["voice"]["count"], 1)
        self.assertEqual(LocalVoice.available_voices(self.paths["voice"]), ("星瞳",))
        self.assertFalse(items["images"]["available"])
        self.assertNotIn("model.int8.onnx", items["asr"]["missing"])
        song = Songbook(albums).catalog()[0]
        self.assertEqual(song.audio, albums / "声道一.wav")
        self.assertEqual(song.vocal_audio, albums / "声道二.wav")
        (albums / "曲库.json").write_text("broken")
        self.assertFalse(media_status(cfg, self.root)["songs"]["available"])

    def test_tracks_and_photos_cannot_escape_their_directory_or_cross_rooms(self):
        albums = self.paths["songs"]
        albums.mkdir(parents=True)
        for bad in ("../other.wav", str(self.root / "other.wav"), 3):
            row = {"title": "临时测试", "artist": "测试者", "audio": bad}
            (albums / "曲库.json").write_text(json.dumps({"songs": [row]}))
            with self.assertRaises(ValueError):
                Songbook(albums).catalog()
        folder = self.paths["images"] / ROOM / "7-样例"
        folder.mkdir(parents=True)
        (folder / "a.jpg").write_bytes(b"fixture")
        preferred = folder / "默认.webp"
        preferred.write_bytes(b"fixture")
        candidate = {"id": 7, "name": "测试人物", "aliases": ["测试别名"]}
        book = RoomPortraits(ROOM, [candidate], 100, directory=self.paths["images"])
        self.assertEqual(book.portrait_id("测试别名"), 7)
        self.assertEqual(list(portraits(self.paths["images"], ROOM, 100)), [(7, preferred)])
        self.assertFalse(RoomPortraits("888@chatroom", [candidate], 100, directory=self.paths["images"]).people)
        self.assertFalse(RoomPortraits(ROOM, [candidate], 2, directory=self.paths["images"]).people)
        self.assertEqual(media_status({}, self.root)["images"]["count"], 1)

    def test_voice_and_song_recheck_features_at_the_delivery_boundary(self):
        enabled = set()
        ctx = PluginContext("example", {}, None, {"voice.send"}, managed_features=True,
                            feature_options=lambda key, room: {} if key in enabled else None)
        ctx.reply_voice = Mock(return_value=True)
        message = Message("测试", ROOM, is_group=True)
        book = Songbook(self.paths["songs"])
        self.assertEqual(book.respond(message, ctx, None, None, None), "")
        voice = VoiceReply()
        self.addCleanup(voice.close)
        self.assertIsNone(voice.send(message, ctx, "测试", voice="星瞳", guard=nullcontext))
        enabled.add("media.voice")
        voice._voices = ("星瞳",)

        def synthesize(*_):
            enabled.clear()
            return b"fixture"

        voice._local = SimpleNamespace(synthesize=synthesize, close=lambda: None)
        self.assertIsNone(voice.send(message, ctx, "AI 开会", voice="星瞳", guard=nullcontext))
        self.assertEqual(book.respond(message, ctx, None, None, None), "")
        ctx.reply_voice.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "语音工作进程使用 Windows 进程选项")
    def test_custom_voice_root_lazy_start_transcript_and_shutdown(self):
        directory = self.root / "自定义音色"
        self.role(directory)
        recorder = subprocess.Popen
        invocations = []

        def worker(args, **options):
            invocations.append((args[0], options["cwd"]))
            return recorder([sys.executable, "-u", "-c", WORKER, "0", "echo"], **options)

        cache = self.root / "当前实例" / "voice-cache"
        voice = VoiceReply(cache_directory=cache)
        self.addCleanup(voice.close)
        ctx = SimpleNamespace(logger=logging.getLogger("test.voice"), reply_voice=Mock(return_value=True))
        message, text = Message("朗读", ROOM), "小雨在看 AI 文档。"
        with patch.object(subprocess, "Popen", side_effect=worker):
            voice.start(ctx.logger, directory=directory)
            self.assertEqual(invocations, [])
            self.assertTrue(voice.send(message, ctx, text, voice="星瞳", guard=nullcontext))
        self.assertEqual(invocations, [(str(directory / "venv/Scripts/python.exe"), cache)])
        self.assertTrue(cache.is_dir())
        ctx.reply_voice.assert_called_once_with(message, text.encode(), transcript=text, delivery_guard=nullcontext)
        local = voice._local
        voice.close()
        self.assertIsNotNone(local._process.poll())
        self.assertFalse(local._reader.is_alive())
        self.assertFalse(local._diagnostics.is_alive())

    def test_asr_close_drops_recognizer_and_never_decodes_new_messages(self):
        recognizer = VoiceTranscriber.__new__(VoiceTranscriber)
        recognizer._recognizer = object()
        recognizer.close()
        self.assertIsNone(recognizer._recognizer)
        self.assertEqual(recognizer.transcribe(b"#!SILK_V3", "<voicemsg/>"), "")

    def test_chinese_spoken_codes_keep_their_digits_and_negative_decimal_places(self):
        from wxbot_framework.integrations.voice_local import _spoken_numbers

        self.assertEqual(_spoken_numbers("把 USB-C 线接到 A2 口，表上是 -3.5，再等 2 秒。"),
                         "把 U S B C 线接到 A 二 口，表上是 负3点五，再等 2 秒。")
        self.assertEqual(_spoken_numbers("编号 WS208，读数−12.05"), "编号 W S 二零八，读数负12点零五")
        for original in ("版本 v2.1 和 USB 接口", "日付はA2、気温は-3.5度", "A2, USB-C, -12.05",
                         "12-13.4 厘米，3.5 - 2.0", "代码 Alice42，上车 7:05。"):
            self.assertEqual(_spoken_numbers(original), original)

    def test_spelled_identifier_preserves_latin_letters_and_embedded_zero(self):
        from wxbot_framework.integrations.voice_local import _spoken_numbers

        for name in ("KZ508", "K、Z、5、0、8", "K，Z，五，零，八", "K Z 五零八"):
            self.assertEqual(_spoken_numbers(f"领取 {name}。"), "领取 K zee 五零八。")
        self.assertEqual(_spoken_numbers("选项 A、B，下一题是 C"), "选项 A、B，下一题是 C")

    def test_identifier_with_chinese_digits_keeps_one_pronunciation(self):
        from wxbot_framework.integrations.voice_local import _spoken_numbers

        for name in ("RJ三零四", "RJ 304", "R J三零四", "RJ、三、零、四", "R J 3 0 4"):
            self.assertEqual(_spoken_numbers(f"取件码是{name}。"), "取件码是R J 三零四。")
        self.assertEqual(_spoken_numbers("AI一下，温度计显示 AB12.5"), "AI一下，温度计显示 AB12.5")

    def test_mixed_names_numbers_and_abbreviations_do_not_change_the_transcript(self):
        text = "Aiko 在第 9 页标了 AI、GPU、CPU，还有 API。"
        self.assertEqual(_spoken_text(text), "Aiko 在第 9 页标了 ay eye、G P U、C P U，还有 ay P eye。")
        self.assertEqual([unit["text"] for unit in speech_units(text) if unit["spell"]], ["AI", "GPU", "CPU", "API"])
        self.assertEqual(_spoken_text("人名 Kai 和 Alice，时间 9:40。"), "人名 Kai 和 Alice，时间 9:40。")
        long = "甲" * 79 + "AI" + "乙" * 78 + "GPU" + "最后一句。"
        chunks = voice_parts(long)
        self.assertEqual("".join(chunks), long)
        self.assertTrue(any("AI" in chunk for chunk in chunks))
        self.assertTrue(any("GPU" in chunk for chunk in chunks))

    @unittest.skipUnless(find_spec("numpy"), "采样检查需要 NumPy")
    def test_role_model_receives_distinct_letter_tokens_in_language_order(self):
        import numpy as np

        model = SimpleNamespace(sampling_rate=1000, predict=Mock(return_value=np.full(250, 0.1)))
        with patch.dict(sys.modules, {"torch": SimpleNamespace(manual_seed=Mock())}):
            audio = _voice_samples(model, "今天 AI 开讲，GPU 正忙。", VoiceTrace("test", lambda _: None))
        actual = [(call.kwargs["text_language"], call.args[0]) for call in model.predict.call_args_list]
        self.assertEqual(actual, [("zh", "今天"), ("en", "ay eye"), ("zh", "开讲，"), ("en", "G P U"), ("zh", "正忙。")])
        self.assertEqual(len(audio), 1250)


if __name__ == "__main__":
    unittest.main()
