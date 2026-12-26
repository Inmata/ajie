"""语音提供方的注册、冷启动和资源释放均不依赖对话插件。"""
from contextlib import nullcontext
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from plugins.voice_reply import Plugin
from plugins.voice_reply.voice import LocalVoice, VoiceReply
from wxbot_framework.sdk import Message


class VoiceProviderTests(TestCase):
    def test_installing_and_removing_tones_in_place_keeps_the_warm_worker(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        for directory in ("parrots-src", "deps-zh", "nltk-data", "parrots-chinese-roberta-wwm-ext-large",
                          "parrots-chinese-hubert-base", "venv/Scripts"):
            (root / directory).mkdir(parents=True)
        (root / "venv/Scripts/python.exe").touch()

        def add_voice(folder):
            speaker = root / "speakers" / folder
            speaker.mkdir(parents=True)
            for file in ("config.json", "ref.wav", "gpt.ckpt", "sovits.pth"):
                (speaker / file).touch()
            return speaker

        add_voice("XingTong")
        ctx = SimpleNamespace(logger=logging.getLogger("test.voice.provider"))
        service = VoiceReply(media_paths={"voice": root})
        with (patch.object(LocalVoice, "__init__", return_value=None) as launch,
              patch.object(LocalVoice, "synthesize", return_value=b"synthetic") as synthesize,
              patch.object(LocalVoice, "close") as close):
            try:
                service._ensure_started(ctx.logger)
                self.assertEqual(service._synthesize(ctx, "一", "星瞳", automatic=False)[0], b"synthetic")
                added = add_voice("Azusa")
                self.assertEqual(service._synthesize(ctx, "二", "阿梓", automatic=False)[0], b"synthetic")
                (added / "ref.wav").unlink()
                self.assertIsNone(service._synthesize(ctx, "三", "阿梓", automatic=False)[0])
                self.assertEqual(service._synthesize(ctx, "四", "星瞳", automatic=False)[0], b"synthetic")
                self.assertEqual([call.args[0] for call in synthesize.call_args_list], ["星瞳", "阿梓", "星瞳"])
                launch.assert_called_once_with("星瞳", directory=root)
                close.assert_not_called()
            finally:
                service.close()

    def test_service_lifetime_and_resource_root_belong_to_provider(self):
        root = Path("offline-voice")
        provider = SimpleNamespace(members=SimpleNamespace(history_enabled=False),
                                   media_paths={"voice": root}, data_dir=Path("instance/plugin_data/voice_reply"),
                                   provide=Mock(), allows_room=Mock(return_value=True))
        consumer = SimpleNamespace(logger=logging.getLogger("test.voice.provider"),
                                   feature_enabled=Mock(return_value=True), reply_voice=Mock(return_value=True))
        message = Message("测试", "701@chatroom", is_group=True)
        plugin = Plugin()
        with self.assertRaisesRegex(ValueError, "聊天记录"):
            plugin.on_load(provider)
        plugin.on_unload(provider)
        provider.provide.assert_not_called()

        provider.members.history_enabled = True
        with patch("plugins.voice_reply.voice.LocalVoice") as worker:
            worker.available_voices.return_value = ("测试音色",)
            worker.return_value.synthesize.return_value = b"offline-audio"
            plugin.on_load(provider)
            self.addCleanup(plugin.on_unload, provider)
            name, service = provider.provide.call_args.args
            self.assertEqual(name, "media.voice")
            self.assertFalse(service.fixed(message, None))
            def speak():
                return list(service.deliver(message, consumer, "两段", voice="测试音色", guard=nullcontext, split=True))

            consumer.feature_enabled.return_value = False
            self.assertEqual(speak(), [])
            worker.available_voices.assert_not_called()
            worker.assert_not_called()
            consumer.feature_enabled.return_value = True

            def disable_during_render(*args, **kwargs):
                consumer.feature_enabled.return_value = False
                return b"offline-audio"

            worker.return_value.synthesize.side_effect = disable_during_render
            with patch("plugins.voice_reply.voice.voice_parts", return_value=["一", "二"]):
                self.assertEqual(speak(), [None])
                self.assertEqual(speak(), [])
            worker.available_voices.assert_called_once_with(root)
            worker.assert_called_once_with("测试音色", directory=root, cache_directory=provider.data_dir / "cache")
            self.assertEqual([c.kwargs["transcript"] for c in consumer.reply_voice.call_args_list], ["一", "二"])
            consumer.feature_enabled.return_value = True
            provider.allows_room.side_effect = [True, False]
            self.assertIsNone(service.send(message, consumer, "已撤回授权", voice="测试音色", guard=nullcontext))
            provider.allows_room.assert_called_with(message.chat_id)

            plugin.on_unload(provider)
            worker.return_value.close.assert_called_once()
            self.assertIsNone(service.send(message, consumer, "三", voice="测试音色", guard=nullcontext))
            self.assertEqual(consumer.reply_voice.call_count, 2)
            self.assertEqual(worker.call_count, 1)
