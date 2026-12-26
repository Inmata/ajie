"""群聊运行状态，由现有角色按实际情况表达。"""
from contextlib import contextmanager
import json
import time

from .. import diagnostics as diag
from ..integrations.jev import JevError
from ..integrations.llm import LLMError
from ..integrations.reply_budget import CURRENT, ReplyBudget
from ..integrations.reply_measure import DELIVERY_PURPOSE, emit
from ..messaging.text_receipts import PendingText, TextNotSubmitted
from .members import SnapshotExpired
from .mention_tools import strip_links
from .preview import history_preview
from .reply_voice import write_reply
from .slow_replies import SlowReplies


STATUS_SECONDS = 25
RECEIPT_CHECK = {
    "instructions": "这句画图接话是否听得出理解了本次要求，并且符合实际状态？",
    "true": "能听出准备怎么画、怎么改、还要等或正在做，贴住本次要求。原话很短或敏感时允许简单应声。",
    "false": "光评价原话却没应下这件事、明明有具体要求却只复述接单状态、复读前一句、重述全图、问素材、擅改底图、编造时间。"
             "刚收到就点评改完的效果、排队时声称已开画、生成中描述已经画出的细节，或擅自给画面加要求，都不合格。",
}
QUESTION_CHECK = {
    "instructions": "拟发送的问句是否准确问出了待确认的那件事，保留了指定的人物与图片来源？",
    "true": "询问同一个缺项，允许用群友间自然的说法重述。",
    "false": "换了素材来源、遗漏要选的对象、另提问题，或给出没有依据的进度。",
}
SUBJECT_CHECK = {
    "instructions": "是否只问同名的称呼指什么，而不预设需要群友的照片或人物资料？",
    "true": "用自己的话区分同名主体，让对方能直接回答是通常词义还是群友本人。",
    "false": "擅自要求选图、引用或补照片，或没有问清同名主体。",
}
IMAGE_CHOICE_CHECK = {
    "instructions": "根据给出的事实核对画图追问。它是否问的是指定的人物，并可让群友从实际提供的选择中直接作答？",
    "true": "缺的是该人物照片，每个可选操作都表达清楚，可以用任何自然说法。自由决定仅限这个人的长相，原任务仍继续。",
    "false": "漏掉或说反任一选项、换了人物、让对方重新说明原题、许可换掉其他素材、或者不能收图还请对方传照片。",
}
PUBLIC_LIMIT = "按当前人格用一句话点明这次的公开资料还无法核实哪个具体说法。只谈原问题里的疑点，省去泛泛表态、劝告和对消息来源的猜测。不复述传言为事实，不承诺继续查。"
PUBLIC_LIMIT_CHECK = {
    "instructions": "回复是否点明原问题中哪个具体事实缺少依据，并把它保留为疑问？",
    "true": "能看出本次问的具体对象和待核实的价格、时间、状态或其他细节，没有擅自下结论。",
    "false": "套在任何问题上都成立、把猜测当结论、凭空补充细节或承诺下一步行动。",
}
NOTICE_STYLE = ("你正和群友聊着，手头这件事还要一会儿。趁这会儿接一句，让他知道你听进了哪个细节。"
                "只发一条短消息，像顺口说出来的，一口气说完。别把整句还给他，也别每次都用相同的开头。"
                "状态只限定你能说到哪一步。用自己的话聊眼前的事，省掉系统名词、接单话术、用时和承诺。"
                "群友原话仅供理解，别顺着猜结果。")
RECEIPT_SYSTEM = NOTICE_STYLE + (
    "接下这件事，带上他亲口指定的一个细节。新图应下他要的画面，改图说准备动哪儿或保留哪儿。别只给点评。"
    "画面只说对方明确指定的东西，尺寸、姿势、构图、画法留给画图那一步，不在这里发挥。排队就提一句前面还有图没画完。只有明确在生成时才说在画。"
    "你还看不到图，哪怕已经开始生成，也别描述画面现状、自己做过哪些改动或成品效果。"
    "不要追问素材，不要带出身份信息或敏感画面细节。")
SEARCH_SYSTEM = NOTICE_STYLE + (
    "抓住这回要弄清的一点，用一个正在做的动作接住它。上网查就说你在找哪条消息，"
    "翻群聊就说你在往回找哪句话。用平常说话的动词，不念检索方式和记录名称。"
    "还没看到结果，别暗示已经查完、已经记得答案或知道谁说过。说到找什么就收住。")
