"""用独立合成对话检查提醒、交付、回显与调用次数。运行 python -m tools.notice_eval。"""
from __future__ import annotations

import argparse
import base64
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass, replace
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

from eval.answers import delivery_facts, events
from plugins.mention_chat import Plugin
from plugins.image_generation.image_reply import ImageReply
from plugins.voice_reply.voice import VoiceReply
from wxbot_framework.app.ingress import MessageIngress
from wxbot_framework.conversation.members import MemberStore
from wxbot_framework.conversation.room_state import RoomStateStore
from wxbot_framework.integrations.llm import LLMTimeoutError
from wxbot_framework.integrations.magpie_images import ImageResult
from wxbot_framework.integrations.magpie_tools import MagpieResult
from wxbot_framework.integrations.reply_measure import DELIVERY_PURPOSE
from wxbot_framework.memory.knowledge import KnowledgeStore
from wxbot_framework.messaging.mentions import strip_at_labels
from wxbot_framework.messaging.message import IdentifiedSubmission
from wxbot_framework.messaging.ordering import MessageWatermarks
from wxbot_framework.recent_images import RecentImages
from wxbot_framework.sdk import Message, PluginContext, ServiceFacade

ROOM, BOT, USER = "701@chatroom", "wxid_fixture_bot", "wxid_fixture_speaker"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l9sAAAAASUVORK5CYII=")


@dataclass(frozen=True)
class Turn:
    question: str
    answer: str
    source: str = "chat"
    notice: str = ""
    lookup: str = ""
    fault: str = ""
    echo: bool = True
    first_candidate: str = ""
    status_outage: bool = False


# 每个输入指定替身能返回的材料与候选，不给插件指定应该调用谁或发哪一句。
PUBLIC = Turn("帮忙核实一下星沙馆周五几点开门。", "公告写着周五九点开门。", "web",
              "我翻下星沙馆周五的公告。", "星沙馆 周五 开门 公告")
HISTORY = Turn("翻一下群里上次商量的集合点。", "最后说的是紫藤棚。", "history",
               "集合点我记得改过，我往前找找。", "紫藤棚")
EDIT = Turn("/生图 把花瓶换成墨绿，窗帘别动。", "这次改图没拿到结果。", "edit",
            "窗帘留着，只换花瓶的颜色。")
WORKED = ("把二十四只零件分四次清点。\n"
          + "\n".join(f"第{i}组先辨清左右标记，再从靠窗一端开始逐个核对，这组共六只。" for i in range(1, 5))
          + "\n记录时分两个步骤，先写每一组的件数，再核对分组有没有重叠。"
          + "\n".join(f"第{i}次记录留给下一位检查，按相同方向逐一复核，自己的签名放在最后一栏。" for i in range(1, 6))
          + "\n最后把四个分组的数量相加，得到 6 × 4 = 24 只。")
CASES = {
    "short-chat": (Turn("我用两盏小台灯，怎么把阴影弄淡点？", "拿张白纸放到背光那边试试。"),
                   Turn("原来白纸就行！", "你桌上八成就有。", "chat-only")),
    "given": (Turn("假设甲漏记了一笔，乙照账本复核。漏洞是从哪一步开始的？", "照这个假设，先漏在登记那步。", "given"),),
    "different-tools": (PUBLIC, HISTORY, EDIT),
    "late-notice": (replace(PUBLIC, fault="late"),),
    "fast-tool": (replace(PUBLIC, fault="fast"),),
    "changed-task": (PUBLIC, replace(EDIT, first_candidate=PUBLIC.notice)),
    "writer-timeout": (replace(PUBLIC, answer="查过了，写答复时超时了。", fault="writer"),
                       Turn("你刚才到底查没查？", "查过了，给你写回答时没赶上。", "status")),
    "image-timeout": (replace(EDIT, fault="image"),),
    "image-unconfirmed": (replace(EDIT, fault="image-delivery", status_outage=True),),
    "no-status-model": (replace(PUBLIC, fault="writer", status_outage=True),
                        replace(EDIT, fault="image", status_outage=True)),
    "voice-fallback": (Turn("/语音 今天路上慢点。", "今天路上慢点。", "voice"),),
    "no-echo": (Turn("两摞各七本，一共多少？", "十四本。", echo=False),),
    "confirmed-praise": (Turn("说一下四组各六件怎样核对，详细些。", WORKED),
                         Turn("这回讲得明白！", "你看懂我就开心了。", "chat-only")),
}


