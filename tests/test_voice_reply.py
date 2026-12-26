"""语音进程预热、合成超时及后续恢复；用真实子进程验证内存协议。"""
from contextlib import nullcontext
import logging
from pathlib import Path
from queue import Queue
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from wxbot_framework.conversation.slow_replies import SlowReplies
from plugins.voice_reply.voice import VoiceReply, voice_parts
from wxbot_framework.integrations import voice_local
from wxbot_framework.integrations.voice_trace import VoiceTrace
from wxbot_framework.integrations.reply_budget import CURRENT, ReplyBudget
from wxbot_framework.messaging.message import Message, VoiceSubmission


WORKER = """
import json, struct, sys, time
time.sleep(float(sys.argv[1]))
if sys.argv[2] == 'exit':
    sys.exit(1)
wire = sys.stdout.buffer
wire.write(b'READY\\n')
wire.flush()
for line in sys.stdin.buffer:
    if sys.argv[2] == 'exit_on_request':
        sys.exit(2)
    if sys.argv[2] == 'hang':
        time.sleep(10)
    if sys.argv[2] == 'diagnostic_hang':
        request = line.decode().split('\\t', 1)[0].split('|')[1]
        print('VOICE_TRACE\\t' + json.dumps(dict(event='start', stage='decoder', request=request)),
              file=sys.stderr, flush=True)
        time.sleep(10)
    audio = b'' if sys.argv[2] == 'long' else b'audio'
    if sys.argv[2] == 'echo':
        if b'first' in line:
            time.sleep(0.3)
        if b'slow' in line:
            time.sleep(5.5)
        audio = line.rstrip().split(b'\\t', 1)[1]
    wire.write(struct.pack('<I', len(audio)) + audio)
    wire.flush()
"""


class FastQueue(Queue):
    def get(self, block=True, timeout=None):
        return super().get(block, min(timeout, 0.15) if timeout is not None else None)


