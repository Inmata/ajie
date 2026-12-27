"""设置只在这里定义一次，界面、校验和默认值共用这份清单。"""
from __future__ import annotations

from math import isfinite

from wxbot_framework.feature_config import FEATURE_RANGES, feature_options

FIELDS = {}
PATHS = {}
EFFORTS = ["默认", "none", "minimal", "low", "medium", "high", "xhigh", "max"]


def field(group, key, label, default, *, kind=None, apply="restart", path=None, help="", options=None,
          low=None, high=None, decimal=False):
    kind = kind or {str: "text", bool: "bool", int: "number", float: "number", list: "list", dict: "json"}[type(default)]
    info = dict(group=group, key=key, label=label, default=default, type=kind, apply=apply)
    if kind == "number" and not decimal:
        info["step"] = 1
    for k, v in (("help", help or None), ("options", options), ("min", low), ("max", high)):
        if v is not None:
            info[k] = v
    FIELDS[key] = info
    PATHS[key] = (path or key).split(".")


field("微信", "wechat.account", "机器人微信 ID", "", path="wechat_account", apply="stop",
      help="使用本号的原始 ID。已有账号数据时，更换账号请使用新的数据目录。")
field("微信", "wechat.owner", "维护者微信 ID", "", path="owner_wxid", apply="stop",
      help="留空关闭私聊管理。维护者与机器人使用不同账号。")
field("微信", "wechat.pid", "微信进程号", 0, path="wechat_pid", low=0, help="通常留 0，由程序按账号选择。")
field("微信", "wechat.reconnect_seconds", "重连间隔（秒）", 5, low=0.1, decimal=True, path="reconnect_seconds")
field("微信", "maintenance.default_room", "管理命令的默认群", "")
field("微信", "maintenance.startup_greeting", "启动问候", {}, help="留空保持安静。需要时填写 room 和 text。")
field("微信", "maintenance.announcements", "待发送公告", [], kind="json", help="每条需有唯一 id、目标群 room 和正文 text，启动后依次发送。")
field("模型", "llm.base_url", "模型接口地址", "", apply="reload", help="兼容 OpenAI 的接口根地址。切换地址时请同步更新密钥。")
field("模型", "llm.api_key", "接口密钥", "", kind="secret", apply="reload")
field("模型", "llm.model", "主模型", "agy-tui/gemini-helium", apply="reload")
field("模型", "llm.timeout_seconds", "请求超时（秒）", 20, apply="reload", low=1, high=60, decimal=True)
field("模型", "llm.chat_timeout_seconds", "对话超时（秒）", 75, apply="reload", low=1, high=180, decimal=True,
      help="每次等模型的上限。普通艾特从接收起共 100 秒，最后 10 秒留给核对和发送。首次等待越长，留给重试的时间越少。")
for key, label, default, low, high in (
        ("max_tokens", "基础回复上限（令牌）", 512, 128, 4096),
        ("chat_max_tokens", "聊天回复上限（令牌）", 1024, 128, 4096),
        ("detail_max_tokens", "详细回复上限（令牌）", 3072, 128, 4096)):
    field("模型", "llm." + key, label, default, apply="reload", low=low, high=high)
for name, label, default in (("reasoning_effort", "推理档位", "low"),
                             ("chat_reasoning_effort", "对话推理档位", "默认"),
                             ("learning.reasoning_effort", "学习推理档位", "默认")):
    field("模型", "llm." + name, label, default, kind="select", options=EFFORTS, apply="reload")
field("模型", "llm.learning.model", "后台学习模型", "", apply="reload", help="留空沿用主模型。另选模型时也请指定学习推理档位。")
field("模型", "llm.jev.model", "判断模型", "typesafe/jev-latest", apply="reload")
field("模型", "llm.jev.base_url", "判断接口地址", "", apply="reload", help="留空沿用主接口。如另配地址，请使用单独的密钥。")
field("模型", "llm.jev.api_key", "判断接口密钥", "", kind="secret", apply="reload")
field("模型", "llm.jev.timeout_seconds", "判断超时（秒）", 30, low=1, high=120, decimal=True, apply="reload")
field("模型", "llm.magpie_tools.base_url", "工具服务地址", "http://127.0.0.1:3425", apply="reload")
field("模型", "llm.magpie_tools.timeout_seconds", "工具超时（秒）", 45, low=1, high=120, decimal=True, apply="reload")
field("模型", "llm.magpie_tools.max_result_chars", "工具结果保留字符", 4000, low=200, high=20000, apply="reload")
field("人格", "persona.name", "名字", "A 姐", apply="live")
field("人格", "persona.voice", "默认音色", "星瞳", apply="live", help="群内单独设置的音色优先。")
field("人格", "persona.prompt", "人格设定", "", kind="textarea", apply="live",
      help="留空使用内置人格。填写后用这份设定替换默认口吻，仍保留真实身份、关系和功能边界。")
