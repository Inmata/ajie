"""语音提供方的注册、冷启动和资源释放均不依赖对话插件。"""
from contextlib import nullcontext
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from plugins.voice_reply import Plugin
from wxbot_framework.sdk import Message


class VoiceProviderTests(TestCase):
    def test_service_lifetime_and_resource_root_belong_to_provider(self):
        root = Path("offline-voice")
        provider = SimpleNamespace(members=SimpleNamespace(history_enabled=False),
                                   media_paths={"voice": root}, provide=Mock())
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
            consumer.feature_enabled.return_value = False
            self.assertIsNone(service.send(message, consumer, "未授权", voice="测试音色", guard=nullcontext))
            worker.available_voices.assert_not_called()
            worker.assert_not_called()
            consumer.feature_enabled.return_value = True
            for text in ("一", "二"):
                self.assertTrue(service.send(message, consumer, text, voice="测试音色", guard=nullcontext))
            worker.available_voices.assert_called_once_with(root)
            worker.assert_called_once_with("测试音色", directory=root)
            self.assertEqual([c.kwargs["transcript"] for c in consumer.reply_voice.call_args_list], ["一", "二"])

            plugin.on_unload(provider)
            worker.return_value.close.assert_called_once()
            self.assertIsNone(service.send(message, consumer, "三", voice="测试音色", guard=nullcontext))
            self.assertEqual(consumer.reply_voice.call_count, 2)
            self.assertEqual(worker.call_count, 1)
