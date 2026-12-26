"""和已发送的生图追问绑定的选择，不是群聊动作或机器人台词。"""
from dataclasses import dataclass

from wxbot_framework import diagnostics as diag
from wxbot_framework.conversation.utterance import split_sentences


@dataclass(frozen=True)
class ImageChoice:
    person: str
    accepts_picture: bool

    @property
    def offered(self):
        options = {"invent_appearance": f"由机器人构思{self.person}的长相，按原任务继续；其他人物、图片和要求不变"}
        if self.accepts_picture:
            options["await_photo"] = f"发来一张{self.person}的照片，画图时参照这个人的长相"
        return options

    def facts(self):
        return {"确认类型": "画图选择", "待确认": f"没有找到{self.person}可用的档案照片",
                "人物": self.person, "可接收群图片": self.accepts_picture, "可选操作": self.offered}


ANSWER_OPTIONS = {
    "other": "与这张图无关，也没有明确委托机器人现在另画；如对其他群友说、转述、闲聊、求教程或提到改天再画。",
    "unclear": "明确是在答这道生图问题，但给的选择互相矛盾、指向另一人或无法确定；不要因没引用就选本项。",
    "revise": "只补充或修改这张待画的图，还没决定人物长相。保留原话，继续等。",
    "cancel": "明确叫停当前这一单，但没有要求现在另做一张；不是暂时等照片，不是别人的任务或转述。",
    "replace": "明确叫停当前这一单，同时要求机器人现在另画一张不同的图，两件事必须都肯定。",
    "new_only": "明确委托机器人现在做一张不同的新图，不是在答当前选项，也未授权取消当前任务；改天、建议、假设不算。",
    "status": "只问这张图的进展或为什么缺素材，没作选择。",
}
ANSWER_INSTRUCTION = (
    "根据机器人刚才实际问的话和提供的选项，判断同一发起人这句话是否在回答这一项。自然短答不必重复问题，"
    "也不必引用；若回答是在给别的群友说、只在讨论或只把文本当例子，就是 other。"
    "选择让机器人决定要约束在问题所问的人物长相；只放开背景、还要求长得像、等资料、条件未成真，均不是同意现在用虚构长相。"
    "若答复还夹带别的话，选择只适用于其中答这道题的明确意思；不要拿别的话改变对象、素材、其他要求。"
    "普通不相关消息选 other，不要给无关聊天追问。"
)


def completion_questions(pending):
    """Two independent votes in the existing batch, not another all-room action poll."""
    options = {
        "other": "不是在提供可直接沿用的答案；仍有歧义、举例、状态、取消、换单或独立的新请求。",
        "provide": "本人具体回答了追问。如用量词、属性或再次描述来区分同名主体，不必重复整个委托。",
    }
    if pending["约束"] == "等创作要求":
        options["delegate"] = "本人把正在问的创意留给机器人决定，并同意继续原图；不替代必需素材。"
    if "本人上条待确认的补充" in pending:
        options["confirm"] = ("本人明确确认采用该条补充。只在那条补充本身是完整相关的画面要求且本句确认它时选择；"
                              "不能猜测歧义、借用其他人的话或沿用无关内容。")
    return {
        "image_resume": (
            "只看当前等待的生图任务和本人这句的用途。结合实际追问和收件对象，判断本人是否授权按原任务继续。"
            "无需原生引用，也无需重说题目；选择主体或允许自由发挥也可以是授权。",
            {"no": "答别人、仅举例、否定、问进度、另开新图、讨论、对象不清或仍不确定。",
             "yes": "本人确实在回答机器人这次追问，并要求按该回答继续原任务。"}),
        "image_detail": ("本人这次具体给出了什么？只对这道生图问题归类，不在所有群聊行动里选。", options),
    }


def questions_for(offered):
    return {
        "image_answer": (ANSWER_INSTRUCTION, {**ANSWER_OPTIONS, **offered}),
        "image_answer_relation": (
            "只判断这句是否在接着说眼下这张待画的图，不判断选哪个。",
            {"answering": "在回答这道选择、补充或修改同一张图，或决定是否继续。拿不定主意也可以是在答本题。",
             "other": "没有足够证据表明针对这道题；发给别人、独立新图、别人的旧图、另起话题或只是闲聊。"}),
    }


def outcome(scores, offered, *, directed, competing=False):
    answer, probability = max(scores["image_answer"].items(), key=lambda item: item[1])
    gap = probability - max(value for key, value in scores["image_answer"].items() if key != answer)
    attached = scores["image_answer_relation"]["answering"]
    audit = (answer, round(probability, 3), round(gap, 3))
    threshold, margin = (.65, .15) if directed else (.80, .22) if competing else (.72, .20)
    if answer == "new_only" and directed and not competing and attached <= .28 and probability >= .80 and gap >= .25:
        result = "new"
    elif attached <= .28 or (answer == "other" and probability >= .72):
        result = "other"
    elif attached >= threshold and probability >= threshold and gap >= margin and answer in offered:
        result = "portrait_fiction" if answer == "invent_appearance" else answer
    elif (attached >= threshold and probability >= threshold and gap >= margin
          and answer in ("status", "cancel", "replace", "revise", "unclear")):
        result = "clarify_choice" if answer == "unclear" else answer
    elif attached >= (.90 if competing else .80) or (directed and attached >= .60):
        result = "clarify_choice"
    else:
        result = "uncertain"
    if diag.active() and diag.current_scope():
        decision = diag.new_ref()
        for role, options in (("answer", scores["image_answer"]), ("relation", scores["image_answer_relation"])):
            for index, (choice, value) in enumerate(options.items()):
                if index == 16:  # Contract has at most 9 answer options; preserve actual counts if malformed.
                    break
                safe = choice in ANSWER_OPTIONS or choice in ("invent_appearance", "await_photo", "answering")
                diag.emit("image.option", subject=decision, role=role, ordinal=index, count=len(options),
                          choice=choice if safe else "unknown", probability=value, available=choice in offered)
        # The low-attachment special cases run before the general vote thresholds.
        if result == "new":
            threshold, margin = .80, .25
        elif result == "other":
            threshold, margin = (.72 if answer == "other" and attached > .28 else None), None
        diag.emit("image.vote", subject=decision, directed=directed, competing=competing, attached=attached,
                  probability=probability, gap=gap, threshold=threshold, margin=margin,
                  limit=.28 if result in ("new", "other") else None,
                  fallback=result == "clarify_choice" and answer != "unclear",
                  choice=answer if answer in ANSWER_OPTIONS or answer in ("invent_appearance", "await_photo") else "unknown",
                  action=result if result in ("new", "other", "status", "cancel", "replace", "revise",
                                               "clarify_choice", "uncertain", "portrait_fiction", "await_photo") else "unknown")
    return result, audit


def drawing_lines(text, questions):
    lines = split_sentences(text)
    if len(lines) <= 1:
        return {}
    parts = {f"image_line{i}": line for i, line in enumerate(lines)}
    for key, line in parts.items():
        questions[key] = (
            f"只判断本轮这句原话属于哪个话题，不判断要求是否还有效：「{line}」",
            {"same": "本次绘图对话，包括取消、改口、否定、恢复前一版和补充要求，全部按原顺序保留。",
             "other": "与这次绘图无关的旁话、私事或另一件任务。"})
    return parts


def drawing_text(text, lines, scores):
    kept = [line for key, line in lines.items() if scores[key]["other"] < .8]
    return text if len(kept) == len(lines) else "\n".join(kept)