field("聊天", "members.history_enabled", "保存聊天记录", False, path="history_enabled", apply="stop",
      help="关闭时停用依赖记录的插件，保留人物目录和本机原记录。只根据本轮艾特和明确引用回复。")
field("聊天", "members.daily_clear", "每天清空聊天记录", False, path="daily_clear", apply="stop",
      help="启用前请关闭后台学习和定时聊天。")
field("聊天", "text_send_delay.enabled", "模拟打字间隔", True, apply="live",
      help="首条文字答复把撰写时间计入打字间隔。中间发过其他消息时，从上次发送后开始计算。后续气泡各自等待。")
field("聊天", "text_send_delay.characters_per_group", "每组字数", 10, low=1, high=10000, apply="live")
field("聊天", "text_send_delay.min_seconds", "每组最少秒数", 0.1, low=0, high=60, decimal=True, apply="live")
field("聊天", "text_send_delay.max_seconds", "每组最多秒数", 0.3, low=0, high=60, decimal=True, apply="live")
for section, group, settings, names in (
        ("memory", "记忆", feature_options({})[0], {
            "enabled": "后台学习", "batch_size": "每批消息数", "flush_seconds": "最长等待（秒）",
            "persona_refresh_hours": "人格补充间隔（小时，0 关闭）", "persona_days": "人格观察天数",
        }),
        ("hourly_chat", "定时", feature_options({})[1], {
            "enabled": "定时聊天", "start_hour": "开始时刻（小时）", "end_hour": "结束时刻（小时）",
            "evening_start_hour": "晚间开始（小时）", "active_min_minutes": "白天最小间隔（分钟）",
            "active_max_minutes": "白天最大间隔（分钟）", "evening_min_minutes": "晚间最小间隔（分钟）",
            "evening_max_minutes": "晚间最大间隔（分钟）", "activity_window_minutes": "活跃度窗口（分钟）",
            "daily_limit": "每日上限", "cooldown_minutes": "冷却时间（分钟）",
            "stale_candidate_minutes": "候选过期（分钟）", "min_messages": "最少消息数",
            "min_speakers": "最少发言人数", "context_limit": "上下文消息数", "quiet_minutes": "安静间隔（分钟）",
        })):
    for key, label in names.items():
        low, high = FEATURE_RANGES[section].get(key, (None, None))
        field(group, section + "." + key, label, settings[key], low=low, high=high,
              decimal=key == "flush_seconds", apply="reload")
for key, label in (("songs", "曲库目录"), ("voice", "声音模型目录"), ("images", "图片资料目录"),
                   ("asr", "语音识别资源目录")):
    field("媒体", "media." + key, label, "", kind="path", apply="reload", help="本机已有资源的绝对路径，留空使用数据目录。")
field("系统", "system.display_timezone", "显示时区", "Asia/Shanghai", path="display_timezone")
field("系统", "system.plugin_queue_size", "插件队列上限", 128, path="plugin_queue_size", low=1, high=10000)
field("日志", "logs.level", "记录级别", "INFO", path="log_level", kind="select",
      options=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"], apply="live")
field("日志", "logs.trace", "记录脱敏任务详情", True, apply="stop",
      help="需保存聊天记录且关闭每日清空。记录耗时、阶段和结果。关闭将清除本机保存的现场、标注、待办和收件时间。")
field("日志", "logs.trace_budget_mib", "任务详情空间预算（MiB）", 192, low=32, high=768, apply="stop",
      help="含数据库、回滚及写入余量，按需占用。空间接近上限会提前轮换旧记录。原文与收藏另用最多 32 MiB 的数据库。")
field("日志", "logs.capture_scene", "保存对话现场", False, apply="stop",
      help="仅对启用持久记录和任务详情的群生效。原文、提示词与答复由当前 Windows 账号加密，随日志过期。关闭会清除原文和提示词，保留标注、待办和微信收件时间。关闭历史或任务详情会一并清除这些记录。")
field("日志", "logs.retention_days", "本机日志保留天数", 14, low=1, high=180,
      help="保存时立即清理过期管理台日志。任务详情的保留期在服务重启后更新。")


def checked(key, value):
    if key not in FIELDS:
        raise ValueError(f"未知设置项 {key}")
    info = FIELDS[key]
    kind = info["type"]
    if kind == "number":
        if type(value) in (float, int) and isfinite(value):
            if info.get("step") == 1 and type(value) is not int:
                raise ValueError(info["label"] + "需要整数")
            if info.get("min", -float("inf")) <= value <= info.get("max", float("inf")):
                return value
    elif kind == "bool":
        if type(value) is bool:
            return value
    elif kind == "json":
        if isinstance(value, type(info["default"])):
            return value
    elif kind == "secret" and value is None:
        return None
    elif isinstance(value, str) and "\0" not in value:
        if kind != "select" or value in info["options"]:
            return value.strip()
    raise ValueError(info["label"] + "的格式或取值不合适")
