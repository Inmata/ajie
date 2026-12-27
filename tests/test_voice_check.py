"""用合成的 PCM 覆盖离线校验流程，测试不启动音色模型或播放声音。"""
from array import array
from importlib.util import find_spec
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

from tools import voice_check
from wxbot_framework.integrations import voice_synth
from wxbot_framework.integrations.voice_local import _speech_plan, _spoken_text, speech_units


def wav(pcm):
    output = BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(pcm)
    return output.getvalue()


def signal(ms):
    return array("h", ((i * 131 % 10000) - 5000 for i in range(16 * ms))).tobytes()


class VoiceCheckTests(unittest.TestCase):
    def system_speech(self):
        self.enterContext(patch.object(voice_synth.subprocess, "CREATE_NO_WINDOW", 0, create=True))
        return self.enterContext(patch.object(voice_synth.subprocess, "run"))

    def test_spoken_forms_for_short_mixed_requests_and_letter_runs(self):
        def passages(text):
            return _speech_plan(text, "星瞳")[2]

        for text in ("这是 AI", "这是 ai", "这是ai", "这是Ai。", "这是a.i."):
            with self.subTest(text=text):
                self.assertEqual(passages(text), [("zh", "这是"), ("en", "ay. eye.")])
        for text in ("甲 a 乙 b 丙 c", "甲 A 乙 b 丙 C", "甲a乙B丙c"):
            self.assertEqual([(k, t.replace(" ", "")) for k, t in passages(text)], [("auto", "甲，ay乙B丙C")])
        self.assertEqual(passages("这里是 a，那里是 b。"), [("auto", "这里是，ay，那里是 B。")])
        self.assertEqual(passages("这是 b"), [("auto", "这是 B")])
        for text in ("abcdefg", "ABCDEFG"):
            self.assertEqual(passages(text), [("en", "ay B C D E F G")])
        self.assertEqual(_spoken_text("试试gpu和Cpu"), "试试G P U和C P U")
        for text in ("Alice has a cat.", "Alex and Aiko", "看看OpenAI和Aiko", "APPLE", "请念 a cup of tea"):
            self.assertEqual(_spoken_text(text), text)

    def test_dotted_initials_are_not_full_stops_inside_chinese(self):
        text = "Aiko 在第 4 页标了 A.I. 和 G.P.U. 的例子。"
        self.assertEqual(_spoken_text(text), "Aiko 在第 4 页标了 ay eye 和 G P U 的例子。")
        self.assertEqual(_spoken_text("答案是 A.I.\n下一题。"), "答案是 ay eye.\n下一题。")
        self.assertEqual([u["text"] for u in speech_units(text) if u["spell"]], ["AI", "GPU"])

    def test_timing_distinguishes_ends_from_internal_pause(self):
        data = wav(bytes(3200) + signal(200) + bytes(9600) + signal(400) + bytes(6400))
        self.assertEqual(voice_check.measure(data), {
            "duration_ms": 1200, "leading_ms": 100, "longest_pause_ms": 300, "trailing_ms": 200})
        with self.assertRaisesRegex(ValueError, "发声"):
            voice_check.measure(wav(bytes(3200)))

    def test_only_whole_trailing_zero_samples_removed(self):
        windows = self.system_speech()
        content = bytes(480) + signal(150) + bytes(16000) + signal(100) + b"\x01\x00"
        for duration in (20, 700):
            with self.subTest(duration=duration):
                windows.return_value = SimpleNamespace(stdout=content + bytes(32 * duration))
                result = voice_synth.synthesize_voice("第 8 页写着 AI。")
                with wave.open(BytesIO(result)) as stream:
                    self.assertEqual(stream.readframes(stream.getnframes()), content + bytes(32 * min(140, duration)))
                units = json.loads(windows.call_args.kwargs["input"])
                self.assertEqual("".join(u["text"] for u in units), "第 8 页写着 AI。")
        windows.return_value = SimpleNamespace(stdout=bytes(32000))
        with self.assertRaisesRegex(ValueError, "没有音频"):
            voice_synth.synthesize_voice("AI")

    def test_missing_local_audio_fails_the_listening_check(self):
        local = SimpleNamespace(synthesize=lambda voice, sentence: None)
        with self.assertRaisesRegex(ValueError, "sample 未得到完整音频"):
            voice_check.check("sample", "听 AI 课。", voice="音色", local=local)

    @unittest.skipUnless(find_spec("pysilk"), "SILK 往返需要 silk-python")
    def test_selected_role_audio_is_encoded_instead_of_system_speech(self):
        calls = []

        def synthesize(voice, text):
            calls.append((voice, text))
            return wav(signal(410))

        result = voice_check.check("sample", "听 AI 课。", local=SimpleNamespace(synthesize=synthesize), voice="音色")
        self.assertEqual(calls, [("音色", "听 AI 课。")])
        self.assertEqual(result["voice"], "音色")
        self.assertEqual(result["packet_ms"], 420)
        self.assertEqual(result["silk"]["duration_ms"], 420)

    @unittest.skipUnless(find_spec("pysilk"), "SILK 往返需要 silk-python")
    def test_silk_round_trip_keeps_original_text_and_both_listening_files(self):
        self.system_speech().return_value = SimpleNamespace(stdout=bytes(3200) + signal(410) + bytes(3200))
        with TemporaryDirectory() as directory:
            path = Path(directory)
            line = "AI 第 3 页。"
            result = voice_check.check("sample", line, output=path)
            self.assertEqual(result["text"], line)
            self.assertEqual(result["wav"]["duration_ms"], 610)
            self.assertEqual(result["silk"]["duration_ms"], result["packet_ms"])
            self.assertEqual(result["packet_ms"], 620)
            self.assertEqual(voice_check.measure((path / "sample.wav").read_bytes()), result["wav"])
            self.assertEqual(voice_check.measure((path / "sample-silk.wav").read_bytes()), result["silk"])
