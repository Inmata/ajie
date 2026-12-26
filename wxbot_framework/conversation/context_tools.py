"""上下文工具：把艾特回复前的预取收成一组带名字、参数和说明的函数。

普通艾特使用 ``prefetch_mention_context``；需要自主选材的入口可把注册表直接交给工具循环。

只读取已授权的档案与知识。
* knowledge：``member_entity(room, wxid)``、``speaker_profile(room, wxid)``、
  ``search(room, query, *, entity_id=None, limit, char_limit)``、``lookup_people(room, query)``、
  ``style(room, wxid)``
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Callable

# 提问很短且含这些说法时，视为“问自己是谁”，不再按提问检索背景资料，只用本人档案和记忆。
SELF_QUERY_HINTS = ("我是谁", "知道我是谁", "认识我吗", "我叫什么", "我的身份", "我是哪位")
SELF_QUERY_MAX_CHARS = 12
OWN_MEMORY_LIMIT, OWN_MEMORY_CHAR_LIMIT = 5, 1800
RELEVANT_LIMIT, RELEVANT_CHAR_LIMIT = 4, 2000


class ContextToolError(LookupError):
    """工具名不存在，或调用参数与声明不符。"""


@dataclass(frozen=True)
class ContextTool:
    """一个上下文工具：名字、说明、参数声明（JSON Schema 风格）和实现。"""

    name: str
    description: str
    parameters: dict
    func: Callable[..., Any]

    def schema(self):
        return {"name": self.name, "description": self.description,
                "parameters": copy.deepcopy(self.parameters)}


class ContextTools:
    """按名字登记和调用上下文工具。"""

    def __init__(self, tools=()):
        self._tools = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool):
        if tool.name in self._tools:
            raise ValueError(f"上下文工具重名：{tool.name}")
        self._tools[tool.name] = tool

    def names(self):
        return tuple(self._tools)

    def get(self, name):
        try:
            return self._tools[name]
        except KeyError:
            raise ContextToolError(f"没有这个上下文工具：{name}") from None

    def schemas(self):
        """可直接转成模型 tools 描述的列表，顺序即登记顺序。"""
        return [tool.schema() for tool in self._tools.values()]

    def call(self, name, /, **arguments):
        tool = self.get(name)
        declared = tool.parameters.get("properties", {})
        unknown = sorted(set(arguments) - set(declared))
        missing = sorted(set(tool.parameters.get("required", ())) - set(arguments))
        if unknown or missing:
            raise ContextToolError(f"工具 {name} 参数不符：多余 {unknown}，缺少 {missing}")
        return tool.func(**arguments)


def _object(properties, required):
    return {"type": "object", "properties": properties, "required": list(required)}


_ROOM = {"type": "string", "description": "群聊 ID（以 @chatroom 结尾），由调用方绑定，不由模型指定"}
_WXID = {"type": "string", "description": "成员的微信 ID"}
_QUERY = {"type": "string", "description": "当前提问的正文（已去掉艾特标签）"}


def build_default_tools(knowledge):
    """登记艾特回复用到的全部上下文工具；limit/char_limit 沿用既有取值。"""
    tools = ContextTools()
    tools.register(ContextTool(
        "member_entity",
        "取得某个群成员在本群知识库里的实体记录（含 id），其他按成员检索的工具以它为入口；"
        "成员从未在本群留过记录时抛出错误。",
        _object({"room": _ROOM, "wxid": _WXID}, ("room", "wxid")),
        lambda room, wxid: knowledge.member_entity(room, wxid)))
    tools.register(ContextTool(
        "speaker_profile",
        "取得发言者的身份档案：是否已绑定真实群内人物、name、aliases、wechat_name；"
        "未绑定时只给安全的微信昵称，不能据此猜身份。",
        _object({"room": _ROOM, "wxid": _WXID}, ("room", "wxid")),
        lambda room, wxid: knowledge.speaker_profile(room, wxid)))
    tools.register(ContextTool(
        "member_memory",
        f"读取某个成员实体名下的长期记忆（最多 {OWN_MEMORY_LIMIT} 条、{OWN_MEMORY_CHAR_LIMIT} 字），"
        "不按提问筛选；entity_id 来自 member_entity。",
        _object({"room": _ROOM, "entity_id": {"type": "integer", "description": "member_entity 返回的实体 id"}},
                ("room", "entity_id")),
        lambda room, entity_id: knowledge.search(room, "", entity_id=entity_id, limit=OWN_MEMORY_LIMIT,
                                                 char_limit=OWN_MEMORY_CHAR_LIMIT)))
    tools.register(ContextTool(
        "search_memory",
        f"按提问内容在本群长期记忆里检索相关背景资料（最多 {RELEVANT_LIMIT} 条、{RELEVANT_CHAR_LIMIT} 字）；"
        "条目是过去的记录，不代表今天发生的事。",
        _object({"room": _ROOM, "query": _QUERY}, ("room", "query")),
        lambda room, query: knowledge.search(room, query, limit=RELEVANT_LIMIT, char_limit=RELEVANT_CHAR_LIMIT)))
    tools.register(ContextTool(
        "lookup_people",
        "按提问里出现的名字检索已确认的人物档案；同名可能对应多人，返回空列表表示没有匹配。",
        _object({"room": _ROOM, "query": _QUERY}, ("room", "query")),
        lambda room, query: knowledge.lookup_people(room, query)))
    tools.register(ContextTool(
        "speaker_style",
        "取得发言者的表达习惯描述，只用于理解他的反话和省略，不用来模仿或冒充他；没有时为空。",
        _object({"room": _ROOM, "wxid": _WXID}, ("room", "wxid")),
        lambda room, wxid: knowledge.style(room, wxid)))
    return tools


@dataclass(frozen=True)
class MentionContext:
    """艾特回复的预取结果，字段与 ``Dialogue.reply`` 的同名参数一一对应。"""

    knowledge: list
    style: Any
    speaker_profile: Any
    people: list
    person_messages: list = field(default_factory=list)

    def search_scope(self, history=()):
        """给联网判断提供群内指代；旧机器人回复仍只经本轮接话语境传入。"""
        recent = [row for row in history if not row.get("bot_generated") and not row.get("is_self")
                  and row.get("context_kind") != "forwarded"][-8:]
        return {
            "提问者档案": self.speaker_profile,
            "本轮名字匹配的群内人物": self.people,
            "近期群友原话": [{"发言者": row.get("speaker_name", "群友"), "内容": row["text"][:200]}
                         for row in recent],
        }


def prefetch_mention_context(tools, room, sender_id, query):
    """按固定顺序预取艾特回复需要的上下文；调用顺序、limit 与去重方式与重构前一致。"""
    entity = tools.call("member_entity", room=room, wxid=sender_id)
    profile = tools.call("speaker_profile", room=room, wxid=sender_id)
    own = tools.call("member_memory", room=room, entity_id=entity["id"])
    if len(query) <= SELF_QUERY_MAX_CHARS and any(hint in query for hint in SELF_QUERY_HINTS):
        relevant = []
    else:
        relevant = tools.call("search_memory", room=room, query=query)
    people = tools.call("lookup_people", room=room, query=query)
    knowledge = list({item["id"]: item for item in own + relevant}.values())
    style = tools.call("speaker_style", room=room, wxid=sender_id)
    return MentionContext(knowledge, style, profile, people)
