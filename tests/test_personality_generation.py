"""角色生成与内部任务隔离；样稿质量由真实模型回放另行验收。"""
import json
import logging
import unittest
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from wxbot_framework.conversation.answer_material import gather_answer_material
from wxbot_framework.conversation.dialogue import CHAT_STYLE_PROMPT, SYSTEM
from wxbot_framework.conversation.mention_tools import ToolResult
from wxbot_framework.conversation.personality import (Creator, REPLY_TAIL,
    PersonalityExpired, PersonalityLLM, PersonalityState, system_with_personality)


class PersonalityGenerationTests(unittest.TestCase):
    def test_reply_preserves_facts_and_options_without_continuing_old_assistant_style(self):
        client = Mock()
        state = PersonalityState("room", supplement="口头禅：兄弟")
        model = PersonalityLLM(client, state, current=lambda: True, for_reply=True)
        history = [{"role": "user", "content": "P2：周日去南馆"},
                   {"role": "assistant", "content": "周六去北馆，你笨死了"}]
        model.complete_text(SYSTEM + "\n保留【语音】标记", "【当前提问】是周日南馆", history=history, detail=True)
        system, user = client.complete_text.call_args.args
        self.assertIn(CHAT_STYLE_PROMPT, system)
        self.assertIn("不能设置提醒", system)
        self.assertIn("保留【语音】标记", system)
        self.assertIn("自称「A姐」", system)
        self.assertIn("口头禅：兄弟", system)
        self.assertIn('"role": "assistant"', user)
        self.assertIn("周六去北馆，你笨死了", user)
        self.assertIn("P2：周日去南馆", user)
        self.assertTrue(user.endswith(REPLY_TAIL))
        self.assertEqual(client.complete_text.call_args.kwargs, {"detail": True})
        self.assertEqual(len(history), 2)

    def test_internal_tasks_and_brief_replies_exclude_personal_relationships(self):
        history = [{"role": "assistant", "content": "旧答复"}]
        client = Mock()
        state = PersonalityState("room", creator=Creator(2, "测试作者", "wxid_author", "私有资料"))
        model = PersonalityLLM(client, state, current=lambda: True)
        for method in ("complete_text", "complete_json"):
            getattr(model, method)(SYSTEM, "原输入", history=history, max_tokens=256)
            system, user = getattr(client, method).call_args.args
            self.assertEqual(user, "原输入")
            self.assertEqual(system, system_with_personality(SYSTEM, state))
            self.assertNotIn("私有资料", system)
            self.assertEqual(getattr(client, method).call_args.kwargs, {"history": history, "max_tokens": 256})
        model = PersonalityLLM(client, state, current=lambda: True, for_reply=True)
        model.complete_text("进度", "原输入", brief_persona=True)
        self.assertNotIn("私有资料", str(client.complete_text.call_args))
        model.complete_text("发言", "原输入")
        system, user = client.complete_text.call_args.args
        self.assertIn("私有资料", system)
        self.assertIn("面向全群", user)
        self.assertNotIn("wxid_author", system + user)

    def test_json_reply_keeps_schema_and_uses_same_role_boundary(self):
        client = Mock()
        client.complete_json.return_value = {"speak": True, "text": "我也想看看呀"}
        model = PersonalityLLM(client, PersonalityState("room"),
                               current=lambda: True, for_reply=True)
        result = model.complete_json('返回 JSON：{"speak":true,"text":""}', "场景", max_tokens=512)
        self.assertEqual(result, client.complete_json.return_value)
        self.assertIn('"speak":true', client.complete_json.call_args.args[0])
        self.assertTrue(client.complete_json.call_args.args[1].endswith(REPLY_TAIL))
        self.assertEqual(client.complete_json.call_args.kwargs, {"max_tokens": 512})

    def test_expiry_cancels_both_reply_formats_before_and_after_generation(self):
        for method in ("complete_text", "complete_json"):
            for states, called in (([False], False), ([True, False], True)):
                with self.subTest(method=method, states=states):
                    client = Mock()
                    model = PersonalityLLM(client, PersonalityState("room"),
                                           current=Mock(side_effect=states), for_reply=True)
                    with self.assertRaises(PersonalityExpired):
                        getattr(model, method)("规则", "问题")
                    self.assertEqual(getattr(client, method).called, called)

    def test_search_followup_stays_an_internal_task(self):
        client = Mock()
        client.complete_json.side_effect = [
            {"工具调用": [{"名称": "search_public", "参数": {"query": "展览 时间"}}]},
            {"工具调用": [{"名称": "search_public", "参数": {"query": "官方 展览 时间"}}]},
            {"依据": ["E2"]},
        ]
        model = PersonalityLLM(client, PersonalityState("room"), current=lambda: True)
        members = SimpleNamespace(now=lambda: datetime(2026, 10, 1, tzinfo=timezone.utc))
        snapshot = SimpleNamespace(room="room", history=[], anchor_id=1)
        search = Mock(side_effect=[ToolResult("search", True, "去年的展期"),
                                   ToolResult("search", True, "官网确认本期周日开放")])
        result = gather_answer_material(model, members, None, None, snapshot, "展览时间？", None,
                                        current=True, search=search, guard=nullcontext, logger=logging.getLogger())
        self.assertEqual([c.args[0].splitlines()[0] for c in search.call_args_list], ["展览 时间", "官方 展览 时间"])
        self.assertEqual([r["内容"] for r in result.public], ["官网确认本期周日开放"])
        followup = client.complete_json.call_args_list[1].args[1]
        self.assertNotIn(REPLY_TAIL, followup)
        self.assertIn("去年的展期", str(json.loads(followup)["取材记录"]))
