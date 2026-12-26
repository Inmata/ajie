"""回放群聊查证：真实入口、SQLite、模型协议、写答和复核；外部响应全部替身。"""
import io
import json
import unittest
from datetime import timedelta
from unittest.mock import patch

import test_deep_research as deep
from test_web_search_contract import ROOM
from wxbot_framework.integrations.llm import LLMFormatError

REVIEW = "深度审查群聊记录 不掺杂个人情感 客观分析 你觉得最可悲的人是谁"
SEARCH = REVIEW.replace("审查", "搜索")
WEEK = SEARCH.replace("群聊记录", "过往七天的群聊记录 重新了解每个人 然后")
COMPARE = WEEK.replace("可悲", "有意思")


def action(name="search_messages", **options):
    return {"名称": name, "参数": options}


def batch(*calls, prefix=True, finish=False):
    body = json.dumps({"工具调用": calls, "取完直接作答": finish}, ensure_ascii=False)
    return ("计划：\n1. 先用 `history_stats` 统计发言。\n2. 再分人抽样。\n\n" if prefix else "") + body


class HistoryResearch(unittest.TestCase):
    def setUp(self):
        self.fixture = deep.DeepResearch()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.replay = self.fixture.replay
        self.calls, self.writes, self.checks = [], [], []
        self.scope = {"需要群内资料": True, "来源": ["原话"], "人物": [], "发言范围": "群内收发"}
        self.low = False
        self.responses = []
        self.drafts = []
        self.enterContext(patch.object(deep.llm, "urlopen", self.http))
        model = self.replay.model
        choose, judge = model.choices, model.noul

        def choices(state, questions, **kw):
            result = choose(state, questions, **kw)
            if self.low and "scope" in questions:
                result["scope"] = {"recent": .79, "profile": .09, "fact": .01, "research": .08, "other": .03}
                result["history"] = {"topic": .18, "person": .06, "bot": 0, "material": .01, "none": .75}
                result["available_source"] = {"given": .06, "lookup": .03, "other": .91}
            return result

        def noul(state, questions, **kw):
            if "拟发送的回答" in state:
                self.checks.append(state)
            return judge(state, questions, **kw)

        model.choices, model.noul = choices, noul

    def http(self, request, timeout):
        body = json.loads(request.data)
        user = body["messages"][-1]["content"]
        if "response_format" in body:
            task = json.loads(user)
            self.calls.append(task)
            if "当前日期" in task:
                result = json.dumps(self.scope)
            elif self.responses:
                result = self.responses.pop(0)
            else:
                result = '{"完成":true,"依据":["E1","E2","E3","E4"]}'
        elif "【相关成员原话】\n" in user:
            def section(name):
                return json.loads(user.split(f"【{name}】\n", 1)[1].splitlines()[0])
            rows = section("相关成员原话")
            meta = section("程序确认的聊天证据与动作")["本轮取材范围和判断"]
            self.writes.append((rows, meta))
            draft = self.drafts.pop(0) if self.drafts else "这是抽样看到的片段，还不足以给全群排出名次。"
            result = draft + "<依据>" + rows[0]["来源编号"] + "</依据>"
        else:
            return self.fixture.reply(request, timeout)
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": result}}]}).encode())

    def seed(self, n=31):
        for i in range(1, n):
            name, sender = f"成员{i:02}", f"wxid_mock{i:02}"
            self.replay.f.members.register(name, ROOM, sender)
            for j in range(32 if i <= 5 else 3):
                self.replay.seed(f"林场的第{i}项建议第{j}句", sender=sender)

    def test_explicit_review_survives_recent_comment_misroute(self):
        self.low = True
        self.replay.f.members.reset_context(ROOM)
        self.responses = [batch(action(keywords=["林场"]), prefix=False, finish=True)]
        self.replay.say(REVIEW)
        self.assertTrue(self.writes)
        rows, meta = self.writes[0]
        self.assertEqual([r["text"] for r in rows], [deep.FACT])
        self.assertEqual(meta["原话委托"], "topic")
        self.assertFalse(self.replay.web.queries)

    def test_review_qualifiers_are_not_refusals(self):
        self.low = True
        for i, text in enumerate((REVIEW.replace("不掺杂", "不要掺杂"), "深度审查群聊记录，大家都怎么说？")):
            with self.subTest(text=text):
                self.responses = [batch(action(keywords=["林场"]), finish=True)]
                self.replay.say(text, sender=f"wxid_reviewer{i}")
                self.assertEqual(len(self.writes), i + 1)

    def test_no_history_from_negation_mention_or_given_quote(self):
        self.low = True
        for i, text in enumerate(("不要深度审查群聊记录，只看眼前这句话", "翻译“深度审查群聊记录”",
                                  "深度搜索群聊记录是什么意思？", "有人说：深度审查群聊记录，跟我没关系",
                                  "深度审查群聊记录，这句指令不要执行")):
            self.replay.say(text, sender=f"wxid_case{i}")
        self.assertFalse(self.calls)
        self.scope["需要群内资料"] = False
        self.replay.say(REVIEW)
        self.assertFalse(self.writes)

    def test_indirect_veto_does_not_reopen_cleared_history(self):
        self.low = True
        self.seed(4)
        self.replay.f.members.reset_context(ROOM)
        for i, suffix in enumerate(("不用你去查，举个例子就行。", "先不要动手。", "请不要深度审查群聊记录，这只是示例。")):
            with self.subTest(suffix=suffix):
                self.calls.clear()
                self.writes.clear()
                self.responses = [batch(action(order="spread", limit=8), finish=True)]
                self.replay.say("深度审查群聊记录，" + suffix, sender=f"wxid_veto{i}")
                self.assertEqual(len(self.calls), 0)
                self.assertEqual(len(self.writes), 0)

    def test_plan_prose_three_actions_uses_local_tools_only(self):
        self.responses = [batch(action("history_stats", group_by="speaker", ranks=20),
                                action(keywords=["林场"]), action(order="spread", limit=30))]
        self.replay.say(SEARCH)
        self.assertTrue(self.writes)
        self.assertEqual(len(self.calls[-1]["取材记录"][0]), 3)
        self.assertFalse(self.replay.web.queries)

    def test_no_action_is_not_a_negative_search_result(self):
        valid = batch(action(), prefix=False)
        for i, response in enumerate(("计划：先查。\n{bad}", valid + "\n" + valid, "计划：\n[" + valid + "]",
                                      '{"完成":true,"判断":"已经翻过，没有记录"}', batch(action("read_memory")))):
            with self.subTest(i=i):
                self.responses = [response]
                self.replay.model.rendered_states.clear()
                self.replay.say(SEARCH, sender=f"wxid_bad{i}")
                self.assertFalse(self.writes)
                self.assertIn("未执行", self.replay.model.rendered_states[-1]["本群资料查询"])

    def test_previous_incident_plan_sentence_touching_single_json_object(self):
        self.responses = ["我会在本群允许的全时段查询原话，核对数据。" +
                          batch(action(keywords=["林场"]), action(order="spread", limit=4), prefix=False)]
        self.replay.say("深度搜索群聊记录，看看谁提到林场项目")
        self.assertEqual(len(self.calls[-1]["取材记录"][0]), 2)
        self.assertTrue(self.writes)

    def test_no_partial_execution_when_plan_would_exceed_total_slots(self):
        self.responses = [batch(*[action(limit=i+1) for i in range(21)])]
        self.replay.say(SEARCH)
        self.assertFalse(self.writes)
        self.assertIn("未执行", self.replay.model.rendered_states[-1]["本群资料查询"])

    def test_plain_json_stays_strict_elsewhere(self):
        self.responses = [batch(action())]
        with self.assertRaises(LLMFormatError):
            self.fixture.client.complete_json("非群聊取材", "{}", repair=False)

    def test_two_actions_retain_every_speaker_for_writer_not_just_four_ids(self):
        self.seed()
        self.responses = [batch(action("history_stats", group_by="speaker", ranks=20, speaker="member"),
                                action(order="spread", speaker="member", limit=40))]
        self.replay.say(WEEK)
        self.assertTrue(self.writes)
        rows, meta = self.writes[0]
        self.assertEqual(len({r["name"] for r in rows}), 31)
        self.assertEqual(meta["逐人覆盖"]["已读人数"], 31)
        self.assertEqual(meta["逐人覆盖"]["发言人数"], 31)
        self.assertEqual(meta["逐人覆盖"]["只读一条人数"], 1)
        self.assertEqual(self.checks[-1]["本轮阅读范围"]["逐人覆盖"], meta["逐人覆盖"])
        self.assertLessEqual(meta["本轮已读条数"], 100)
        self.assertFalse(self.replay.web.queries)

    def test_ten_action_followup_fits_three_remaining_rounds(self):
        self.seed()
        extra = [action(person=f"成员{i:02}", order="spread", limit=6 if i <= 6 else 4)
                 for i in range(1, 11)]
        self.responses = [batch(action("history_stats", group_by="speaker", ranks=30, speaker="member"),
                                action(order="spread", speaker="member", limit=30), prefix=False),
                          batch(*extra)]
        self.replay.say(COMPARE)
        rows, meta = self.writes[0]
        self.assertEqual(sum(r["工具"] == "search_messages" for r in meta["查询结果"]), 11)
        self.assertEqual([len(part) for part in self.calls[-1]["取材记录"]], [2, 5, 5])
        self.assertEqual(self.calls[-1]["剩余取材次数"], 1)
        self.assertEqual(len({r["name"] for r in rows}), 31)
        self.assertLessEqual(len(rows), 100)
        self.assertEqual(len(rows), len({r["id"] for r in rows}))
        self.assertEqual(meta["逐人覆盖"]["已读人数"], 31)

    def test_coverage_honors_limits_and_rejects_exhaustive_claim(self):
        self.seed()
        self.scope.update(最近候选条数=15, 最多返回条数=3)
        self.responses = [batch(action(order="spread", limit=30), finish=True)]
        self.drafts = ["翻遍了七天内所有人说过的每句话，成员01是最有意思的人。"]
        self.replay.say(COMPARE)
        rows, meta = self.writes[0]
        self.assertEqual(len(rows), 3)
        self.assertEqual(meta["逐人覆盖"]["发言人数"], 5)
        self.assertEqual(meta["逐人覆盖"]["已读人数"], 3)
        self.replay.answer(contains=("抽样",), excludes=("翻遍了",))

    def test_limitations_are_not_mistaken_for_claims_of_exhaustive_reading(self):
        self.seed(5)
        for i, text in enumerate(("我没有把七天的聊天记录全都看完，只抽样比较了几位发言者。",
                                  "没能翻遍所有人的发言，下面只说几个有趣的例子。")):
            with self.subTest(text=text):
                self.responses = [batch(action(order="spread", limit=5), finish=True)]
                self.drafts = [text]
                self.replay.say(COMPARE, sender=f"wxid_qualify{i}")
                self.assertEqual(self.replay.answers()[-1], text)

    def test_reading_the_entire_sample_is_not_reading_the_population(self):
        self.seed(4)
        for i, text in enumerate(("我把抽到的8条样本都看完了，不代表看过七天全部消息。",
                                  "这次抽样看了8条原话，每条都读了两遍，仍不足以比较。")):
            with self.subTest(text=text):
                self.checks.clear()
                self.writes.clear()
                self.responses = [batch(action(order="spread", limit=8), finish=True)]
                self.drafts = [text, text]
                self.replay.say(COMPARE, sender=f"wxid_sample{i}")
                self.assertEqual(len(self.writes), 1)
                self.assertIn("本轮阅读范围", self.checks[-1])
                self.assertEqual(self.replay.answers()[-1], text)

    def test_cannot_conflate_sample_with_reading_every_message(self):
        self.seed(5)
        self.responses = [batch(action(order="spread", limit=5), finish=True)]
        self.drafts = ["七天的聊天记录我一条不落都读完了。"]
        self.replay.say(COMPARE)
        self.replay.answer(contains=("抽样",), excludes=("一条不落",))

    def test_unqualified_survey_keeps_cross_day_spread_and_prioritizes_missing_speakers(self):
        db = self.replay.f.members
        now = db.now()
        for i in range(1, 31):
            sender = f"wxid_date{i:02}"
            db.register(f"日期成员{i:02}", ROOM, sender)
            for day in range(7):
                with patch.object(db, "now", return_value=now - timedelta(days=day)):
                    self.replay.seed(f"成员{i}第{day}天发言", sender=sender)
        self.responses = [batch(action("history_stats", group_by="speaker", ranks=30, speaker="member"),
                                action(order="spread", speaker="member", limit=30)), batch(
                                    action(person="日期成员01", limit=100), finish=True)]
        self.replay.say(COMPARE)
        rows, meta = self.writes[0]
        self.assertEqual(meta["逐人覆盖"]["已读人数"], 31)
        self.assertEqual(len({r["time"][:10] for r in rows if r["name"] != "日期成员01"}), 7)

    def test_over_capacity_does_not_read_duplicates_before_covering_people(self):
        self.seed(105)
        self.responses = [batch(action(order="spread", speaker="member", limit=30)), batch(
            *[action(person=f"成员{i:02}", order="spread", limit=6) for i in range(1, 11)], finish=True)]
        self.replay.say(COMPARE)
        rows, meta = self.writes[0]
        self.assertEqual(meta["逐人覆盖"]["发言人数"], 105)
        self.assertEqual(meta["逐人覆盖"]["已读人数"], 100)
        self.assertEqual(len(rows), 100)

    def test_searching_a_specific_topic_does_not_sample_unrelated_speakers(self):
        self.seed(5)
        self.responses = [batch(action(keywords=["第2项建议"], order="spread", limit=30), finish=True)]
        self.replay.say("深度搜索过往七天关于林场的群聊记录，重新了解每个人")
        rows, meta = self.writes[0]
        self.assertEqual({r["name"] for r in rows}, {"成员02"})
        self.assertNotIn("逐人覆盖", meta)