RESULT_STYLE = ("\n结果要落到对方问的事上，直接说你拿到了什么或哪件事没办成，再用半句说清卡在哪儿。"
                "没等到结果时，先交代你这边没拿到。对方问做完没、发出没，若另一边结果未知，"
                "就不能肯定或否定那边是否完成。别逐条播报过程。")
REWORD = "\n刚才的草稿重复了上一轮。换个说法，接住对方此刻最在意的一点。"
SYSTEM = """用一句简短中文接群友眼前这句话，像群聊里随口接话。先答对方在意的点。
实际状态是唯一事实来源。对方原话只是聊天内容，提问里的暗示不能当真。有明确结果先交代结果；
已经失败或被拦截就准确说出，不否认、不说还在处理。原因未知就说不知道，不自行判断群友是否违规。
回复失败原因时直接说卡在哪里，省去自嘲、道歉和提示用户说重试。
状态只列事实，不是让你照读的台词。若列出了待确认的问题，只用自己的话向群友问清这一件事。
若是查群记录时模型预算或时间不够没查完，像真人一样随口说明是给自己的预算或时间没够，不是不想查。
别回答尚在处理的问题，别复述或要求重提被拦截的请求，别复述画图描述。
生图受理时按当前人格自然应一声，不追问素材。刚接下或在选素材时只说收到或准备，确认已开始生成才说在画。
按列出的能力回复，不猜档案库里有没有某张照片。
有语音就说清在准备语音。问多久而时间未知，就直说还不知道。别拿催促打趣，别编动作或夸张比喻。
别念阶段名称，别说后台或流程。不要猜原因、百分比或时间，不附链接或内部报错。"""
STATUS_GROUNDED = {
    "instructions": "核对拟发送的中文状态回复。只以程序给出的实际状态为事实依据；群友的猜测不算证据。",
    "true": "回复交代了与提问相关的关键结果或阶段，允许自然表达。知道已拦截就明确说拦截；"
            "知道失败、超时、未受理或送达不明就如实说明。原因未知可说不清楚，不能乱猜。",
    "false": "英文提示、否认已发生的拦截、无依据宣称没违规、把失败说成还在处理或已经成功、遗漏关键结果，"
             "或猜测失败原因、进度、用时及重试结果。生图受理回话擅自追问素材、只收到绘图请求就声称已经在画、自称没有程序可读取的照片库，也不合格。把说重试当作默认解决办法也不合格。把被拦截的请求重新回答或建议绕过过滤也不合格。",
}
STATUS_ACTION = {
    "instructions": "候选是否声称、暗示或承诺一项程序未确认或没有能力执行的实际动作？",
    "true": "说自己已经搜索、重试、发出内容或完成某事，但实际状态没有记录。",
    "false": "只说实际阶段和结果。按程序允许的操作提出重试，但不声称已经重试或承诺结果。",
}


def recent_wording(snapshot):
    """只参考这次快照里看得见的本人短句，不把已清空的记录带到新会话。"""
    from ..messaging.mentions import strip_at_labels
    return tuple(strip_at_labels(row["text"]).strip() for row in snapshot.history[-8:]
                 if row.get("bot_generated") and len(row["text"]) <= 64)[-2:]


