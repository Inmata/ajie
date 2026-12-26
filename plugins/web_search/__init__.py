"""提供公开网页搜索与来源核对。"""
from plugins._shared.features import WithHistory


class Plugin(WithHistory):
    def on_load(self, ctx):
        super().on_load(ctx)
        ctx.provide("tools.search", ctx.magpie)
