"""按群冷处理，状态保留在群数据中。"""
from plugins._shared.features import WithHistory

from .policy import ColdReply


class Plugin(WithHistory):
    def on_load(self, ctx):
        super().on_load(ctx)
        ctx.provide("chat.cold", ColdReply(ctx.members, ctx.room_state))