class Boundary:
    """只替代外部判断、模型与工具。模型看到的输入可供测试核对，答卷只收实际事件。"""
    max_result_chars = 7000
    max_image_bytes = 1024 * 1024

    def __init__(self, record, root):
        self.record = record
        self.root = root
        self.prompts = []

    def start(self, turn):
        self.turn = turn
        self.notice_started = Event()
        self.notice_sent = Event()
        self.answer_sent = Event()
        self.candidate = turn.first_candidate

    def choices(self, state, questions, **options):
        self.record("judge", stage="choices")
        history = self.turn.source == "history"
        edit = self.turn.source == "edit"
        picks = {
            "scope": "fact" if history else "other", "history": "topic" if history else "none",
            "available_source": {"given": "given", "chat-only": "ambient", "chat": "other"}.get(self.turn.source, "lookup"),
            "next": "edit" if edit else "text", "source": "present", "public": "yes" if self.turn.source == "web" else "no",
            "continue_history": "no", "correction": "no", "quote_audience": "bot" if edit else "ambient",
            "recipient": "open", "ref": "none", "authority": "yes" if edit else "no", "picture_relation": "use",
        }
        result = {}
        for name, (_, choices) in questions.items():
            pick = picks.get(name, "other")
            if pick not in choices:
                pick = "none" if "none" in choices else next(iter(choices))
            result[name] = {value: float(value == pick) for value in choices}
        return result

    def noul(self, state, questions, **options):
        self.record("judge", stage="noul")
        if "拟发送回复" in state:
            return [.99] + [.01] * (len(questions) - 1)
        if self.turn.source == "status" and "机器人刚才的答复" in state:
            return [.99] * len(questions)
        return [.99 if "本轮公开资料" in state else .01] * len(questions)

    def complete_json(self, system, user, **options):
        packet = json.loads(user)
        self.record("model", stage="planning")
        if self.turn.source == "edit":
            return {"绘图指令": self.turn.question, "参考图": "I1", "改图": True, "档案照片": [], "群聊参考图数": 1}
        if "当前日期" in packet:
            return {"需要群内资料": True, "来源": ["原话"], "人物": []}
        batches = packet.get("取材记录", [])
        if not batches:
            if self.turn.source == "history":
                self.record("state", stage="history", status="planning")
                self.wait_for_notice()
                return {"工具调用": [{"名称": "search_messages", "参数": {"keywords": [self.turn.lookup], "speaker": "member"}}]}
            return {"工具调用": [{"名称": "search_public", "参数": {"query": self.turn.lookup}}]}
        ids = []
        for batch in batches:
            for entry in batch:
                result = entry.get("结果", {})
                if isinstance(result, dict):
                    rows = [result.get("资料", {}), *result.get("消息", [])]
                    ids.extend(row["来源编号"] for row in rows if isinstance(row, dict) and "来源编号" in row)
        self.record("tool" if self.turn.source == "history" else "state", stage="sources",
                    status="found" if ids else "missing")
        return {"依据": ids}

    def complete_text(self, system, user, **options):
        packet = json.JSONDecoder().raw_decode(user)[0] if user.startswith("{") else {}
        facts = packet.get("实际状态") or packet.get("程序已确认的事实") or {}
        stage = "writer"
        if facts:
            stage = "progress" if facts.keys() & {"公开查询进度", "本群取材受理", "生图受理"} else "status"
        self.prompts.append((stage, system, user))
        self.record("model", stage=stage)
        if stage == "progress":
            self.notice_started.set()
            if self.turn.fault == "late" and not self.answer_sent.wait(3):
                raise TimeoutError("等待正文提交超时")
            if self.candidate:
                result, self.candidate = self.candidate, ""
                return result
            return self.turn.notice
        if (stage == "writer" and self.turn.fault == "writer") or (stage == "status" and self.turn.status_outage):
            self.record("failure", stage=stage, status="timeout")
            raise LLMTimeoutError("离线写作超时")
        if stage == "writer" and "【相关成员原话】\n" in user:
            rows = json.loads(user.split("【相关成员原话】\n", 1)[1].splitlines()[0])
            return self.turn.answer + "<依据>" + rows[0]["来源编号"] + "</依据>"
        return self.turn.answer

    def wait_for_notice(self):
        if self.turn.fault == "fast":
            return
        gate = self.notice_started if self.turn.fault == "late" or not self.turn.notice else self.notice_sent
        if not gate.wait(3):
            self.record("failure", stage="notice", status="missing")

    def search(self, query, **options):
        self.record("tool", stage="web", status="started")
        self.wait_for_notice()
        self.record("tool", stage="web", status="finished")
        return MagpieResult("星沙馆公告写着周五九点开门。")

    def submit(self, prompt, *, references, **options):
        self.record("tool", stage="image", status="referenced" if references else "new")
        self.wait_for_notice()
        if self.turn.fault == "image":
            self.record("failure", stage="image", status="timeout")
            raise TimeoutError("离线图片服务超时")
        output = self.root / "result.png"
        output.write_bytes(PNG)
        return ImageResult(path=output)


