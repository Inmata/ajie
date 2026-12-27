"""在独立的 Python 3.12 进程中运行本地 GPT-SoVITS 音色。"""
from io import BytesIO
import json
import logging
from pathlib import Path
from queue import Empty, Queue
import re
import struct
import subprocess
import sys
from threading import Event, Lock, Thread
from time import monotonic, monotonic_ns

_LENGTH = struct.Struct("<I")
_READY = b"READY\n"
_WARMUP_TIMEOUT = 180
_SYNTHESIS_TIMEOUT = 50
_RUNTIME = Path(__file__).resolve().parents[2] / ".runtime/voice-xuanshen"
_SPEAKERS = {"阿梓": "Azusa", "炫神": "XuanShen", "星瞳": "XingTong", "七海": "Nana7mi",
             "东雪莲": "Azuma", "永雏塔菲": "Taffy", "电棍": "otto", "孙笑川": "sun",
             "张顺飞": "ZhangShunFei"}
_PYTHON = _RUNTIME / "venv/Scripts/python.exe"
_log = logging.getLogger(__name__)


def missing_voice_files(root):
    missing = [name for name in ("parrots-src", "deps-zh", "nltk-data", "parrots-chinese-roberta-wwm-ext-large",
                                 "parrots-chinese-hubert-base") if not (root / name).is_dir()]
    if not (root / "venv/Scripts/python.exe").is_file():
        missing.append("venv/Scripts/python.exe")
    return missing


def _has_speaker(root, folder):
    return all((root / "speakers" / folder / file).is_file()
               for file in ("config.json", "ref.wav", "gpt.ckpt", "sovits.pth"))


