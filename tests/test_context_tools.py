import unittest
from contextlib import nullcontext
import json
import logging

from wxbot_framework.conversation.context_tools import (
    ContextTool, ContextToolError, ContextTools, MentionContext, build_default_tools, prefetch_mention_context)
from wxbot_framework.conversation.tool_loop import run_tools


class FakeKnowledge:
    """记录每次调用的参数，按旧 mention_chat 的取值核对；数据全部虚构。"""

    def __init__(self):
        self.calls = []

    def member_entity(self, room, wxid):
        self.calls.append(("member_entity", room, wxid))
        return {"id": 7}

    def speaker_profile(self, room, wxid):
        self.calls.append(("speaker_profile", room, wxid))
        return {"bound": True, "name": "甲"}

    def search(self, room, query, *, entity_id=None, limit, char_limit):
        self.calls.append(("search", room, query, entity_id, limit, char_limit))
        if entity_id is not None:
            return [{"id": 1, "name": "own"}, {"id": 2, "name": "shared-own"}]
        return [{"id": 2, "name": "shared-rel"}, {"id": 3, "name": "rel"}]

    def lookup_people(self, room, query):
        self.calls.append(("lookup_people", room, query))
        return [{"name": "乙"}]

    def style(self, room, wxid):
        self.calls.append(("style", room, wxid))
        return "爱用省略号"


ROOM = "1@chatroom"


class RegistryTests(unittest.TestCase):
    def test_every_tool_has_name_description_and_parameters(self):
        tools = build_default_tools(FakeKnowledge())
        self.assertEqual(tools.names(), ("member_entity", "speaker_profile", "member_memory", "search_memory",
                                         "lookup_people", "speaker_style"))
        for schema in tools.schemas():
            with self.subTest(tool=schema["name"]):
                self.assertTrue(schema["description"].strip())
                self.assertEqual(schema["parameters"]["type"], "object")
                self.assertEqual(set(schema["parameters"]["required"]), set(schema["parameters"]["properties"]))

    def test_unknown_tool_and_bad_arguments_are_rejected(self):
        tools = build_default_tools(FakeKnowledge())
        with self.assertRaises(ContextToolError):
            tools.call("no_such_tool")
        with self.assertRaises(ContextToolError):
            tools.call("lookup_people", room=ROOM)
        with self.assertRaises(ContextToolError):
            tools.call("lookup_people", room=ROOM, query="x", extra=1)

    def test_schema_copy_cannot_mutate_registry(self):
        tools = build_default_tools(FakeKnowledge())
        tools.schemas()[0]["parameters"]["required"].append("x")
        self.assertNotIn("x", tools.schemas()[0]["parameters"]["required"])

    def test_generic_loop_discovers_and_reuses_an_additional_tool(self):
        calls = []
        tools = ContextTools([ContextTool("lookup_lantern_palette", "读取手工灯笼配色",
            {"type": "object", "properties": {"kind": {"type": "string"}}, "required": ["kind"]},
            lambda kind: calls.append(kind) or {"配色": "杏红和米白"})])

        class Model:
            def complete_json(self, system, user, **options):
                payload = json.loads(user)
                trace = payload["取材记录"]
                if len(trace) < 2:
                    name = payload["可用工具"][0]["name"]
                    return {"工具调用": [{"名称": name, "参数": {"kind": "纸灯笼"}}]}
                return {"绘图指令": trace[-1][0]["结果"]["配色"]}

        result = run_tools(Model(), "制作颜色卡", {"需求": "纸灯笼配色"}, tools,
                           guard=nullcontext, logger=logging.getLogger(__name__))
        self.assertEqual(calls, ["纸灯笼"])
        self.assertEqual(result, {"绘图指令": "杏红和米白"})


class PrefetchEqualsOldBehaviorTests(unittest.TestCase):
    def test_search_scope_uses_people_and_recent_human_context(self):
        profile = {"bound": False, "wechat_name": "小明"}
        people = [{"name": "小红", "aliases": ["红老板"], "bound": True}]
        context = MentionContext([], None, profile, people)
        history = [{"speaker_name": "小明", "text": str(i) + "字" * 250} for i in range(10)]
        history += [{"text": "旧档案" * 100, "bot_generated": 1}, {"text": "回显", "is_self": 1},
                    {"text": "转发内容", "context_kind": "forwarded"}]
        scope = context.search_scope(history)
        self.assertEqual(scope["提问者档案"], profile)
        self.assertEqual(scope["本轮名字匹配的群内人物"], people)
        self.assertEqual(len(scope["近期群友原话"]), 8)
        self.assertTrue(scope["近期群友原话"][0]["内容"].startswith("2"))
        self.assertTrue(all(len(row["内容"]) == 200 for row in scope["近期群友原话"]))

    def test_call_order_limits_and_dedupe_match_previous_inline_code(self):
        knowledge = FakeKnowledge()
        context = prefetch_mention_context(build_default_tools(knowledge), ROOM, "wxid_a", "今天吃什么")
        self.assertEqual(knowledge.calls, [
            ("member_entity", ROOM, "wxid_a"), ("speaker_profile", ROOM, "wxid_a"),
            ("search", ROOM, "", 7, 5, 1800), ("search", ROOM, "今天吃什么", None, 4, 2000),
            ("lookup_people", ROOM, "今天吃什么"), ("style", ROOM, "wxid_a")])
        # 与旧实现 list({id: item}.values()) 相同：后写入的同 id 条目覆盖前者，位置保持首次出现的位置。
        self.assertEqual([(item["id"], item["name"]) for item in context.knowledge],
                         [(1, "own"), (2, "shared-rel"), (3, "rel")])
        self.assertEqual(context.style, "爱用省略号")
        self.assertEqual(context.speaker_profile, {"bound": True, "name": "甲"})
        self.assertEqual(context.people, [{"name": "乙"}])

    def test_short_self_query_skips_relevant_search(self):
        knowledge = FakeKnowledge()
        context = prefetch_mention_context(build_default_tools(knowledge), ROOM, "wxid_a", "我是谁")
        searches = [call for call in knowledge.calls if call[0] == "search"]
        self.assertEqual(searches, [("search", ROOM, "", 7, 5, 1800)])
        self.assertEqual([item["id"] for item in context.knowledge], [1, 2])

    def test_long_query_with_self_hint_still_searches(self):
        knowledge = FakeKnowledge()
        query = "你知道我是谁吗还有我叫什么名字"
        self.assertGreater(len(query), 12)
        prefetch_mention_context(build_default_tools(knowledge), ROOM, "wxid_a", query)
        self.assertEqual(len([call for call in knowledge.calls if call[0] == "search"]), 2)


if __name__ == "__main__":
    unittest.main()
