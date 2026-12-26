"""定时聊天。"""
from contextlib import contextmanager

from plugins._shared.features import Persistent
from wxbot_framework.memory.hourly import HourlyScheduler


class Plugin(Persistent):
    feature = "timers.hourly"

    @contextmanager
    def recall(self, room):
        with self.ctx.service("memory.recall", room) as current:
            yield current.knowledge if current else None

    def create_worker(self, rooms, *, service, ready, stale_minutes, jev, options):
        return HourlyScheduler(self.ctx.knowledge, service, self.ctx.llm, allowlist=rooms, recall=self.recall,
                               ready=ready, stale_minutes=stale_minutes, jev=jev, **options)
