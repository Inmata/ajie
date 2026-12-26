"""按消息所在群读取实时能力。老的独立回放上下文只带原功能配置。"""


def room_enabled(ctx, room, name):
    check = getattr(ctx, "feature_enabled", None)
    return check(name, room=room) if check else True


def enabled(ctx, message, name):
    return room_enabled(ctx, message.chat_id, name)


SONG_ACTIONS = {"song", "song_any", "song_list", "ask_song"}
IMAGE_ACTIONS = {"create", "edit", "image_input", "ask_asset", "ask_region", "ask_spec"}


def allowed_action(mode, *, images, songs):
    if mode in SONG_ACTIONS:
        return songs
    if mode in IMAGE_ACTIONS or mode.startswith("image_"):
        return images
    return True


def feature_note(ctx, message):
    labels = {"tools.search": "联网检索", "tools.vision": "识别图片", "tools.image": "生图和改图",
              "media.voice": "语音朗读", "media.song": "点歌", "memory.recall": "查档和翻历史记录"}
    off = [label for name, label in labels.items() if not enabled(ctx, message, name)]
    return ("本群当前关闭了" + "、".join(off) + "。仅在相关时说明，不能声称做过这些操作或要求对方重试。"
            if off else "")
