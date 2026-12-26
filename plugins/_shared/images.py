"""对话和图像服务共用的绘图意图、素材限制与近期命令。"""
from datetime import timedelta
import re

from wxbot_framework.commands import IMAGE_COMMAND, command_text


EDIT_HINT = re.compile(r"这[张幅个].{0,8}(?:图|照)?.{0,8}(?:改|换|调整|重绘|去掉|保留)|"
                       r"(?:改|换|调整|重绘|纠正|修复).{0,12}(?:这[张幅]|原图)|"
                       r"^(?:请|帮我|给我)?(?:把|给|只)?(?:改图|(?:改|换|调整)(?:一下|个)?(?:背景|画风)|"
                       r"(?:背景|画风).{0,4}(?:改|换|调整))")
PROGRESS_WORDS = ("图呢", "图好了吗", "画好了吗", "好了没", "画不出来", "重试", "再试一次")
MAX_REFERENCES = 16
SELF_AVATAR_HINT = re.compile(r"你[^。！？\n]{0,8}头像")
_PHOTO = r"(?:照片|相片|相册|档案照|图库|照片库|照片档案库)"
_WHICH = r"(?:哪[些几位个]|那些|谁|多少|几[位个张])"
_INVENTORY = re.compile(
    rf"(?:你|[照相]片库|档案库|相册|图库).{{0,22}}{_WHICH}.{{0,12}}{_PHOTO}"
    rf"|(?:档案库|照片库|相册|图库).{{0,18}}{_WHICH}"
    rf"|{_WHICH}.{{0,8}}(?:有|存了|收录了).{{0,3}}档案照")


def asks_portrait_list(text):
    return bool(re.search(r"库|相册|你.{0,8}(?:存|收|保存|手里有)", text)
                and _INVENTORY.search(text) and not re.search(r"画|生成|制作|发给|发来|发一|转发", text))


def recent_image_commands(members, message, snapshot):
    rows = members.recent_rows(snapshot.room, sender_id=message.sender_id, before_id=snapshot.anchor_id,
                               since=members.now() - timedelta(minutes=30), context=True, include_commands=True,
                               keywords=(IMAGE_COMMAND,), limit=3)
    return [row for row in rows if command_text(row["text"]).split(maxsplit=1)[0] == IMAGE_COMMAND]