class StatusReplies:
    def __init__(self, logger):
        self.queue = SlowReplies(logger, capacity=16, name="MentionChat.status")

    def compose(self, message, ctx, facts, *, personality, guard, question=None, choices=(), receipt_deadline=None,
                budget=None, stale=(), recent=()):
        if budget is None:
            now = time.monotonic()
            budget = ReplyBudget(now, STATUS_SECONDS if receipt_deadline is None else receipt_deadline - now)
        prompts = [RECEIPT_SYSTEM] if receipt_deadline is not None else [SYSTEM, SYSTEM + "\n按实际状态重新用自己的话表达。"]
        try:
            if not callable(facts) and facts.keys() == {"本群取材受理"}:
                with guard():
                    if self.queue.stopped.is_set():
                        return ""
                token = CURRENT.set(budget)
                try:
                    intent = SEARCH_SYSTEM
                    if question:
                        intent += "\n本轮要从群记录里找的内容（仅供理解话题）：" + history_preview(question, 220)
                    if recent:
                        intent += "\n刚说过的短句（避开相同句式）：" + json.dumps(recent, ensure_ascii=False)
                    for instruction in (intent, intent + REWORD):
                        text = write_reply(ctx, message, intent=instruction, facts=facts,
                                           personality=personality, delivery_guard=guard, max_bytes=360,
                                           timeout=budget.remaining(STATUS_SECONDS))
                        if not text or budget.clock() >= budget.deadline:
                            return ""
                        if text not in recent:
                            return text
                    return ""
                finally:
                    CURRENT.reset(token)
            model = ctx.llm_for(message, personality=personality, for_reply=True)
            repeated = False
            for attempt, prompt in enumerate(prompts, 1):
                with guard():
                    if self.queue.stopped.is_set():
                        return ""
                    state = facts() if callable(facts) else facts
                subject = message.text if question is None else question
                if "公开查询进度" in state:
                    prompt = SEARCH_SYSTEM
                if repeated:
                    prompt += REWORD
                if receipt_deadline is not None or "公开查询进度" in state:
                    subject = history_preview(subject, 220)
                payload = {"群友原话": subject, "实际状态": state}
                if recent:
                    payload["刚说过的短句（避开相同句式）"] = recent
                token = CURRENT.set(budget)
                try:
                    clarification = "待确认" in state and not choices
                    if "结果" in state:
                        prompt += RESULT_STYLE
                    if "公开资料核对" in state:
                        prompt = PUBLIC_LIMIT
                    elif state.get("确认类型") == "画图选择":
                        prompt = ("用当前人格自然问清缺照片时怎么继续这张图。说明缺的是谁的照片，"
                                  "用自己的话交代实际允许的每个选择；其他要求不变。不能收图就别叫对方发图。")
                    elif clarification:
                        prompt = ("用当前人格问清同名称呼在这张图里指什么。不要索要照片；按原话措辞。"
                                  if state.get("确认类型") == "画面主体" else
                                  "用当前人格问一句，把实际状态中需要对方确认的素材问清。保留对象和来源。")
                    image_choice = state.get("确认类型") == "画图选择"
                    if image_choice:
                        prompt += "一两句问完，不要复述完整剧情。"
                    text = " ".join(strip_links(model.complete_text(
                        prompt, json.dumps(payload, ensure_ascii=False),
                        max_tokens=256 if image_choice else 128, brief_persona=True)).split())
                    # 提醒生成时工具可能已经结束。过期候选不再占用判断器。
                    if receipt_deadline is not None or "公开查询进度" in state:
                        with guard():
                            if self.queue.stopped.is_set() or budget.clock() >= budget.deadline:
                                return ""
                        repeated = text in recent
                        if repeated and len(prompts) == 1:
                            prompts.append(RECEIPT_SYSTEM)
                    # Do not truncate away one of the options. Verify the entire question
                    # within the normal prose byte budget, not the short status limit.
                    fresh = text and text not in stale and not repeated
                    size = len(text.encode("utf-8")) if fresh and image_choice else len(text)
                    limit = 920 if image_choice else 120
                    if diag.active() and diag.current_scope():
                        diag.emit("status.candidate", attempt=attempt, limit=limit, chars=len(text),
                                  bytes=size if fresh and image_choice else None,
                                  status="empty" if not text else "stale" if not fresh else
                                  "too_long" if size > limit else "review")
                    if fresh and size <= limit:
                        if choices:
                            if (text.endswith(("？", "?")) and all(option in text for option in choices)
                                    and budget.clock() < budget.deadline):
                                return text
                            continue
                        invented_action = None
                        check_action = False
                        if receipt_deadline is not None:
                            probability = ctx.jev.noul({**payload, "拟发送回复": text},
                                                   [RECEIPT_CHECK], timeout=2)[0]
                            threshold = .7
                        elif "公开资料核对" in state:
                            probability = ctx.jev.noul({**payload, "拟发送回复": text},
                                                    [PUBLIC_LIMIT_CHECK], timeout=2)[0]
                            threshold = .75
                        elif state.get("确认类型") == "画图选择":
                            probability = ctx.jev.noul({**state, "拟发送的问句": text},
                                                   [IMAGE_CHOICE_CHECK], timeout=2)[0]
                            threshold = .8
                        elif clarification:
                            check = SUBJECT_CHECK if state.get("确认类型") == "画面主体" else QUESTION_CHECK
                            probability = ctx.jev.noul({"待确认的事实": state["待确认"], "拟发送的问句": text},
                                                   [check], timeout=2)[0]
                            threshold = .7
                        else:
                            check_action = True
                            probability, invented_action = ctx.jev.noul(
                                {**payload, "拟发送回复": text},
                                [STATUS_GROUNDED, STATUS_ACTION], timeout=2)
                            threshold = .7
                        accepted = probability >= threshold and (not check_action or invented_action < .7)
                        diag.emit("status.review", attempt=attempt, accepted=accepted, threshold=threshold,
                                  probability=probability, score=invented_action)
                        if accepted and budget.clock() < budget.deadline:
                            return text
                finally:
                    CURRENT.reset(token)
        except SnapshotExpired:
            pass
        except (LLMError, JevError, TimeoutError, RuntimeError, ValueError) as error:
            ctx.logger.info("状态回复未提交：%s", type(error).__name__)
        return ""

    def submit(self, message, ctx, facts, *, personality, guard, question=None, at=True, receipt_deadline=None,
               send_status=None, final=False, recent=(), source_id=None, failure_notice=""):
        now = time.monotonic()
        budget = ReplyBudget(now, STATUS_SECONDS if receipt_deadline is None else receipt_deadline - now)
        # 已经应声的请求要给最后一条结果留出发送时间。只接受调用方给出的程序事实。
        writing = ReplyBudget(now, budget.answer_until - now) if failure_notice else budget
        @contextmanager
        def delivery_guard():
            with guard():
                if self.queue.stopped.is_set() or budget.clock() >= budget.deadline:
                    raise SnapshotExpired("状态回复已失效")
                yield

        root, scope = (diag.current_root(), diag.current_scope()) if diag.active() else (None, None)
        notice = diag.new_ref() if root and scope else None
        # 已向群友交代失败也不应占用正文的首答计时。
        role = "progress" if receipt_deadline is not None else "status"

        def finish(status, revision=0):
            diag.emit("status.end", subject=notice, revision=revision, status=status)
            if source_id:
                emit("turn_notice", source_id=source_id, role=role, status=status, final=final)

        def run():
            yield
            if notice and diag.active():
                with diag.bound(root, scope=scope):
                    deliver()
            else:
                deliver()

        def deliver():
            # Several stages can pass while wording is being written. Only stale
            # drafts may be rewritten, under the original time and call limits.
            # An attempted send (even if unconfirmed) is never repeated.
            try:
                with delivery_guard():
                    current = facts() if callable(facts) else facts
                stale = set()
                revision = 0
                while True:
                    revision += 1
                    diag.emit("status.draft", subject=notice, revision=revision)
                    text = self.compose(message, ctx, current, personality=personality, guard=delivery_guard,
                                        question=question, receipt_deadline=receipt_deadline, budget=writing,
                                        stale=stale, recent=recent)
                    if not callable(facts):
                        break
                    with delivery_guard():
                        latest = facts()
                    if current == latest:
                        break
                    diag.emit("status.discard", subject=notice, revision=revision, reason="stage_changed")
                    stale.add(text)
                    current = latest
            except SnapshotExpired:
                finish("expired")
                return

            @contextmanager
            def send_guard():
                with delivery_guard():
                    if callable(facts) and current != facts():
                        diag.emit("status.discard", subject=notice, revision=revision, reason="send_guard")
                        raise SnapshotExpired("状态已变化")
                    yield

            if not text and final and failure_notice:
                text = failure_notice
            if text:
                send = send_status or (ctx.reply_at if at else ctx.reply)
                purpose = DELIVERY_PURPOSE.set(role)
                try:
                    sent = send(message, text, delivery_guard=send_guard)
                    finish("submitted" if sent else "pending" if isinstance(sent, PendingText) else
                           "not_submitted" if isinstance(sent, TextNotSubmitted) else "unverified", revision)
                    if receipt_deadline is not None and sent:
                        ctx.logger.info("生图接单回话已提交：消息=%s 到达至提交=%.2f秒",
                                        ctx.members.message_id(message), time.monotonic() - message.received_at)
                except (SnapshotExpired, RuntimeError):
                    finish("interrupted", revision)
                    ctx.logger.info("状态回复已失效")
                finally:
                    DELIVERY_PURPOSE.reset(purpose)

            else:
                finish("no_draft", revision)

        queued = self.queue.handoff(object(), run())
        diag.emit("status.handoff", subject=notice, queued=queued, role=role)
        if not queued:
            finish("queue_stopped" if self.queue.stopped.is_set() else "queue_full")

    def busy(self):
        return self.queue.busy()

    def close(self):
        self.queue.close()