class LocalVoice:
    def __init__(self, voice, *, directory=None, cache_directory=None):
        self._lock = Lock()
        self._responses = Queue()
        self._ready = Event()
        self._initialized = False
        self._started = monotonic()
        self._response_deadline = None
        self._pending_request = None
        self._worker_event = None
        self._diagnostic_binding = None
        root = Path(directory).resolve() if directory else _RUNTIME
        python = root / "venv/Scripts/python.exe" if directory else _PYTHON
        cache = Path(cache_directory).resolve() if cache_directory else _RUNTIME.parent / "voice-cache"
        cache.mkdir(parents=True, exist_ok=True)
        self._process = subprocess.Popen(
            [str(python), "-B", "-u", "-X", "utf8", __file__, voice, str(root)],
            cwd=cache, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self._reader = Thread(target=self._read_responses, name="LocalVoice", daemon=True)
        self._reader.start()
        self._diagnostics = Thread(target=self._read_diagnostics, name="LocalVoice.log", daemon=True)
        self._diagnostics.start()

    @staticmethod
    def available_voices(directory=None):
        root = Path(directory) if directory else _RUNTIME
        python = root / "venv/Scripts/python.exe" if directory else _PYTHON
        if not python.is_file() or (directory and missing_voice_files(root)):
            return ()
        return tuple(name for name, folder in _SPEAKERS.items() if _has_speaker(root, folder))

    @staticmethod
    def has_voice(voice, directory):
        folder = _SPEAKERS.get(voice)
        root = Path(directory)
        return bool(folder and _has_speaker(root, folder) and not missing_voice_files(root))

    def _read_responses(self):
        try:
            with self._process.stdout as wire:
                ready = wire.read(len(_READY))
                self._initialized = ready == _READY
                self._ready.set()
                if not self._initialized:
                    _log.warning("语音进程握手失败 launcher_pid=%s returncode=%s prefix=%r",
                                 self._process.pid, self._process.poll(), ready)
                    return
                while header := wire.read(_LENGTH.size):
                    size, = _LENGTH.unpack(header)
                    self._responses.put(wire.read(size))
        finally:
            self._ready.set()
            self._responses.put(None)

    def _read_diagnostics(self):
        from .voice_trace import WORKER_LOG, log_voice_record

        with self._process.stderr as pipe:
            for raw in pipe:
                line = raw.decode("utf-8", "replace").rstrip()
                if line.startswith(WORKER_LOG):
                    try:
                        record = json.loads(line[len(WORKER_LOG):])
                    except ValueError:
                        _log.warning("语音进程日志不完整 pid=%s", self._process.pid)
                        continue
                    self._worker_event = record
                    binding = self._diagnostic_binding
                    if binding and type(record) is dict and record.get("request") == binding[0]:
                        self._worker_sample(binding, record)
                    log_voice_record(_log, record)
                elif line:
                    last = self._worker_event or {}
                    _log.info("语音进程 pid=%s 请求=%s 阶段=%s %s",
                              last.get("pid", self._process.pid), last.get("request"), last.get("stage"), line)

    @staticmethod
    def _worker_sample(binding, record):
        # Only project the closed, primitive part of the existing worker protocol.
        # No transcript, paths, stack frames, model error or arbitrary worker labels.
        from .. import diagnostics as diag

        _, scope, root, request, readings = binding
        event = record.get("event")
        if event == "结束" and record.get("stage") == "子进程合成":
            readings.clear()
        if event in ("片段音频", "重试片段", "片段合成失败", "成品超长"):
            ordinal = record.get("segment")
            reading = readings.pop(ordinal, None)
            diag.emit("voice.sample", scope=scope, root=root, subject=request, ordinal=ordinal,
                      mode=record.get("language"), chars=record.get("chars"),
                      start_ns=record.get("start_ns"), duration_ns=record.get("duration_ns"),
                      scene=(("合成读法", reading),) if reading else None,
                      position=record.get("seed"), count=record.get("raw_samples", record.get("samples")),
                      kept=record.get("audible_samples"), limit=record.get("limit_samples"),
                      status="candidate" if event == "片段音频" else "retry" if event == "重试片段" else
                      "too_long" if event == "成品超长" else "failed")

    @property
    def ready(self):
        return self._ready.is_set() and self._initialized

    @property
    def warming_up(self):
        return not self._ready.is_set() and monotonic() - self._started < _WARMUP_TIMEOUT

    def wait_ready(self):
        """等待启动预热完成；这段等待不占单句合成的 50 秒预算。"""
        from .reply_budget import remaining, ReplyExpired
        warmup_left = max(0, self._started + _WARMUP_TIMEOUT - monotonic())
        wait = remaining(warmup_left)
        if not self._ready.wait(timeout=wait):
            if wait < warmup_left:
                raise ReplyExpired("本轮等候预热的时间已用完")
            self.close()
            raise TimeoutError("本地音色预热超时")
        if not self._initialized:
            raise OSError("本地音色在预热完成前退出")

    def synthesize(self, voice, text):
        from .. import diagnostics as diag
        from .voice_trace import ACTIVE_VOICE, parent_trace

        trace = ACTIVE_VOICE.get() or parent_trace(_log)
        request = diag.ref(trace.request_id) if diag.active() and diag.current_scope() else None
        with trace.phase("本地合成", voice=voice, chars=len(text), launcher_pid=self._process.pid):
            with self._lock:
                if request:
                    diag.emit("voice.worker", subject=request, stage="warmup", ready=self.ready,
                              timeout_ms=_WARMUP_TIMEOUT * 1000)
                waiting = monotonic_ns()
                with trace.phase("子进程预热等待"):
                    self.wait_ready()
                warmup_ms = round((monotonic_ns() - waiting) / 1e6)
                if self._response_deadline is not None:
                    # 管道按顺序返回，先取走已回退请求的迟到音频。
                    with trace.phase("回收上次音频", previous_request=self._pending_request):
                        if request:
                            diag.emit("voice.reclaim", subject=request, parent=diag.ref(self._pending_request))
                        self._receive(trace)
                readings = {}
                if request and diag.capturing():
                    # 合成文本只留在本机，并按实际尝试的段号送入受保护的现场，子进程日志不含读法。
                    source, _, passages = _speech_plan(text.strip(), voice)
                    readings = {n: fragment for n, (_, fragment) in enumerate(passages, 1)}
                    readings[0] = _spoken_text(source, joined=True)
                self._diagnostic_binding = ((trace.request_id, diag.current_scope(), diag.current_root(), request, readings)
                                            if request else None)
                self._process.stdin.write(f"{voice}|{trace.request_id}\t{text}\n".encode("utf-8"))
                self._process.stdin.flush()
                self._pending_request = trace.request_id
                self._response_deadline = monotonic() + _SYNTHESIS_TIMEOUT
                if request:
                    diag.emit("voice.worker", subject=request, stage="sent", chars=len(text), delay_ms=warmup_ms,
                              target_ref=diag.ref(voice), timeout_ms=_SYNTHESIS_TIMEOUT * 1000)
                with trace.phase("等待合成进程返回"):
                    audio = self._receive(trace)
                if request:
                    diag.emit("voice.worker", subject=request, stage="returned", ready=audio is not None,
                              bytes=len(audio) if audio else 0)
                return audio

    def _receive(self, trace):
        from .reply_budget import remaining, ReplyExpired
        synthesis_left = max(0, self._response_deadline - monotonic())
        wait = remaining(synthesis_left)
        try:
            audio = self._responses.get(timeout=wait)
        except Empty:
            if self._diagnostic_binding:
                _, scope, root, request, _ = self._diagnostic_binding
                from .. import diagnostics as diag
                diag.emit("voice.worker", subject=request, root=root, scope=scope, stage="timeout",
                          reason="budget" if wait < synthesis_left else "worker", timeout_ms=wait * 1000)
            trace.event("合成等待届满", launcher_pid=self._process.pid, pending_request=self._pending_request,
                        worker_last=self._worker_event, timeout="回复预算" if wait < synthesis_left else "合成")
            if wait < synthesis_left:
                raise ReplyExpired("本轮等候语音的时间已用完") from None
            self.close()
            raise TimeoutError("本地语音合成超时") from None
        self._response_deadline = None
        self._pending_request = None
        if audio is None:
            raise OSError("本地语音合成没有返回音频")
        return audio or None

    def close(self):
        if self._process.poll() is None:
            self._process.terminate()
        self._process.wait()
        self._process.stdin.close()
        self._reader.join(timeout=1)
        self._diagnostics.join(timeout=1)


_KANA = re.compile(r"[ぁ-ゖァ-ヺーｦ-ﾟ]")
_SCRIPT = re.compile(r"(?P<english>[A-Za-z]+)|[㐀-鿿々ぁ-ヺーｦ-ﾟ]+")
_EN_PUNCTUATION = str.maketrans("，。！？；：、’", ",.!?;:,'")
# 点分缩写后紧接中文时，末点属于缩写。单独留下它会让合成器在句中停满一句。
_ABBREVIATION = re.compile(
    r"(?<![A-Za-z])(?:[A-Z](?:\.[A-Z]){1,7}(?:\.(?=[ \t]*[㐀-鿿]))?"
    r"|(?i:a\.i)(?:\.(?=[ \t]*[㐀-鿿]))?|[A-Za-z]{2,26})(?![A-Za-z])")
_COMMON = {"AI", "API", "CPU", "GPU", "UI", "USB", "PC", "IP", "PDF", "SDK", "ID", "URL", "SQL", "GPT", "LLM"}


def abbreviations(text):
    mixed = not _KANA.search(text) and re.search("[㐀-鿿]", text)
    for match in _ABBREVIATION.finditer(text):
        token = match.group()
        letters = token.replace(".", "").upper()
        if (token.isupper() and ("." in token or len(token) <= 3 or re.fullmatch("[BCDFGHJKLMNPQRSTVWXYZ]{4,8}", token))
                or len(letters) >= 4 and letters in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                or letters in _COMMON and (mixed or token == text.strip(" 。.！!？?"))):
            yield match


def speech_units(text):
    """只在合成时拼读独立缩写和连续字母，不改变原文、英文人名和普通单词。"""
    start = 0
    for match in abbreviations(text):
        if start < match.start():
            yield {"text": text[start:match.start()], "spell": False}
        yield {"text": match.group().replace(".", "").upper(), "spell": True}
        start = match.end()
    if start < len(text):
        yield {"text": text[start:], "spell": False}


_CODE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{1,3})(?:-([A-Z])|([0-9]+))(?![A-Za-z0-9]|\.[0-9])")
_SPELLED_CODE = re.compile(r"(?<![A-Za-z0-9])([A-Z])[ 、,，]*([A-Z])[ 、,，]*"
                           r"([0-9零一二三四五六七八九](?:[ 、,，]*[0-9零一二三四五六七八九])+)(?![A-Za-z0-9.])")
