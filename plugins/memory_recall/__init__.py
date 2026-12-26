"""本群临时取材。工具在加载时登记一次，证据只活在各自的请求中。"""
from plugins._shared.features import WithHistory
from wxbot_framework.conversation.context_tools import build_default_tools
from wxbot_framework.conversation.evidence_tools import ConversationEvidence


class Recall:
    def __init__(self, members, knowledge):
        self.members = members
        self.knowledge = knowledge
        self.tools = build_default_tools(knowledge, members)

    def evidence(self, snapshot, message, **options):
        return ConversationEvidence(self.members, self.knowledge, snapshot, message, **options)


class Plugin(WithHistory):
    def on_load(self, ctx):
        super().on_load(ctx)
        ctx.provide("memory.recall", Recall(ctx.members, ctx.knowledge))
