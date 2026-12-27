"""只用合成的冻结记录。回放的当前列走安装包内的业务规则。"""
import json
import unittest
from copy import deepcopy
from types import SimpleNamespace

from ajie import VERSION
from ajie.trace_replay import replay
from wxbot_framework.conversation.answer_material import material_needs


class TraceReplay(unittest.TestCase):
    def setUp(self):
        self.snapshot = dict(version="旧版", task={}, rows=[], flow={"outcome": "后台未确认"},
                             scene={"state": "visible", "partial": False, "items": []})

    def event(self, kind, subject=None, *, parent=None, data=None, **fields):
        event = str(len(self.snapshot["rows"]))
        self.snapshot["rows"].append(dict(kind=kind, event_id=event, subject=subject, parent=parent, fields=fields))
        if data:
            sections = [dict(label=label, value=value) for label, value in data.items()]
            self.snapshot["scene"]["items"].append(dict(event=event, kind=kind, title=kind, sections=sections))
        return event

    def step(self, result, title):
        found = [s for s in result["steps"] if s["title"].startswith(title)]
        self.assertEqual(len(found), 1, title)
        return found[0]["before"], found[0]["after"]

    def test_replay_by_event_and_draft_not_last_model_call_or_last_receipt(self):
        self.event("front.snapshot", revision=3, data={"当前提问": "不要联网，随便聊聊", "联网": "开启",
                                                       "引用作者": "乙", "引用原文": "随口一问"})
        self.event("front.route", allowed=True)
        self.event("writer.begin", "b", data={"详细答复": "关闭", "允许语音": "关闭"}, selected=True)
        for parent, mode, status, answer in (
                ("b", "generation", "returned", "改写前"), ("b", "generation", "returned",
                 '{"reply":"[机器人发言]：好呀<依据>E1</依据>。那就聊聊。"}'),
                ("b", "generation", "failed", "失败的调用"), ("b", "judge", "returned", "无关的评分"),
                ("other", "generation", "returned", "另一稿")):
            self.event("model.attempt", parent=parent, mode=mode, stage="write", status=status, data={"模型返回": answer})
        self.event("writer.draft", "b", data={"候选答复": "旧候选"})
        plan = self.event("writer.delivery_plan", parent="b",
                          data={"清理前内容": "[好呀](https://example.org/)。那就聊聊。", "清理链接": "开启", "按提问分档": "开启"})
        self.event("writer.selected", "s", revision=3, link_ref=plan,
                   data={"选用答复": "旧定稿", "分段档位": "qa", "正文字节预算": "1015", "艾特": "开启"})
        self.event("writer.part", "part", parent="s", mentioned=True, data={"本段文字": "旧定稿"})
        self.event("delivery.request", "status", role="progress", medium="text", data={"提交内容": "正在处理"})
        self.event("delivery.attempt", parent="status", role="progress", status="backend_submit_only")
        self.event("delivery.request", "answer", role="answer", medium="text", status="returned",
                   byte_size=17, data={"提交内容": "@甲\u2005\n旧定稿"})
        self.event("delivery.attempt", parent="answer", role="answer", status="confirmation_pending")
        self.snapshot["scene"]["items"].reverse()
        frozen = deepcopy(self.snapshot)
        result = replay(self.snapshot)
        self.assertEqual(self.snapshot, frozen)
        self.assertEqual((result["baseline"], result["candidate"]), ("旧版", VERSION))
        self.assertEqual(self.step(result, "本轮联网条件"), ("具备联网条件", "本条未获准联网"))
        self.assertEqual(self.step(result, "引用原文"), ("乙：随口一问", "乙：随口一问"))
        self.assertEqual(self.step(result, "第 1 稿"), ("旧候选", "好呀。那就聊聊。"))
        self.assertEqual(self.step(result, "选用答复"), ("旧定稿", "好呀。那就聊聊。"))
        self.assertEqual(self.step(result, "文字分档"), ("普通问答", "闲聊"))
        self.assertEqual(self.step(result, "第 1 段"), ("艾特 · 正文 3 字 · 9 字节\n旧定稿", "艾特 · 正文 2 字 · 6 字节\n好呀"))
        self.assertEqual(self.step(result, "第 2 段"), (None, "普通文字 · 正文 4 字 · 12 字节\n那就聊聊"))
        self.assertEqual(self.step(result, "文字答复的提交"), ("等待确认 · 整条 17 字节\n@甲\u2005\n旧定稿", None))
        self.assertNotIn("正在处理", str(result))
        self.event("delivery.confirmation", parent="answer", role="answer", status="backend_submit_only")
        self.assertIn("后台已确认提交", self.step(replay(self.snapshot), "文字答复的提交")[0])

    def test_byte_budget_and_voice_remainder(self):
        self.event("writer.selected", "s", data={"选用答复": "前面已朗读。你好🙂呀", "分段档位": "detail",
                                                  "正文字节预算": "7", "艾特": "关闭"})
        self.event("writer.remaining", parent="elsewhere", data={"剩余文字": "别的答复"})
        self.event("writer.remaining", parent="s", ordinal=2, data={"剩余文字": "你好🙂呀"})
        self.event("writer.part", "part", parent="s", ordinal=2, mentioned=False, data={"本段文字": "旧文字"})
        result = replay(self.snapshot)
        self.assertTrue(self.step(result, "第 1 段")[0].endswith("旧文字"))
        self.assertEqual(self.step(result, "第 1 段")[1], "普通文字 · 正文 2 字 · 6 字节\n你好")
        self.assertEqual(self.step(result, "第 2 段")[1], "普通文字 · 正文 2 字 · 7 字节\n🙂呀")
        self.assertNotIn("别的答复", str(result))

    def test_missing_first_piece_keeps_its_position_even_if_plan_is_unavailable(self):
        self.snapshot["scene"]["partial"] = True
        self.event("writer.selected", "s", data={"选用答复": "一。二。", "分段档位": "chat",
                                                  "正文字节预算": "1000", "艾特": "开启"})
        self.event("writer.part", "part", parent="s", ordinal=1, mentioned=False, data={"本段文字": "二"})
        result = replay(self.snapshot)
        self.assertIsNone(self.step(result, "第 1 段")[0])
        self.assertEqual(self.step(result, "第 2 段"), ("普通文字 · 正文 1 字 · 3 字节\n二",) * 2)
        self.snapshot["scene"]["items"].pop(0)
        self.assertEqual(self.step(replay(self.snapshot), "第 2 段"), ("普通文字 · 正文 1 字 · 3 字节\n二", None))

    def test_tool_disabled_keeps_user_request_separate_from_feature_setting(self):
        self.event("front.snapshot", data={"当前提问": "请联网查最新公告", "联网": "关闭"})
        self.event("public.bind", "initial", allowed=True)
        self.event("public.bind", "correction", parent="initial", allowed=False)
        self.event("front.route", allowed=False)
        result = replay(self.snapshot)
        self.assertEqual(self.step(result, "联网工具开关"), ("关闭", "关闭"))
        self.assertEqual(self.step(result, "本条提问的联网授权"), ("通过", "通过"))
        self.assertEqual(self.step(result, "本轮联网条件"), ("工具已关闭", "工具已关闭"))

    def test_no_candidate_or_plan_inferred_from_failed_request(self):
        self.event("delivery.request", "r", role="answer", medium="text", status="failed", data={"提交内容": "未发出的正文"})
        result = replay(self.snapshot)
        self.assertEqual(self.step(result, "文字答复的提交"), ("提交请求失败\n未发出的正文", None))
        self.assertTrue(all(s["after"] is None for s in result["steps"]))
        self.snapshot["scene"]["state"] = "hidden"
        self.assertNotIn("未发出的正文", str(replay(self.snapshot)))

    def test_missing_model_return_does_not_reuse_earlier_draft_or_empty_reply(self):
        for draft in ("first", "second"):
            self.event("writer.begin", draft, data={"允许语音": "关闭"})
            self.event("model.attempt", parent=draft, stage="write", mode="generation", status="returned",
                       data={"模型返回": "【机器人发言】" if draft == "first" else "上一版"})
            if draft == "second":
                self.event("model.attempt", parent=draft, stage="write", mode="generation", status="returned")
            self.event("writer.draft", draft, data={"候选答复": "旧稿"})
        result = replay(self.snapshot)
        self.assertEqual(self.step(result, "第 1 稿"), ("旧稿", None))
        self.assertEqual(self.step(result, "第 2 稿"), ("旧稿", None))
        self.assertTrue(all(s["after"] is None for s in result["steps"]))

    def test_frozen_judge_scores_reach_real_material_rules_only_for_same_criteria(self):
        query = "查下以前群里怎么聊的"
        self.event("front.snapshot", version=4, data={"当前提问": query})
        snapshot = SimpleNamespace(generation=4, history=[{"speaker_name": "乙", "text": "群里聊过"}], speaker_name="甲")

        def capture(state, questions, *, timeout):
            criteria = {k: dict(type="choice", instructions=q, criteria=c) for k, (q, c) in questions.items()}
            self.event("model.attempt", "intent", status="started", mode="judge",
                       data={"判断输入": json.dumps(state), "判据": json.dumps(criteria)})
            picked = dict(scope="research", history="topic", public="no", correction="no", available_source="lookup")
            scores = {k: {option: float(option == picked[k]) for option in c} for k, (_, c) in questions.items()}
            self.event("model.attempt", "intent", status="returned", mode="judge", data={"判断分数": json.dumps(scores)})
            return scores

        material_needs(SimpleNamespace(choices=capture), query, snapshot, None, None)
        self.event("front.intent", route="on_demand", reason="votes", phase="none", selected=False)
        self.assertEqual(self.step(replay(self.snapshot), "取材意图"),
                         ("按需 · 不查原话 · 不查公开资料", "群内取材 · 群内话题 · 不查公开资料"))
        self.snapshot["scene"]["items"][1]["sections"][1]["value"] = "{}"
        self.assertIsNone(self.step(replay(self.snapshot), "取材意图")[1])
