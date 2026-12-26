"""把独立媒体服务接到手工构造的插件上下文。"""
from contextlib import nullcontext

from plugins._shared.availability import room_enabled
from plugins.vision import Vision


def bind_media(ctx, *, voice=None, images=None, songs=None, cold=None):
    services = vars(ctx).setdefault("media", {})
    services.update((feature, value) for feature, value in (
        ("media.voice", voice), ("tools.image", images), ("media.song", songs), ("chat.cold", cold),
    ) if value is not None)

    def service(feature, room):
        allowed = getattr(ctx, "allows_room", None)
        if (allowed is None or allowed(room)) and room_enabled(ctx, room, feature):
            if feature == "tools.search":
                return nullcontext(ctx.magpie)
            if feature == "tools.vision" and feature not in services:
                services[feature] = Vision(ctx.magpie)
            return nullcontext(services.get(feature))
        return nullcontext(None)

    ctx.service = service
