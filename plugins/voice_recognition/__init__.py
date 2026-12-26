"""本地语音识别。模型归插件所有，微信连接只负责接收授权群的语音。"""
from plugins._shared.features import WithHistory
from wxbot_framework.integrations.voice_asr import VoiceTranscriber, has_model_files


class Plugin(WithHistory):
    def on_load(self, ctx):
        super().on_load(ctx)
        self.directory = ctx.media_paths["asr"]
        try:
            present = has_model_files(self.directory)
        except OSError:
            raise ValueError("无法读取语音识别模型，请检查媒体资源目录权限") from None
        if not present:
            raise ValueError("未找到语音识别模型，请检查媒体资源目录")
        self.ctx = ctx
        self.recognizer = None
        self.start_failure = ""
        ctx.provide("media.asr", self)

    def connect(self, rooms):
        allowed = frozenset(room for room in rooms if self.ctx.allows_room(room))
        if not allowed:
            return allowed
        if self.recognizer is None:
            try:
                if not has_model_files(self.directory):
                    raise FileNotFoundError
                self.recognizer = VoiceTranscriber(self.directory)
            except (ImportError, OSError, RuntimeError, ValueError) as error:
                self.start_failure = ("resources" if isinstance(error, FileNotFoundError) else
                                      "dependency" if isinstance(error, ImportError) else
                                      "io" if isinstance(error, OSError) else "model")
                self.ctx.logger.warning("本机语音模型未启动：%s", self.start_failure)
                return frozenset()
            self.ctx.on_cleanup(self.recognizer.close)
            self.ctx.logger.info("本机群语音转写已启用")
        self.start_failure = ""
        self.room = min(allowed)
        return allowed

    def transcribe(self, audio, metadata):
        # 桥接已经按本连接的群名单筛选。重连前的旧队列只可使用原插件实例。
        with self.ctx.service("media.asr", self.room) as current:
            if current is self:
                return self.recognizer.transcribe(audio, metadata)
        return ""