_DIGITS = str.maketrans("0123456789", "零一二三四五六七八九")


def _spoken_numbers(text):
    # 单把编号中的数字留给英语片段会读成单词。把完整代号交给同一句，保留编号中的零。
    def code(letters, digits):
        # 中文混读会把 Z 听成 C。用英语字母名合成这一段。
        return " ".join("zee" if letter == "Z" else letter for letter in letters) + " " + digits.translate(_DIGITS)

    if _KANA.search(text) or not re.search("[㐀-鿿]", text):
        return text
    text = _SPELLED_CODE.sub(lambda m: code(m[1] + m[2], re.sub("[ 、,，]", "", m[3])), text)
    text = _CODE.sub(lambda m: " ".join(m[1] + m[2]) if m[2] else code(m[1], m[3]), text)
    return re.sub(r"(?<![A-Za-z0-9.])[-−]([0-9]+)\.([0-9]+)(?![0-9]|\.[0-9])",
                  lambda m: "负" + m[1] + "点" + m[2].translate(_DIGITS), text)


def _spoken_text(text, *, joined=False):
    # 角色模型的英语词典把 A 当作弱读冠词。逗号会让短字母片段重复或长停。
    names = {"A": "诶", "I": "艾"} if joined else {"A": "ay", "I": "eye"}
    return "".join(" ".join(names.get(letter, letter) for letter in unit["text"])
                   if unit["spell"] else unit["text"] for unit in speech_units(text))


