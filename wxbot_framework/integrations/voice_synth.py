"""用 Windows 已安装的中文音色生成内存 WAV，不播放、不联网。"""
from io import BytesIO
import json
import subprocess
import wave

from .reply_budget import remaining
from .voice_local import speech_units

SAMPLE_RATE = 16000
SILENT_TAIL_MS = 140

_SYNTHESIZE = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$reader = [IO.StreamReader]::new([Console]::OpenStandardInput(), [Text.Encoding]::UTF8)
$units = $reader.ReadToEnd() | ConvertFrom-Json
$speech = [System.Speech.Synthesis.SpeechSynthesizer]::new()
$pcm = [IO.MemoryStream]::new()
try {
    $voice = $speech.GetInstalledVoices() | Where-Object {
        $_.Enabled -and $_.VoiceInfo.Culture.TwoLetterISOLanguageName -eq 'zh'
    } | Select-Object -First 1
    if (!$voice) { throw 'No installed Chinese voice' }
    $speech.SelectVoice($voice.VoiceInfo.Name)
    $format = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(16000, 'Sixteen', 'Mono')
    $speech.SetOutputToAudioStream($pcm, $format)
    $prompt = [System.Speech.Synthesis.PromptBuilder]::new($voice.VoiceInfo.Culture)
    $previous = ''
    $opening = $false
    foreach ($unit in $units) {
        if ($unit.spell) {
            $opening = !$previous
            if (!$opening -and $previous -notmatch '\p{P}\s*$') {
                $prompt.AppendBreak([TimeSpan]::FromMilliseconds(100))
            }
            for ($i = 0; $i -lt $unit.text.Length; $i++) {
                if ($i -gt 0) { $prompt.AppendBreak([TimeSpan]::FromMilliseconds(120)) }
                $prompt.AppendTextWithHint($unit.text.Substring($i, 1), [System.Speech.Synthesis.SayAs]::SpellOut)
            }
        } else {
            if ($opening -and $unit.text -match '^\s*[\u3400-\u9fff]') { $prompt.AppendText(',') }
            $opening = $false
            $prompt.AppendText($unit.text)
            $previous = $unit.text
        }
    }
    $speech.Speak($prompt)
    $speech.SetOutputToNull()
    $bytes = $pcm.ToArray()
    [Console]::OpenStandardOutput().Write($bytes, 0, $bytes.Length)
} finally {
    $speech.Dispose()
    $pcm.Dispose()
}
"""


def synthesize_voice(text):
    result = subprocess.run(
        ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _SYNTHESIZE],
        input=json.dumps(list(speech_units(text)), ensure_ascii=False).encode("utf-8"),
        capture_output=True, timeout=remaining(8),
        creationflags=subprocess.CREATE_NO_WINDOW, check=True)
    # 系统音色在句末追加约 0.7 秒全零采样。保留尾音的整个 16 位采样和一点停顿。
    end = len(result.stdout.rstrip(b"\0"))
    if not end:
        raise ValueError("本机语音合成没有音频")
    end += end % 2 + SAMPLE_RATE * 2 * SILENT_TAIL_MS // 1000
    output = BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(SAMPLE_RATE)
        audio.writeframes(result.stdout[:end])
    return output.getvalue()
