"""语音回答。"""
from plugins._shared.features import WithHistory

from .voice import VoiceReply


class Plugin(WithHistory):
    voice = None

    def on_load(self, ctx):
        super().on_load(ctx)
        self.voice = VoiceReply(media_paths=ctx.media_paths, cache_directory=ctx.data_dir / "cache",
                                allows_room=ctx.allows_room)
        ctx.provide("media.voice", self.voice)

    def on_unload(self, ctx):
        if self.voice is not None:
            self.voice.close()
