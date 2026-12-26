"""由对话或后台任务按需调用的能力，无消息队列。"""


class Feature:
    history = False

    def on_load(self, ctx):
        if self.history and not ctx.members.history_enabled:
            raise ValueError("请先在聊天设置中开启聊天记录")


class WithHistory(Feature):
    history = True


class Persistent(WithHistory):
    def on_load(self, ctx):
        super().on_load(ctx)
        if ctx.members.daily_clear:
            raise ValueError("后台任务需要持久记录，请先关闭每日清空")
        ctx.llm


class AudioInput(WithHistory):
    def on_load(self, ctx):
        super().on_load(ctx)
        path = ctx.media_paths["asr"]
        if not path or not all((path / name).is_file() for name in ("model.int8.onnx", "tokens.txt")):
            raise ValueError("未找到语音识别模型，请检查媒体资源目录")


class Songs(WithHistory):
    def on_load(self, ctx):
        super().on_load(ctx)
        path = ctx.media_paths["songs"]
        if not path or not (path / "曲库.json").is_file():
            raise ValueError("未找到曲库.json，请检查曲库目录")
