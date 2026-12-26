"""按群读取当前可用的能力。"""


def room_enabled(ctx, room, name):
    check = getattr(ctx, "feature_enabled", None)
    return check(name, room=room) if check else True


def enabled(ctx, message, name):
    return room_enabled(ctx, message.chat_id, name)


def cold_active(ctx, message):
    with ctx.service("chat.cold", message.chat_id) as cold:
        return cold is not None and cold.active(message)