def _language_passages(text):
    """按标点判断汉字读音。带假名的短句里，汉字随假名按日语读。"""
    passages = []
    language = None
    offset = start = 0
    for clause in re.split(r"(?<=[，,。.!！?？；;：:、\n「」『』])", text):
        cjk = "ja" if _KANA.search(clause) else "zh"
        for index, match in enumerate(_SCRIPT.finditer(clause)):
            current = "en" if match.lastgroup == "english" else cjk
            if language and current != language:
                boundary = offset + (match.start() if index else 0)
                passages.append((language, text[start:boundary]))
                start = boundary
            language = current
        offset += len(clause)
    if text:
        passages.append((language or "zh", text[start:]))
    return passages


class _DecodeLimitReached(Exception):
    pass


def _speech_plan(text, voice):
    original = _spoken_numbers(text)
    spoken = _spoken_text(original)
    words = re.findall("[A-Za-z]+", original)
    # 中文里的单字母交给整句读，避免孤立字母被当成冠词，或单独合成时重复。
    if (words and all(len(w) == 1 for w in words) and not _KANA.search(original)
            and re.search("[㐀-鿿]", original) and spoken == original):
        joined = re.sub("[A-Za-z]", lambda m: m[0].upper(), original)
        # 连续切换语种时，首个元音字母容易与前面的汉字连成一个音。词内的 A 区等保留原读法。
        if voice == "星瞳" and len(words) > 1:
            joined = re.sub(r"(?<=[㐀-鿿])\s*([AI])(?=\s*(?:[，,、]|[㐀-鿿]\s*[A-Z]))",
                            lambda m: "，ay" if m[1] == "A" else "，eye", joined, count=1)
        joined = joined.translate(str.maketrans({"A": "诶", "I": "艾"}))
        return original, spoken, [("auto", joined)]

    passages = []
    for language, fragment in _language_passages(spoken):
        fragment = fragment.strip()
        if language == "en":
            fragment = fragment.translate(_EN_PUNCTUATION)
            if voice == "星瞳" and fragment.strip(" .!?,;:") == "ay eye":
                fragment = "ay. eye."
        if fragment:
            passages.append((language, fragment))
    return original, spoken, passages


def _voice_samples(model, text, trace, *, voice=None):
    import numpy as np

    original, text, passages = _speech_plan(text, voice)
    max_samples = int((2 + len(text) / 4) * model.sampling_rate)
    chunks = []
    alternatives = []
    for segment, (language, fragment) in enumerate(passages, 1):
        candidates = _passage_candidates(model, fragment, language, segment, trace, voice=voice)
        audio = next(candidates, None)
        if audio is None:
            trace.event("片段合成失败", segment=segment)
            # 有的音色单读英文短词或一个汉字只产生气声，需整句重读，避免发出缺词的拼接音频。
            if {lang for lang, _ in passages} == {"en", "zh"}:
                joined = _spoken_text(original, joined=True)
                trace.event("整句混读", chars=len(joined))
                return next((part for part in _passage_candidates(model, joined, "auto", 0, trace)
                             if len(part) <= max_samples), None)
            return None
        chunks.append(audio)
        alternatives.append(candidates)
    total = sum(map(len, chunks))
    if total > max_samples:
        trace.event("成品超长", samples=total, limit_samples=max_samples)
        for index in sorted(range(len(chunks)), key=lambda i: len(chunks[i]), reverse=True):
            for audio in alternatives[index]:
                saved = len(chunks[index]) - len(audio)
                if saved > 0:
                    chunks[index] = audio
                    total -= saved
                    if total <= max_samples:
                        break
            if total <= max_samples:
                break
    if chunks and total <= max_samples:
        return chunks[0] if len(chunks) == 1 else np.concatenate(chunks)
    return None


