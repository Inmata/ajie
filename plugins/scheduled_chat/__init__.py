"""定时聊天。"""
from plugins._shared.features import Persistent
from wxbot_framework.memory.hourly import HourlyScheduler


class Plugin(Persistent):
    feature = "timers.hourly"

    def create_worker(self, rooms, *, service, ready, stale_minutes, jev, options):
        return HourlyScheduler(self.ctx.knowledge, service, self.ctx.llm, allowlist=rooms,
                               ready=ready, stale_minutes=stale_minutes, jev=jev, **options)
