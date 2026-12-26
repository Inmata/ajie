"""点歌。"""
from plugins._shared.features import Songs

from .songs import Songbook


class Plugin(Songs):
    def on_load(self, ctx):
        super().on_load(ctx)
        self.songs = Songbook(ctx.media_paths["songs"])
        ctx.on_cleanup(self.songs.stopped.set)
        ctx.provide("media.song", self.songs)

__all__ = ["Plugin"]
