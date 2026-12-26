"""用本机 SenseVoice 把微信 SILK 语音转成群聊文字。"""
from array import array
from io import BytesIO
import xml.etree.ElementTree as ET

from .. import diagnostics as diag

SILK_HEADERS = (b"\x02#!SILK_V3", b"#!SILK_V3")
SAMPLE_RATE = 16000
SOUND_EVENTS = {
    "<|BGM|>": "音乐声",
    "<|Applause|>": "掌声",
    "<|Laughter|>": "笑声",
    "<|Cry|>": "哭声",
    "<|Sneeze|>": "喷嚏声",
    "<|Breath|>": "呼吸声",
    "<|Cough|>": "咳嗽声",
}


def has_model_files(directory):
    return bool(directory and all((directory / name).is_file() for name in ("model.int8.onnx", "tokens.txt")))


class VoiceTranscriber:
    def __init__(self, directory):
        import pysilk
        import sherpa_onnx

        self._decode = pysilk.decode
        self._recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            str(directory / "model.int8.onnx"), str(directory / "tokens.txt"),
            num_threads=2, language="auto", use_itn=True)

    def close(self):
        self._recognizer = None

    def transcribe(self, audio, metadata):
        recognizer = self._recognizer
        if recognizer is None:
            return ""
        if not audio.startswith(SILK_HEADERS):
            diag.emit("voice.asr", status="unsupported_format")
            return ""
        try:
            root = ET.fromstring(metadata)
        except ET.ParseError:
            diag.emit("voice.asr", status="invalid_metadata")
            raise
        voice = root if root.tag == "voicemsg" else root.find("voicemsg")
        if voice is None or voice.get("endflag", "1") != "1" or voice.get("cancelflag", "0") != "0":
            diag.emit("voice.asr", status="incomplete")
            return ""
        if voice.get("length", str(len(audio))) != str(len(audio)):
            diag.emit("voice.asr", status="length_mismatch", bytes=len(audio))
            return ""
        diag.emit("voice.asr", status="decode", bytes=len(audio), rate=SAMPLE_RATE)
        pcm = BytesIO()
        self._decode(BytesIO(audio), pcm, SAMPLE_RATE)
        samples = array("h", pcm.getvalue())
        if not samples:
            diag.emit("voice.asr", status="empty")
            return ""
        stream = recognizer.create_stream()
        stream.accept_waveform(SAMPLE_RATE, [sample / 32768.0 for sample in samples])
        recognizer.decode_stream(stream)
        result = stream.result
        text = result.text.strip()
        if any(character.isalnum() for character in text):
            diag.emit("voice.asr", status="recognized", mode="sensevoice_int8", chars=len(text), count=len(samples))
            return text
        event = SOUND_EVENTS.get(result.event)
        diag.emit("voice.asr", status="sound" if event else "unknown", count=len(samples))
        return f"（听起来像{event}）" if event else ""
