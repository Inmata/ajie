"""查看本群机器人身份。"""
from wxbot_framework import diagnostics as diag
from wxbot_framework.commands import command_text
from wxbot_framework.conversation.personality import SELF_NAME


class Plugin:
    def on_load(self, ctx):
        self.members = ctx.members

    def on_message(self, message, ctx):
        if (message.type != 1 or message.is_self or not message.is_group or message.chat_id not in self.members.groups
                or message.data.get("bot_generated") or not message.data.get("dispatch_to_plugins", True)):
            return
        if command_text(message.text).split(maxsplit=1)[:1] == ["/人格"]:
            if diag.active() and getattr(message, "trace_ref", None):
                diag.emit("feature.identity", root=message.trace_ref, scope=message.trace_scope,
                          stage="identity", status="selected")
            ctx.reply(message, SELF_NAME)
