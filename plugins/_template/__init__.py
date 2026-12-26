"""复制到本机独立目录，改名为 hello 后由管理台安装。"""


class Plugin:
    def on_load(self, ctx):
        self.greeting = ctx.config["greeting"].strip()
        if not self.greeting:
            raise ValueError("请提供问候语")

    def on_message(self, message, ctx):
        if message.text.strip() == "/hello":
            ctx.reply(message, self.greeting)
