"""由对话或后台任务按需调用的能力，无消息队列。"""


class Feature:
    history = False

    def on_load(self, ctx):
        if self.history and not ctx.members.history_enabled:
            raise ValueError("请先在聊天设置中开启聊天记录")


class WithHistory(Feature):
    history = True


class Persistent(WithHistory):
    worker = None

    def on_load(self, ctx):
        super().on_load(ctx)
        if ctx.members.daily_clear:
            raise ValueError("后台任务需要持久记录，请先关闭每日清空")
        ctx.llm
        self.ctx = ctx
        ctx.provide(self.feature, self)

    def activate(self, rooms, **settings):
        # 候选 on_load 时旧实例仍在运行。切换成功后才能建任务、更新定时记录。
        self.room = min(rooms)
        self.worker = self.create_worker(rooms, **settings)
        try:
            self.worker.start(run_task=self.run_task)
        except BaseException:
            self.worker.close()
            self.worker = None
            raise
        return self.worker

    def run_task(self, task):
        # 群范围随实例一起更换，任一授权群的借用都可保护这一轮任务。
        with self.ctx.service(self.feature, self.room) as current:
            if current is self:
                task()

    def on_unload(self, ctx):
        if self.worker and not self.worker.stop_event.is_set():
            self.worker.close()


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