def _passage_candidates(model, text, language, segment, trace, *, voice=None):
    seeds = (16, 7) if voice == "星瞳" and language == "zh" and segment == 1 else (7, 11)
    if language == "auto":
        seeds = (11, 7)
        if voice == "星瞳":
            if re.search(r"(?:ay|eye|[A-Z])\s*[㐀-鿿]\s*[A-Z]", text):
                seeds = (14, 25)
            elif re.search(r"，(?:ay|eye)\s*[，,、]", text):
                seeds = (25, 21)
            elif re.search(r"[A-Z诶艾][。？！.!?]?$", text):
                seeds = (21, 11)
    elif language == "en":
        # 单个英文词容易在词首重复。连续字母和英文短句使用另一组已听验的采样。
        seeds = (1, 42) if text.strip(".,?!;:").isalpha() else (11, 42)
        if voice == "星瞳":
            if text == "ay. eye.":
                seeds = (64, 11)
            elif re.fullmatch(r"(?:ay|eye|[A-Z])(?: (?:ay|eye|[A-Z])){3,}[.,?!;:]*", text):
                seeds = (7, 11)
    seconds = 2 + len(text) / 4
    longer = []
    for seed in seeds:
        audio, hit_limit = _synthesize_passage(model, text, language, segment, seed, seconds, trace)
        if hit_limit:
            longer.append(seed)
        elif len(audio):
            yield audio
    # 只延长触及令牌上限的采样。星瞳确有接近十秒的有效前导静音。
    for seed in longer:
        audio, hit_limit = _synthesize_passage(model, text, language, segment, seed, seconds + 10, trace)
        if not hit_limit and len(audio):
            yield audio


def _synthesize_passage(model, text, language, segment, seed, seconds, trace):
    import torch

    started = monotonic_ns()
    details = dict(segment=segment, language=language, chars=len(text), seed=seed, token_limit=int(seconds * 25),
                   start_ns=started)
    try:
        with trace.phase("语音片段尝试", **details):
            torch.manual_seed(seed)
            model.t2s_max_sec = seconds / 2
            audio = model.predict(text, text_language=language, top_k=5)
            trimmed = _trim_silence(audio, model.sampling_rate)
            trace.event("片段音频", raw_samples=len(audio), audible_samples=len(trimmed),
                        duration_ns=monotonic_ns() - started, **details)
            return trimmed, False
    except _DecodeLimitReached:
        trace.event("重试片段", reason="没有自然结束", duration_ns=monotonic_ns() - started, **details)
        return None, True


def _instrument_model(model, *, phase, event):
    _measure_call(model, "get_cleaned_text_final", "文本转音素", phase)
    _measure_call(model, "get_bert_final", "文本特征", phase)
    _measure_call(model.ssl_model.model, "forward", "参考语音特征", phase)
    _measure_call(model.vq_model, "extract_latent", "参考音色编码", phase)
    _measure_call(model.vq_model, "decode", "生成波形", phase)
    decoder = model.t2s_model
    original = decoder.infer_panel

    def decode(*args, **options):
        from time import process_time, thread_time

        limit = options["early_stop_num"]
        last_log = monotonic()
        last_cpu = process_time()
        last_thread_cpu = thread_time()
        step_start = last_log
        slowest = 0.0
        iterations = 0

        def progress(_, __):
            nonlocal iterations, last_log, last_cpu, last_thread_cpu, step_start, slowest
            now = monotonic()
            slowest = max(slowest, now - step_start)
            step_start = now
            iterations += 1
            if now - last_log >= 2:
                cpu = process_time()
                thread_cpu = thread_time()
                event("令牌进度", stage="生成语音令牌", step=iterations, longest_step_ms=int(slowest * 1000),
                      window_ms=int((now - last_log) * 1000), cpu_ms=int((cpu - last_cpu) * 1000),
                      thread_cpu_ms=int((thread_cpu - last_thread_cpu) * 1000))
                last_log, last_cpu, last_thread_cpu, slowest = now, cpu, thread_cpu, 0.0

        with phase("生成语音令牌", token_limit=int(limit)):
            hook = decoder.h.register_forward_pre_hook(progress)
            try:
                tokens, steps = original(*args, **options)
            finally:
                hook.remove()
            hit_limit = steps > limit >= 0 or steps >= 1499
            event("令牌结束", stage="生成语音令牌", steps=steps, token_limit=int(limit),
                  stop="上限" if hit_limit else "自然结束")
            if hit_limit:
                # 被硬截断的令牌序列可能漏读。让采样控制重试，别花时间把它合成为波形。
                raise _DecodeLimitReached
            return tokens, steps

    decoder.infer_panel = decode