class Measurements(logging.Handler):
    """从程序真实终态记录取原因，不从故障注入或模型台词推测。"""

    def __init__(self, record):
        super().__init__()
        self.record = record

    def emit(self, entry):
        row = json.loads(entry.getMessage().split(" ", 1)[1])
        if row["kind"] == "turn_closed":
            self.record("end", stage=row["stage"], status=row["reason"])
        elif row["kind"] == "turn_notice":
            self.record("trace", stage="final_notice" if row["final"] else "notice",
                        purpose=row["role"], status=row["status"])


class Replay:
    session_id = "offline-notices"

    def __init__(self, resources):
        root = Path(resources.enter_context(TemporaryDirectory()))
        self.model = Boundary(self.record, root)
        self.lock = Lock()
        self.sequence = 0
        self.sent = []
        self.records = []
        self.started = monotonic()
        log = logging.getLogger("wxbot_framework.integrations.reply_measure")
        handler = Measurements(self.record)
        resources.callback(log.setLevel, log.level)
        resources.callback(setattr, log, "propagate", log.propagate)
        log.propagate = False
        log.setLevel(logging.INFO)
        log.addHandler(handler)
        resources.callback(log.removeHandler, handler)
        self.images = RecentImages()
        for name in ("wxbot_framework.recent_images", "plugins.mention_chat", "plugins.image_generation.image_reply",
                     "plugins.image_generation.image_plan", "plugins.mention_chat.reply_writer"):
            resources.enter_context(patch(name + ".RECENT_IMAGES", self.images))
        resources.enter_context(patch("plugins.image_generation.image_reply.MagpieImages", return_value=self.model))
        resources.enter_context(patch("plugins.voice_reply.voice.synthesize_voice", self.voice))
        resources.enter_context(patch("plugins.voice_reply.voice.random", return_value=.999))
        resources.enter_context(patch("plugins.voice_reply.voice.LocalVoice.available_voices", return_value=()))
        config = root / "members.json"
        config.write_text(json.dumps({"database_file": "messages.db", "history_enabled": True,
                                      "daily_clear": False, "groups": {ROOM: []}}), encoding="utf-8")
        self.members = MemberStore(config, BOT)
        self.members.initialize()
        resources.callback(self.members.close)
        knowledge = KnowledgeStore(self.members)
        knowledge.initialize()
        service = ServiceFacade(text_delay={"enabled": False})
        service.bind(self)
        resources.callback(service.close)
        self.plugin = Plugin()
        self.drawing = ImageReply()
        voice = VoiceReply()
        from plugins.vision import Vision
        from plugins.memory_recall import Recall
        providers = {"tools.image": self.drawing, "media.voice": voice,
                     "memory.recall": Recall(self.members, knowledge),
                     "tools.vision": Vision(self.model), "tools.search": self.model}
        ctx = PluginContext("mention_chat", {"contextual_routing": True, "contextual_rooms": [ROOM]}, service,
                            {"group.text.mention", "group.image.send", "group.image.receive", "voice.send"},
                            member_store=self.members, knowledge_store=knowledge, room_state_store=RoomStateStore(self.members),
                            media_paths={name: root / name for name in ("songs", "voice", "images")},
                            borrow_service=lambda feature, room: nullcontext(providers.get(feature)))
        ctx._llm = ctx._jev = ctx._magpie = self.model
        self.plugin.on_load(ctx)
        resources.callback(self.plugin.on_unload, ctx)
        self.drawing.start(ctx, self.plugin._status)
        resources.callback(self.drawing.close)
        resources.callback(voice.close)
        plugins = SimpleNamespace(capture=MessageWatermarks().capture, dispatch=lambda msg: self.plugin.on_message(msg, ctx))
        self.ingress = MessageIngress(SimpleNamespace(config={}, plugins=plugins, members=self.members, room_state=ctx.room_state))
        self.input("集合地点最终定在紫藤棚。", "wxid_fixture_friend", dispatch_to_plugins=False)

    def record(self, kind, **details):
        with self.lock:
            self.records.append(dict(kind=kind, at_ms=round((monotonic() - self.started) * 1000), **details))

    def voice(self, text):
        self.record("tool", stage="voice", status="failed")
        return None

    def stop(self):
        return True

    def send_text(self, room, text):
        purpose = DELIVERY_PURPOSE.get()
        self.record(purpose, text=strip_at_labels(text).strip(), medium="text", status="submitted")
        number = str(7700000000 + self.sequence + len(self.sent))
        self.sent.append((number, text))
        if purpose == "progress":
            self.model.notice_sent.set()
        elif purpose == "answer":
            self.model.answer_sent.set()
        return IdentifiedSubmission("text", number)

    def send_at_text(self, room, text, members):
        return self.send_text(room, text)

    def send_image(self, room, path):
        if self.model.turn.fault == "image-delivery":
            self.record("submission", medium="image", status="unconfirmed")
            return None
        self.record("answer", medium="image", status="submitted")
        self.model.answer_sent.set()
        return IdentifiedSubmission("image", str(8200000000 + self.sequence))

    def input(self, text, sender, *, message_type=1, **data):
        self.sequence += 1
        data.setdefault("native_message_id", str(7100000000 + self.sequence))
        message = Message(text, ROOM, sender_id=sender, session_id=self.session_id, sequence=self.sequence,
                          is_group=True, is_self=sender == BOT, type=message_type, data=data)
        self.ingress.submit(message)

    def run(self, turn):
        self.records, self.sent = [], []
        self.model.start(turn)
        data = {}
        if turn.source == "edit":
            source = self.model.root / "original.png"
            source.write_bytes(PNG)
            number = str(7600000000 + self.sequence)
            info = {"chat_id": ROOM, "sender_id": USER, "native_message_id": number, "image_status": "ready",
                    "image_path": str(source), "image_metadata": {"md5": "a"*32}, "dispatch_to_plugins": False}
            self.images.note(info)
            self.input("", USER, message_type=3, **info)
            data["quote"] = {"ref_type": "3", "svrid": number, "chatusr": USER, "fromusr": ROOM,
                             "image_md5": "a"*32}
        direct = not turn.question.startswith("/")
        if direct:
            data["at_members"] = [BOT]
            data["is_at_self"] = True
        self.started = monotonic()
        self.input(("@A姐\u2005" if direct else "") + turn.question, USER, **data)
        # 每一步都可能在退出前交给下一步。按产生任务的顺序检查，以免漏掉送图后的交代。
        while self.plugin._slow.busy() or self.drawing.busy() or self.plugin._status.busy():
            if monotonic() - self.started > 10:
                raise TimeoutError("离线消息未在时限内收尾")
            sleep(.005)
        if turn.echo:
            for number, text in self.sent:
                self.input(text, BOT, native_message_id=number, dispatch_to_plugins=False)
                self.record("receipt", medium="text", status="echo",
                            verified=self.members.context_text(ROOM, number) == text)
        observed = events({"events": self.records})
        return {"events": observed, "delivery": delivery_facts(observed)}


def replay(name, turns):
    with ExitStack() as resources:
        session = Replay(resources)
        outputs = [session.run(turn) for turn in turns]
    return {"id": name, "recorded": True, "outputs": outputs}


def main():
    logging.basicConfig(level=logging.ERROR)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=CASES)
    args = parser.parse_args()
    for name, turns in CASES.items():
        if args.scenario is None or name == args.scenario:
            print(json.dumps(replay(name, turns), ensure_ascii=False))


if __name__ == "__main__":
    main()
