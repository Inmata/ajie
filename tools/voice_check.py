"""用系统中文语音或已安装的本机角色音色检查混读、停顿和微信 SILK 往返。全程离线，不播放声音。

python -m tools.voice_check [--output 新目录] [--asr 本机SenseVoice目录] [--voice-root 本机音色目录 --voice 星瞳]
"""
from __future__ import annotations

import argparse
from array import array
from contextlib import ExitStack, closing
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import wave

from wxbot_framework.integrations.voice_encode import prepare_voice
from wxbot_framework.integrations.voice_local import LocalVoice
from wxbot_framework.integrations.voice_synth import SAMPLE_RATE, synthesize_voice


SENTENCES = {
    "lower-space": "这是 ai",
    "lower-adjacent": "这是ai",
    "upper-end": "这是 AI",
    "alphabet": "ABCDEFG",
    "alternating": "甲 a 乙 b 丙 c",
    "mixed-case": "甲 A 乙 b 丙 C",
    "alternating-adjacent": "甲a乙b丙c",
    "across-clauses": "这里是 a，那里是 b。",
    "sentence": "Alice has a cat.",
    "common": "看看 cpu 和 GPU。",
    "opening": "AI 看第 8 页。",
    "between": "今天 AI 课有 7 人，下午 3 点集合。",
    "closing": "第 12 页写的是 AI。",
    "pause": "一共 6 份，AI 看完了 2 份。",
    "dotted": "麻烦你看一下第 4 页的 A.I. 示例。",
    "mixed": "先请 Alex 看一下 API，然后让 AI 核对第 10 项。",
    "adjacent": "AI今天整理了5份表格。",
    "clock": "周二上午 9 点 40 分，Alice 把 GPU 和 CPU 标在第 7 行。",
}


def decode_silk(data):
    import pysilk

    pcm = BytesIO()
    pysilk.decode(BytesIO(data), pcm, SAMPLE_RATE)
    output = BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(pcm.getvalue())
    return output.getvalue()


def measure(data, recognizers=None):
    """以 10 毫秒帧的均方根超过 -45 dBFS 标记发声，保留句内最长停顿。"""
    with wave.open(BytesIO(data)) as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, SAMPLE_RATE):
            raise ValueError("检查需要 16 kHz 单声道 16 位 PCM")
        pcm = array("h", wav.readframes(wav.getnframes()))
    step = SAMPLE_RATE // 100
    threshold = 32768 ** 2 * 10 ** (-45 / 10)
    active = []
    for start in range(0, len(pcm), step):
        frame = pcm[start:start + step]
        if sum(x * x for x in frame) > threshold * len(frame):
            active.append(start)
    if not active:
        raise ValueError("音频没有可辨识的发声帧")
    longest = max((b - a - step for a, b in zip(active, active[1:])), default=0)
    result = {
        "duration_ms": round(len(pcm) * 1000 / SAMPLE_RATE),
        "leading_ms": round(active[0] * 1000 / SAMPLE_RATE),
        "trailing_ms": round(max(0, len(pcm) - active[-1] - step) * 1000 / SAMPLE_RATE),
        "longest_pause_ms": round(longest * 1000 / SAMPLE_RATE),
    }
    if recognizers:
        samples = [x / 32768.0 for x in pcm]
        for mode, recognizer in recognizers.items():
            stream = recognizer.create_stream()
            stream.accept_waveform(SAMPLE_RATE, samples)
            recognizer.decode_stream(stream)
            result[mode] = stream.result.text.strip()
    return result


def local_recognizers(directory):
    model, tokens = directory / "model.int8.onnx", directory / "tokens.txt"
    if not model.is_file() or not tokens.is_file():
        raise ValueError("离线识别目录需要 model.int8.onnx 和 tokens.txt")
    from sherpa_onnx import OfflineRecognizer

    return {mode: OfflineRecognizer.from_sense_voice(str(model), str(tokens), num_threads=2,
                                                    language="auto", use_itn=enabled)
            for mode, enabled in (("asr_raw", False), ("asr_normalized", True))}


def check(name, sentence, *, output=None, recognizers=None, local=None, voice=None):
    started = monotonic()
    original = local.synthesize(voice, sentence) if local else synthesize_voice(sentence)
    synthesis_ms = round((monotonic() - started) * 1000)
    if not original:
        raise ValueError(f"{name} 未得到完整音频")
    encoded, packet_ms = prepare_voice(original)
    decoded = decode_silk(encoded)
    if output:
        for suffix, audio in ((".wav", original), ("-silk.wav", decoded)):
            with (output / (name + suffix)).open("xb") as file:
                file.write(audio)
    return {"id": name, "text": sentence, "voice": voice or "系统中文",
            "synthesis_ms": synthesis_ms, "packet_ms": packet_ms,
            "wav": measure(original, recognizers), "silk": measure(decoded, recognizers)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="新建目录，保存原始和经过 SILK 编解码的 WAV")
    parser.add_argument("--asr", type=Path, help="已有的本地 SenseVoice 模型目录，可选")
    parser.add_argument("--voice-root", type=Path, help="使用已有的本地角色模型目录")
    parser.add_argument("--voice", help="指定本地角色名称，与 --voice-root 同时使用")
    args = parser.parse_args()
    if bool(args.voice) != bool(args.voice_root):
        parser.error("请同时提供音色目录和音色名称")
    if args.voice and args.voice not in LocalVoice.available_voices(args.voice_root):
        parser.error("在提供的目录中没有找到这套完整音色")
    recognizers = local_recognizers(args.asr) if args.asr else None
    if args.output:
        args.output.mkdir(parents=True)
    with ExitStack() as stack:
        local = None
        if args.voice:
            cache = stack.enter_context(TemporaryDirectory())
            started = monotonic()
            local = stack.enter_context(closing(LocalVoice(args.voice, directory=args.voice_root, cache_directory=cache)))
            local.wait_ready()
            print(json.dumps({"warmup_ms": round((monotonic() - started) * 1000)}), flush=True)
        for name, sentence in SENTENCES.items():
            record = check(name, sentence, output=args.output, recognizers=recognizers, local=local, voice=args.voice)
            print(json.dumps(record, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