def _measure_call(owner, name, stage, phase):
    original = getattr(owner, name)

    def measured(*args, **options):
        with phase(stage):
            return original(*args, **options)

    setattr(owner, name, measured)


def _trim_silence(samples, rate):
    import numpy as np

    frame = rate // 50
    blocks = samples[:len(samples) // frame * frame].reshape(-1, frame)
    rms = np.sqrt(np.square(blocks).mean(axis=1))
    peak = rms.max(initial=0)
    # 本地角色空读时仍有底噪，20 毫秒帧的均方根可达 0.003，正常读音在 0.03 以上。
    if peak < 0.005:
        return samples[:0]
    onset = np.flatnonzero(rms >= max(0.001, peak * 0.02))
    # 前后各留 80 毫秒，保护弱起音和尾音。句内的自然停顿原样保留。
    return samples[max(0, int(onset[0]) - 4) * frame:(int(onset[-1]) + 5) * frame] if len(onset) else samples[:0]


def _worker():
    import os
    from voice_trace import voice_event, voice_phase, worker_trace

    root = Path(sys.argv[2])
    sys.path[:0] = [str(root / "deps-zh"), str(root / "parrots-src")]
    os.environ["NLTK_DATA"] = str(root / "nltk-data")
    os.environ["NUMBA_CACHE_DIR"] = str(Path.cwd() / "numba-cache")
    wire = sys.stdout.buffer
    sys.stdout = sys.stderr
    started = monotonic()
    with worker_trace(f"warmup-{os.getpid()}") as trace, trace.phase("子进程启动", voice=sys.argv[1]):
        with trace.phase("导入音频库"):
            import soundfile
            from scipy.signal import resample_poly
        with trace.phase("导入 PyTorch"):
            import torch
        with trace.phase("导入合成库"):
            from parrots import TextToSpeech, set_log_level, tts as library
        set_log_level("WARNING")
        _measure_call(library.librosa, "load", "读取参考音频", voice_phase)
        _measure_call(library, "get_spepc", "参考频谱", voice_phase)

        def load_voice(voice):
            with voice_phase("加载模型", voice=voice):
                loaded = TextToSpeech(
                    bert_model_path=str(root / "parrots-chinese-roberta-wwm-ext-large"),
                    hubert_model_path=str(root / "parrots-chinese-hubert-base"),
                    speaker_model_path=str(root / "speakers"), speaker_name=_SPEAKERS[voice],
                    device="cuda", half=True, ensure_nltk=False,
                )
                _instrument_model(loaded, phase=voice_phase, event=voice_event)
                return loaded

        def render(model, text, trace):
            with torch.inference_mode():
                return _voice_samples(model, text, trace, voice=current)

        current = sys.argv[1]
        model = load_voice(current)
        with trace.phase("运行预热句"):
            render(model, "大家好。", trace)
        trace.event("本地音色已就绪", voice=current)
        print(f"本地音色已预热：{current}，{monotonic() - started:.2f} 秒", file=sys.stderr, flush=True)
        wire.write(_READY)
        wire.flush()
    for line in sys.stdin.buffer:
        header, text = line.decode("utf-8").split("\t", 1)
        voice, _, request = header.partition("|")
        text = text.strip()
        with worker_trace(request or f"worker-{os.getpid()}") as trace, trace.phase(
            "子进程合成", voice=voice, chars=len(text),
        ):
            if voice != current:
                model = None
                model = load_voice(voice)
                current = voice
            samples = render(model, text, trace)
            if samples is None:
                trace.event("合成结果", outcome="没有完整音频", wav_bytes=0)
                wire.write(_LENGTH.pack(0))
                wire.flush()
                continue
            with trace.phase("写入 WAV"):
                wav = BytesIO()
                samples = resample_poly(samples, 16000, model.sampling_rate)
                soundfile.write(wav, samples, 16000, format="WAV", subtype="PCM_16")
                data = wav.getbuffer()
            with trace.phase("返回 WAV", wav_bytes=len(data), audio_ms=len(samples) * 1000 // 16000):
                wire.write(_LENGTH.pack(len(data)))
                wire.write(data)
                wire.flush()


if __name__ == "__main__":
    _worker()
