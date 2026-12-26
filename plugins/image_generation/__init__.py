"""生图与改图。"""
from plugins._shared.features import WithHistory
from wxbot_framework.conversation.status_replies import StatusReplies

from .image_reply import ImageReply


class Plugin(WithHistory):
    def __init__(self):
        self.images = ImageReply()

    def on_load(self, ctx):
        super().on_load(ctx)
        self.status = StatusReplies(ctx.logger)
        ctx.on_cleanup(self.status.close)
        self.images.start(ctx, self.status)
        ctx.provide("tools.image", self.images)

    def has_pending_callbacks(self):
        return self.images.busy() or self.status.busy()

    def on_unload(self, ctx):
        self.images.close()


__all__ = ["Plugin"]
