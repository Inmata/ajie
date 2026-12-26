"""本地语音识别。模型归插件所有，微信连接只负责接收授权群的语音。"""
from plugins._shared.features import WithHistory
from wxbot_framework.integrations.voice_asr import VoiceTranscriber


class Plugin(WithHistory):
    def on_load(self, ctx):
        super().on_load(ctx)
        self.directory = ctx.media_paths["asr"]
        if not self.directory or not all((self.directory / name).is_file()
                                         for name in ("model.int8.onnx", "tokens.txt")):
            raise ValueError("未找到语音识别模型，请检查媒体资源目录")
        self.ctx = ctx
        self.recognizer = None
        ctx.provide("media.asr", self)

    def connect(self, rooms):
        allowed = frozenset(room for room in rooms if self.ctx.allows_room(room))
        if self.recognizer is None:
            try:
                self.recognizer = VoiceTranscriber(self.directory)
            except (ImportError, OSError, RuntimeError, ValueError) as error:
                self.ctx.logger.warning("本机语音模型未启动：%s", type(error).__name__)
                return frozenset()
            self.ctx.on_cleanup(self.recognizer.close)
            self.ctx.logger.info("本机群语音转写已启用")
        self.room = min(allowed)
        return allowed

    def transcribe(self, audio, metadata):
        # 桥接已经按本连接的群名单筛选。重连前的旧队列只可使用原插件实例。
        with self.ctx.service("media.asr", self.room) as current:
            if current is self:
                return self.recognizer.transcribe(audio, metadata)
        return ""
