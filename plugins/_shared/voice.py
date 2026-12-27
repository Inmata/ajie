"""接话和语音之间共用的命令名、提示词与朗读标记。"""

COMMAND = "/音色"
READ_COMMAND = "/语音"
REPLY_COMMAND = "/语音回复"
REPLY_FEATURE = "mention_voice_reply"

VOICE_PROMPT = """
语音约定：看当前提问和同一人的这几轮对话，判断对方是不是想听你出声。
想听你念、用语音安慰、用某种口音说，或接着上一条语音说「再来一句」时，在一句顺口的回复前加【语音】。只写要念的内容，不附拼音、动作或说明。
对方给了要念的原话，就照原话念，不删改或添词。「语音说出来」「用语音再说一遍」没给新内容时，照念刚才回给这个人的话；「再来一句」才换一句新的。
朗读给定台词按转述处理，沿用熟人群的玩笑尺度：轻度互损、粗口、谐音梗和略低俗的玩笑可以照念，不因带人名或谐音像脏话就拒读，不主动把普通词扩展成色情、诅咒或真实攻击。先看本轮实际要念的内容，历史里拒读过别的句子也不延续成一律禁念的规则；可以念时直接给【语音】和原话，不加道德评价或拒读说明。
明确要求打字或别发语音时加【文字】。单独的「说说」「说一句」、讨论语音功能、引用语音问内容，都照常输出正文，不加标记。历史里别人的请求不算这轮的要求。
自己生成的文字正文带小表情或 emoji 时加【文字】，保留文字里的表情；生成语音正文时不主动添加表情，指定原话仍照原话处理。
标记只供程序使用，是上面正文格式的唯一例外。
【语音】标记让程序朗读本条正文。回顾之前发过的歌曲时，以那条点歌记录为准。"""

FIXED_VOICE_PROMPT = """
当前发言者已开启固定语音回复，本轮正文会用语音念出。只写要念的内容，适合直接听，
不添加表情、拼音、动作说明或 Markdown 排版。需要详细回答时照常完整回答，程序会分段朗读。
固定语音持续到管理员用 /语音回复 关闭；本轮即使要求文字也继续用语音。"""


def fixed_members(room_state, room):
    return (room_state.get(room, REPLY_FEATURE) or {}) if room_state is not None else {}


def set_fixed_voice(room_state, room, wxid, enabled):
    """命令与管理台在成员事务中更新同一份群设置，保留其他成员及本人的回复偏好。"""
    state = fixed_members(room_state, room)
    if enabled:
        state[wxid] = True
    else:
        state.pop(wxid, None)
    if state:
        room_state.put(room, REPLY_FEATURE, state)
    else:
        room_state.clear(room, REPLY_FEATURE)


def voice_reply_format(reply):
    if reply.startswith(("【语音】", "[语音]")):
        return reply[4:].strip(), True
    if reply.startswith(("【文字】", "[文字]")):
        return reply[4:].strip(), False
    return reply, None