class VoiceTests(unittest.TestCase):
    def test_automatic_voice_35_percent_thirty_second_cooldown_and_explicit_preference(self):
        reply = VoiceReply()
        message = Message('晚安', '123@chatroom')
        with patch('plugins.voice_reply.voice.monotonic', return_value=1000), \
                patch('plugins.voice_reply.voice.random', return_value=0.35):
            self.assertFalse(reply.reserve(message, '晚安。', None, automatic=True))
        with patch('plugins.voice_reply.voice.monotonic', return_value=1000), \
                patch('plugins.voice_reply.voice.random', return_value=0.34):
            self.assertTrue(reply.reserve(message, '晚安。', None, automatic=True))
        with patch('plugins.voice_reply.voice.monotonic', return_value=1029), \
                patch('plugins.voice_reply.voice.random', return_value=0):
            self.assertFalse(reply.reserve(message, '晚安。', None, automatic=True))
        with patch('plugins.voice_reply.voice.monotonic', return_value=1030), \
                patch('plugins.voice_reply.voice.random', return_value=0):
            self.assertFalse(reply.reserve(message, '晚安。', False, automatic=True))
            self.assertFalse(reply.reserve(message, '晚安。', None, automatic=False))
            self.assertFalse(reply.reserve(message, '字' * 81, None, automatic=True))
            self.assertTrue(reply.reserve(message, '字' * 80, None, automatic=True))
            self.assertFalse(reply.reserve(message, '晚安。', None, automatic=True))
            self.assertTrue(reply.reserve(message, '指定原话。', True, automatic=False))

    def test_voice_parts_preserve_long_unpunctuated_text(self):
        text = '甲' * 79 + '😀' + 'abc' * 30
        parts = voice_parts(text)
        self.assertEqual(''.join(parts), text)
        self.assertTrue(all(len(part) <= 80 for part in parts))

    def test_xingtong_selects_spoken_language_and_keeps_mixed_text_in_order(self):
        for text, expected in [
            ("晚上好。", [("zh", "晚上好。")]),
            ("東京", [("zh", "東京")]),
            ("今天是2026年。", [("zh", "今天是2026年。")]),
            ("3.14", [("zh", "3.14")]),
            ("Good morning! How's it going?", [("en", "Good morning! How's it going?")]),
            ("今日はいい天気ですね。", [("ja", "今日はいい天気ですね。")]),
            ("大家好，Good morning! 今日は晴れ。", [
                ("zh", "大家好，"), ("en", "Good morning!"), ("ja", " 今日は晴れ。")]),
            ("试试Hello World这个词", [("zh", "试试"), ("en", "Hello World"), ("zh", "这个词")]),
        ]:
            with self.subTest(text=text):
                self.assertEqual(voice_local._language_passages(text), expected)

    def test_chinese_with_single_capitals_is_read_as_a_whole_without_spelling_acronyms_twice(self):
        import numpy as np
        model = SimpleNamespace(sampling_rate=1000, predict=Mock(return_value=np.full(300, .2)))
        with patch.dict(sys.modules, {"torch": SimpleNamespace(manual_seed=Mock())}):
            voice_local._voice_samples(model, "我在 A 区，你去 C 门。", VoiceTrace("trial", lambda _: None))
            model.predict.assert_called_once_with("我在 诶 区，你去 C 门。", text_language="auto", top_k=5)
            model.predict.reset_mock()
            voice_local._voice_samples(model, "叫 AI 看接口", VoiceTrace("trial", lambda _: None))
            self.assertEqual([(x.args[0], x.kwargs["text_language"]) for x in model.predict.call_args_list],
                             [("叫", "zh"), ("ay eye", "en"), ("看接口", "zh")])

    def test_roles_keep_both_languages_and_pause_inside_each_passage(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('音频数组检查需要 NumPy')

        body = np.concatenate([np.full(200, .2), np.zeros(240), np.full(100, .1)])
        padded = np.concatenate([np.zeros(200), body, np.zeros(400)])
        model = SimpleNamespace(sampling_rate=1000, predict=Mock(return_value=padded))
        with patch.dict(sys.modules, {'torch': SimpleNamespace(manual_seed=Mock())}):
            samples = voice_local._voice_samples(model, '你好，Hello！', VoiceTrace('run', lambda _: None))
        expected = np.concatenate([np.zeros(80), body, np.zeros(80)])
        np.testing.assert_array_equal(samples, np.concatenate([expected, expected]))
        self.assertEqual([(c.args[0], c.kwargs['text_language']) for c in model.predict.call_args_list],
                         [('你好，', 'zh'), ('Hello!', 'en')])

    def test_breath_only_word_retries_whole_mixed_sentence_or_reverts_to_text(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('音频数组检查需要 NumPy')
        breath = np.tile([0.0, .004, -.002, 0.0], 70)
        first = np.full(400, 0.1)
        whole = np.full(1500, 0.2)
        with patch.dict(sys.modules, {'torch': SimpleNamespace(manual_seed=Mock())}):
            for last in (whole, breath):
                model = SimpleNamespace(sampling_rate=1000, predict=Mock(
                    side_effect=[first, breath, breath, last, last]))
                result = voice_local._voice_samples(model, '请听 AI 课。', VoiceTrace('test', lambda _: None))
                if last is whole:
                    np.testing.assert_array_equal(result, whole)
                else:
                    self.assertIsNone(result)
                call = model.predict.call_args
                self.assertEqual(call.args[0], '请听 诶 艾 课。')
                self.assertEqual(call.kwargs['text_language'], 'auto')

    def worker(self, *, delay=0, mode='audio'):
        launch = subprocess.Popen
        cache = self.enterContext(TemporaryDirectory())

        def spawn(*args, **options):
            options['cwd'] = Path(__file__).resolve().parents[1]
            return launch([sys.executable, '-u', '-c', WORKER, str(delay), mode], **options)

        with patch.object(voice_local.subprocess, 'Popen', side_effect=spawn):
            local = voice_local.LocalVoice('星瞳', cache_directory=cache)
        self.addCleanup(local.close)
        return local

    def test_external_worker_keeps_bound_voice_directory_read_only(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        source = root / "旧音色目录"
        deps = source / "deps-zh"
        deps.mkdir(parents=True)
        (deps / "soundfile.py").write_text(
            "import os\nfrom pathlib import Path\n"
            "cache = Path(os.environ['NUMBA_CACHE_DIR'])\ncache.mkdir()\n"
            "(cache / 'probe').write_text(os.environ['NLTK_DATA'], encoding='utf8')\n"
            "Path('relative-cache').touch()\nraise SystemExit(76)\n", encoding="utf8")
        cache = root / "新版实例" / "cache"
        launch = subprocess.Popen

        def use_test_python(args, **options):
            return launch([sys.executable, *args[1:]], **options)

        with (self.assertLogs(voice_local.__name__, "WARNING"),
              patch.object(voice_local.subprocess, "Popen", side_effect=use_test_python)):
            local = voice_local.LocalVoice("星瞳", directory=source, cache_directory=cache)
            try:
                with self.assertRaises(OSError):
                    local.wait_ready()
                self.assertEqual(local._process.wait(timeout=5), 76)
            finally:
                local.close()
        self.assertEqual((cache / "numba-cache" / "probe").read_text("utf8"), str(source / "nltk-data"))
        self.assertTrue((cache / "relative-cache").is_file())
        self.assertEqual(sorted(p.relative_to(source).as_posix() for p in source.rglob("*")),
                         ["deps-zh", "deps-zh/soundfile.py"])

    def context(self):
        return SimpleNamespace(logger=logging.getLogger('test.voice'),
                               reply_voice=Mock(return_value=VoiceSubmission('test-voice')))

    def test_cold_start_does_not_consume_synthesis_timeout(self):
        with patch.object(voice_local, 'Queue', FastQueue):
            local = self.worker(delay=0.3, mode='echo')
        self.assertEqual(local.synthesize('星瞳', '把纸飞机放回盒子。'), '把纸飞机放回盒子。'.encode())
        self.assertIsNone(local._process.poll())

    def test_warmup_timeout_closes_worker(self):
        local = self.worker(delay=10)
        with patch.object(voice_local, '_WARMUP_TIMEOUT', 0.05, create=True):
            with self.assertRaisesRegex(TimeoutError, '预热'):
                local.synthesize('星瞳', '测试。')
        self.assertIsNotNone(local._process.poll())

    def test_worker_exits_during_warmup(self):
        local = self.worker(mode='exit')
        with self.assertRaises(OSError):
            local.synthesize('星瞳', '测试。')

    def test_synthesis_timeout_closes_worker(self):
        with patch.object(voice_local, 'Queue', FastQueue):
            local = self.worker(mode='hang')
        with self.assertRaisesRegex(TimeoutError, '合成'):
            local.synthesize('星瞳', '测试。')
        self.assertIsNotNone(local._process.poll())

    def test_overlong_audio_keeps_worker_for_next_request(self):
        local = self.worker(mode='long')
        self.assertIsNone(local.synthesize('星瞳', '测试。'))
        self.assertIsNone(local._process.poll())

    def test_long_leading_silence_is_trimmed_before_duration_check(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('音频数组检查需要 NumPy')
        recording = np.concatenate((np.zeros(9700), np.full(2700, 0.2)))
        model = SimpleNamespace(sampling_rate=1000, predict=Mock(return_value=recording))
        with patch.dict(sys.modules, {'torch': SimpleNamespace(manual_seed=Mock())}):
            samples = voice_local._voice_samples(model, '听说今天风很大，我们走路回家。', VoiceTrace('run', lambda _: None))
        self.assertIsNotNone(samples)
        self.assertLess(len(samples), 3000)
        self.assertAlmostEqual(float(samples[-1]), 0.2)
        model.predict.assert_called_once()

    def test_xingtong_retries_only_the_passage_without_end_marker(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('音频数组检查需要 NumPy')
        chinese = np.full(300, 0.1, dtype=np.float32)
        english = np.full(400, 0.2, dtype=np.float32)
        model = SimpleNamespace(sampling_rate=1000, predict=Mock(
            side_effect=[chinese, voice_local._DecodeLimitReached(), english]))
        records = []
        seed = Mock()
        with patch.dict(sys.modules, {'torch': SimpleNamespace(manual_seed=seed)}):
            samples = voice_local._voice_samples(model, '晚上好，Hello world!', VoiceTrace('run', records.append))
        np.testing.assert_array_equal(samples, np.concatenate([chinese, english]))
        self.assertEqual(seed.call_count, 3)
        self.assertNotEqual(seed.call_args_list[1], seed.call_args_list[2])
        self.assertEqual([record['segment'] for record in records if record['event'] == '重试片段'], [2])

    def test_xingtong_recovers_a_long_leading_pause_after_the_normal_limits(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('音频数组检查需要 NumPy')
        recording = np.concatenate((np.zeros(9700), np.full(2700, 0.2)))
        budgets = []
        model = SimpleNamespace(sampling_rate=1000)

        def predict(*args, **kwargs):
            budgets.append(model.t2s_max_sec * 2)
            if len(budgets) < 3:
                raise voice_local._DecodeLimitReached
            return recording

        model.predict = predict
        with patch.dict(sys.modules, {'torch': SimpleNamespace(manual_seed=Mock())}):
            samples = voice_local._voice_samples(model, '这是包含长停顿的句子。', VoiceTrace('run', lambda _: None))
        self.assertEqual(budgets[:2], [budgets[0]] * 2)
        self.assertEqual(budgets[2], budgets[0] + 10)
        self.assertLess(len(samples), 3000)
        self.assertAlmostEqual(float(samples[-1]), 0.2)

    def test_timeout_logs_the_matching_workers_last_phase_without_the_transcript(self):
        with patch.object(voice_local, '_SYNTHESIS_TIMEOUT', 0.4):
            local = self.worker(mode='diagnostic_hang')
            with self.assertLogs(voice_local.__name__, level='INFO') as capture:
                with self.assertRaisesRegex(TimeoutError, '合成'):
                    local.synthesize('星瞳', '用于回放的正文')
        output = '\n'.join(capture.output)
        self.assertIn('合成等待届满', output)
        self.assertIn('"stage":"decoder"', output)
        self.assertIn('"worker_last":{"event":"start"', output)
        self.assertNotIn('用于回放的正文', output)

    def test_next_request_recreates_worker_after_failure(self):
        for error in (TimeoutError('合成超时'), BrokenPipeError('进程退出')):
            with self.subTest(error=type(error).__name__):
                reply = VoiceReply()
                reply._voices = ('星瞳',)
                failed = Mock()
                failed.synthesize.side_effect = error
                reply._local = failed
                ctx = self.context()
                message = Message('用语音念。', '123@chatroom')
                self.assertIsNone(reply.send(message, ctx, '测试。', voice='星瞳', guard=nullcontext))
                recovered = Mock()
                recovered.synthesize.return_value = b'audio'
                with patch('plugins.voice_reply.voice.LocalVoice', return_value=recovered) as create:
                    self.assertEqual(reply.send(message, ctx, '再试。', voice='星瞳', guard=nullcontext),
                                     VoiceSubmission('test-voice'))
                create.assert_called_once_with('星瞳')
                recovered.synthesize.assert_called_once_with('星瞳', '再试。')
                failed.close.assert_called_once()
                reply.close()

    def test_real_worker_recovery_delivers_only_the_next_request(self):
        cases = ((0, 'exit'), (10, 'audio'), (0, 'exit_on_request'), (0, 'hang'))
        launch = subprocess.Popen
        for delay, mode in cases:
            with self.subTest(delay=delay, mode=mode):
                reply = VoiceReply(cache_directory=self.enterContext(TemporaryDirectory()))
                self.addCleanup(reply.close)
                ctx = self.context()
                failed = Message('念这一句', '123@chatroom')
                retry = Message('念另一句', '123@chatroom')
                transcript = f'新请求 {delay} {mode}，你好。'
                children = []
                programs = iter(((delay, mode), (0, 'echo')))

                def spawn(*args, **options):
                    wait, behavior = next(programs)
                    options['cwd'] = Path(__file__).resolve().parents[1]
                    child = launch([sys.executable, '-u', '-c', WORKER, str(wait), behavior], **options)
                    children.append(child)
                    return child

                with (patch.object(voice_local.subprocess, 'Popen', side_effect=spawn),
                      patch.object(voice_local.LocalVoice, 'available_voices', return_value=('星瞳',)),
                      patch.object(voice_local, '_WARMUP_TIMEOUT', 0.5, create=True),
                      patch.object(voice_local, 'Queue', FastQueue)):
                    reply.start(ctx.logger)
                    self.assertIsNone(reply.send(failed, ctx, '失败请求', voice='星瞳', guard=nullcontext))
                    self.assertEqual(len(children), 1)
                    self.assertIsNotNone(children[0].poll())
                    ctx.reply_voice.assert_not_called()
                    self.assertEqual(reply.send(retry, ctx, transcript, voice='星瞳', guard=nullcontext),
                                     VoiceSubmission('test-voice'))
                    ctx.reply_voice.assert_called_once_with(
                        retry, transcript.encode(), transcript=transcript, delivery_guard=nullcontext)
                    self.assertEqual(len(children), 2)
                    self.assertNotEqual(children[1].pid, children[0].pid)
                    self.assertIsNone(children[1].poll())
                reply.close()
                self.assertIsNotNone(children[1].poll())

    def test_automatic_voice_can_finish_after_five_seconds_with_time_left_in_turn(self):
        reply = VoiceReply()
        reply._voices = ('星瞳',)
        local = reply._local = self.worker(mode='echo')
        local.wait_ready()
        ctx = self.context()
        token = CURRENT.set(ReplyBudget(time.monotonic(), seconds=20))
        try:
            sent = reply.send(Message('', '123@chatroom'), ctx, 'slow', voice='星瞳',
                              guard=nullcontext, automatic=True)
        finally:
            CURRENT.reset(token)
        self.assertTrue(sent)
        self.assertEqual(ctx.reply_voice.call_args.args[1], b'slow')

    def test_automatic_timeout_keeps_worker_and_discards_only_the_late_audio(self):
        reply = VoiceReply()
        reply._voices = ('星瞳',)
        local = reply._local = self.worker(mode='echo')
        local.wait_ready()
        ctx = self.context()
        message = Message('', '123@chatroom')
        token = CURRENT.set(ReplyBudget(time.monotonic(), seconds=2.1))
        try:
            self.assertIsNone(reply.send(message, ctx, 'first', voice='星瞳', guard=nullcontext, automatic=True))
        finally:
            CURRENT.reset(token)
        ctx.reply_voice.assert_not_called()
        self.assertIsNone(local._process.poll())
        self.assertTrue(reply.send(message, ctx, 'second', voice='星瞳', guard=nullcontext, automatic=True))
        self.assertEqual(ctx.reply_voice.call_args.args[1], b'second')

    def test_automatic_request_starts_replacement_and_keeps_warming_after_short_turn(self):
        reply = VoiceReply()
        reply._voices = ('星瞳',)
        ctx = self.context()
        message = Message('', '123@chatroom')
        replacement = self.worker(delay=0.5)
        with patch('plugins.voice_reply.voice.LocalVoice', return_value=replacement) as create:
            self.assertIsNone(reply.send(message, ctx, '启动', voice='星瞳', guard=nullcontext, automatic=True))
            create.assert_called_once_with('星瞳')
            token = CURRENT.set(ReplyBudget(time.monotonic(), seconds=0.05))
            try:
                self.assertIsNone(reply.send(message, ctx, '明示语音', voice='星瞳', guard=nullcontext))
            finally:
                CURRENT.reset(token)
            ctx.reply_voice.assert_not_called()
            replacement.wait_ready()
            self.assertTrue(reply.send(message, ctx, '已就绪', voice='星瞳', guard=nullcontext, automatic=True))
            create.assert_called_once()

    def test_shutdown_cancels_warmup_without_restarting_worker(self):
        voice = VoiceReply()
        voice._voices = ('星瞳',)
        local = self.worker(delay=10)
        voice._local = local
        ctx = self.context()
        slow = SlowReplies(ctx.logger)
        self.addCleanup(slow.close)
        entered = threading.Event()

        def turn():
            entered.set()
            voice.send(Message('', '123@chatroom'), ctx, '测试。', voice='星瞳', guard=nullcontext)
            yield

        slow.handoff('test', turn())
        self.assertTrue(entered.wait(1))
        with patch('plugins.voice_reply.voice.LocalVoice') as create:
            started = time.monotonic()
            voice.close()
            self.assertLess(time.monotonic() - started, 1)
            self.assertIsNone(voice.send(Message('', '123@chatroom'), ctx, '再试。', voice='星瞳', guard=nullcontext))
            create.assert_not_called()
        ctx.reply_voice.assert_not_called()
