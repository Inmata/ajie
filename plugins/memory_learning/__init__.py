"""后台学习。"""
from plugins._shared.features import Persistent
from wxbot_framework.integrations.llm import LLMClient
from wxbot_framework.memory.worker import MemoryWorker


class Plugin(Persistent):
    feature = "memory.learning"

    def create_worker(self, rooms, *, model_file, jev, options):
        client = self.ctx.track_model(LLMClient.learning_from_file(model_file))
        worker = MemoryWorker(self.ctx.knowledge, client,
                              display_timezone=self.ctx.display_timezone, jev=jev, **options)
        worker.enabled_rooms = rooms
        return worker
