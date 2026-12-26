"""指令识别集中在此；显示用艾特不参与指令名判断。"""
import re
from difflib import SequenceMatcher

IMAGE_COMMAND = "/生图"
BUILTIN = {"/人格": "查看本群机器人身份", "/help": "查看当前功能"}
PUBLIC_ROOTS = frozenset(BUILTIN)
ADMIN_ROOTS = frozenset({"/管理", "/绑定", "/解绑", "/别名", "/改名", "/成员", "/人物", "/记住",
                         "/纠正", "/忘记", "/关联人物", "/清空"})
PUBLIC_COMMANDS = PUBLIC_ROOTS | {"/档案", "/记忆", "/总结", "/总结群聊", "/接龙", "/表情",
                                 IMAGE_COMMAND, "/音色", "/语音", "/语音回复", "/点歌"}
COMMANDS = PUBLIC_COMMANDS | ADMIN_ROOTS | {"/冷处理", "/冷处理列表", "/想听清单"}
GAME_COMMANDS = frozenset({"成语接龙", "合并接龙", "退出接龙", "接龙状态", "接龙提示", "接龙换题", "接龙认输"})
PUBLIC_HELP = ("艾特机器人：对话、接梗（微信昵称自动读取）\n"
               "/档案 [昵称或本群]：查看人物或本群公共记忆\n"
               "/记忆 关键词：查长期知识\n"
               "/总结群聊 [条数或今天]\n/总结 昵称 [条数或今天]\n"
               "/表情 [吃瓜|笑死|懂了]：发一张表情包\n"
               "/生图 描述：画一张图，引用图片可改图\n"
               "/点歌 雨爱：默认清唱。想听带伴奏版，发 /点歌 伴奏 雨爱，也可以叫我唱或问歌单\n"
               "/音色：查看本群音色\n"
               "/人格：查看本群机器人身份\n"
               "/语音 原文：直接朗读原文，无需艾特\n"
               "/语音回复：查看本群固定语音成员\n"
               "成语接龙：全群合作闯关，默认接对10次通关\n"
               "/接龙 成语：明确作答（也可直接发送成语）\n"
               "接龙状态 / 接龙提示 / 接龙换题 / 接龙认输 / 退出接龙")
ADMIN_TITLE = "—— 管理员命令 ——"
ADMIN_SHORTCUTS = (
    "/成员 [未绑定|已绑定|同步]：查看群成员M编号与微信名",
    "/绑定 <@群友|M序号|微信名|wxid> <人物名>：确认绑定并建档",
    "/解绑 <@群友|M序号|人物名>：解除绑定",
    "/人物 [人物名]：查看人物列表或详情",
    "/别名 <人物名> <+新别名|-旧别名>：增删人物别名",
    "/改名 <旧人物名> <新人物名>：修改人物主名",
    "/记住 <人物名> <主题> [类别] <内容>：新增人工记忆",
    "/纠正 编号 新内容｜/忘记 编号｜/清空",
)
ADMIN_MORE = "/管理 帮助：完整维护命令（含人物隔离/合并、公共记忆候选）"
ADMIN_HELP = "\n".join((ADMIN_TITLE, "/想听清单：查看待补录的点歌", "/音色 名称：切换本群音色",
                        "/语音回复 <@群友|M序号|昵称|微信ID> [开启|关闭]：固定用语音回复该成员",
                        *ADMIN_SHORTCUTS,
                        "/冷处理 <@群友|M序号|微信ID> <30m|2h|0m>：期间只回反讽短句，工具请求停用，0m 提前解除",
                        "/冷处理列表：查看本群正在冷处理的成员和剩余时间", ADMIN_MORE))
HELP_TEXT = PUBLIC_HELP + "\n" + ADMIN_HELP


def command_catalog(plugins, room):
    """帮助菜单和命令纠错共用本群当前可用的命令。"""
    commands = BUILTIN.copy()
    admin = {}
    capabilities = set()
    enabled = []
    for plugin in plugins:
        options = plugin.get("options", {})
        include, exclude = options.get("include_rooms"), options.get("exclude_rooms", ())
        if plugin["active"] and room not in exclude and (not include or room in include):
            enabled.append(plugin)
            capabilities.update(plugin.get("provides", ()))
    for plugin in enabled:
        features = set(plugin.get("provides", ()))
        if features.intersection({"media.voice", "media.song", "tools.image", "chat.cold"}) and "chat.mention" not in capabilities:
            continue
        commands.update(plugin.get("commands", {}))
        admin.update(plugin.get("admin_commands", {}))
    return commands, admin, "chat.mention" in capabilities


def help_text(is_admin=False, plugins=None, room=None, *, catalog=None):
    """群内帮助只显示本群可用命令，扩展插件通过清单注册说明。"""
    if catalog is None:
        if plugins is None:
            return HELP_TEXT if is_admin else PUBLIC_HELP
        catalog = command_catalog(plugins, room)
    commands, admin, mention = catalog
    lines = ["艾特我，或引用我说过的话继续聊。"] if mention else []
    lines.extend(f"{name}：{detail}" for name, detail in commands.items())
    if is_admin:
        lines.append(ADMIN_TITLE)
        lines.extend(f"{name}：{detail}" for name, detail in admin.items())
        lines.extend((*ADMIN_SHORTCUTS, ADMIN_MORE))
    return "\n".join(lines)


def command_text(text):
    return re.sub(r"^(?:\s*@[^@\r\n\u2005]+\u2005)+", "", text).strip()


def suggest_command(command, *, is_admin=False, active=None, fallback="/help"):
    if command in COMMANDS or not re.fullmatch(r"/[^\W\d_][\w-]*", command):
        return ""
    if active is None:
        candidates = COMMANDS if is_admin else PUBLIC_COMMANDS
    else:
        public, admin = active
        if command in public or command in admin:
            return ""
        candidates = public | admin | ADMIN_ROOTS if is_admin else public
    scores = sorted(((SequenceMatcher(None, command.casefold(), name).ratio(), name) for name in candidates),
                    reverse=True)
    (score, suggestion), (second_score, _) = scores[:2]
    if score >= 2 / 3 and score > second_score:
        return suggestion
    return fallback


def unknown_command_reply(command, *, is_admin=False):
    suggestion = suggest_command(command, is_admin=is_admin, fallback=None)
    if suggestion == "":
        return ""
    if suggestion:
        return f"你是不是想用 {suggestion}？改好命令再发，原来的描述和引用照旧。"
    return "这个命令我没认出来。发 /help 看看我支持哪些命令。"


def is_control(text):
    value = command_text(text)
    return value.startswith("/") or value in GAME_COMMANDS


def effective_text(text):
    return bool(text.strip() and not is_control(text) and "WXBOT_" not in text)
