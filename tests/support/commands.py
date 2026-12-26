"""用真实管理队列同步处理一条测试消息。"""
from wxbot_framework.app.maintenance import MaintenanceRouter, MaintenanceService
from wxbot_framework.conversation.controls import prepare_reset


def command(message, knowledge, service):
    router = MaintenanceRouter(MaintenanceService(knowledge), service)
    router.submit(prepare_reset(message, knowledge.members))
    if not router.queue.empty():
        router.process(router.queue.get_nowait())
