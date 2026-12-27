"""用群聊入口复现长问题、催进度和明确重搜。只替换模型与外部服务。"""
from threading import Event
from unittest import TestCase

import test_web_search_contract as web
import test_trace_foreground as foreground
from wxbot_framework.integrations.llm import LLMTimeoutError


TOPIC = "KV Cache，仅让一层供各层共享，说能减少九成显存，讲讲这个方案的细节"
RESULT = "某研究在部分模型中跨层复用缓存"
QUERY = "KV Cache 一层 共享 显存 私人便签 QN731"


class PublicFollowups(TestCase):
    def setUp(self):
        self.trace = foreground.ForegroundTrace()
        self.trace.setUp()
        self.addCleanup(self.trace.doCleanups)
        h = self.h = self.trace.replay()
        h.public_turn(QUERY, RESULT)
        h.model.topics = ((RESULT, "这项研究只在部分模型中验证了跨层复用缓存。"),)
        choices = h.model.choices

        def vote(state, questions, **options):
            result = choices(state, questions, **options)
            if h.model.public and "public" in result:
                result["public"].update(yes=.678, no=.322)
            if not h.model.public and "delivery_status" in result.get("next", {}):
                result["next"] = {n: .7345 if n == "delivery_status" else .2655 if n == "text" else 0
                                  for n in result["next"]}
            return result

        h.model.choices = vote

    def progress(self, line, **options):
        h = self.h
        h.model.public = False
        start = len(h.sent)
        before = len(h.web.queries)
        h.say(line, **options)
        self.assertEqual(len(h.web.queries), before)
        items = h.sent[start:]
        self.assertEqual(len(items), 1, items)
        self.assertEqual(items[0][-1], "status")
        text = items[0][2]
        self.assertNotRegex(text, "分段|收件|是否看过|第1段")
        return text

    def test_question_progress_and_impatience_refer_to_one_real_search(self):
        h = self.h
        h.say(TOPIC)
        self.assertEqual(len(h.web.queries), 1)
        self.assertIn("KV Cache", h.web.queries[0])
        self.assertRegex(h.web.queries[0], "共享|显存")
        self.assertNotRegex(h.web.queries[0], "私人便签|QN731|讲讲")
        h.answer(contains=("跨层复用缓存",))
        self.assertRegex(self.progress("搜到了吗"), "已结束|已完成|已查到")
        self.assertRegex(self.progress("这么久？"), "已结束|已完成|已查到")
        rows = self.trace.events()
        links = self.trace.fields(rows, "public.followup")
        target = self.trace.fields(rows, "reply.accept")[0]["target_ref"]
        self.assertEqual([r["target_ref"] for r in links], [target, target])
        self.assertEqual(len(self.trace.fields(rows, "public.invoke")), 1)
        h.say("再搜一下")
        self.assertEqual(len(h.web.queries), 2)
        self.assertIn("KV Cache", h.web.queries[-1])

    def test_punctuation_and_non_topic_specific_clauses(self):
        for line in (TOPIC + "？", TOPIC.replace("，", ","), TOPIC.replace("，", "\n"),
                     TOPIC.replace("，", "；"), TOPIC.replace("，", "")):
            with self.subTest(line=line):
                self.h.web.queries.clear()
                self.h.say(line)
                self.assertTrue(self.h.web.queries)
                self.assertEqual(len(self.h.web.queries), 1)
                query = self.h.web.queries[0]
                self.assertIn("KV Cache", query)
                self.assertNotRegex(query, "私人便签|QN731|讲讲")
        self.h.web.queries.clear()
        self.h.model.try_web = ["Delta Codec 分块 压缩 QN731"]
        self.h.say("Delta Codec，按分块分别压缩，体积能少四成，具体是怎么回事？")
        query, = self.h.web.queries
        self.assertIn("Delta Codec", query)
        self.assertNotIn("QN731", query)

    def test_only_adjacent_topic_constraints_are_public(self):
        from wxbot_framework.conversation.public_search import public_words

        for note in ("今晚八点碰头", "明早去三号楼", "群里那位说的", "这次暗号是四成"):
            question = f"Delta Codec，{note}，速度能快两倍，这个新说法讲讲细节？"
            self.assertEqual(public_words(question), "Delta Codec")
        self.assertEqual(public_words("下班见面，在三号楼，讲讲这个？"), "")
        self.assertEqual(public_words("Delta Codec今晚八点碰头这个说法讲讲细节"), "Delta Codec")
        self.assertEqual(public_words("压缩算法，大小减少三成，讲讲原理"), "压缩算法 大小减少三成")
        self.assertIn("共享", public_words("Delta Cache，只让一层给所有层共享，显存能省九成，这个新说法讲讲细节？"))

    def test_no_subject_clarifies_without_empty_planner_or_private_egress(self):
        h = self.h
        h.seed("群里有人在讨论 KV Cache")
        h.say("群里那个，内部编号 QN731，这个说法讲讲细节？")
        self.assertEqual(h.web.queries, [])
        self.assertFalse([p for p in h.model.plan_inputs if "可用工具" in p], h.model.plan_inputs)
        h.status(matches=("未启动|没有启动|尚未搜索", "哪个|主题|对象|名称"))
        self.assertRegex(self.progress("查到了没"), "未发起|没启动|没有启动|未启动|尚未搜索")
        self.assertNotIn("QN731", str(self.trace.events()))

    def test_progress_is_private_to_current_question_and_does_not_research(self):
        h = self.h
        h.say(TOPIC)
        self.assertNotRegex(self.progress("搜到了吗", sender=web.B), "已完成|已结束|已查到|KV Cache")
        self.assertRegex(self.progress("搜到了吗"), "已结束|已完成|已查到")
        h.say("换个话题，今天有点累")
        self.assertNotRegex(self.progress("查询有结果了吗"), "已查到|已完成|已结束|KV Cache")

    def test_empty_failed_and_unstarted_are_different(self):
        for value, expected in (("", "没有返回|为空|没返回"),
                                (web.MagpieToolsUnavailableError("离线服务不可用"), "失败|超时")):
            with self.subTest(expected=expected):
                self.h.model.public = True
                self.h.web.answer = value
                start = len(self.h.web.queries)
                self.h.say(TOPIC)
                self.assertEqual(len(self.h.web.queries), start + 1)
                self.assertRegex(self.progress("搜到了吗"), expected)

    def test_slow_status_writer_cannot_submit_twice(self):
        h = self.h
        h.say(TOPIC)
        attempts = []

        def timeout(*args, **kwargs):
            attempts.append(kwargs.get("timeout"))
            raise LLMTimeoutError("隔离模拟超时")

        h.model.complete_text = timeout
        self.assertRegex(self.progress("搜到了吗"), "已结束|已完成|已查到")
        self.assertTrue(attempts)
        self.assertEqual(len(h.web.queries), 1)

    def test_one_search_while_waiting_and_no_new_request_on_progress(self):
        from wxbot_framework.conversation.slow_replies import SlowReplies
        from support import wait_for
        h = self.h
        slow = h.f.plugin._slow = SlowReplies(h.f.ctx.logger)
        self.addCleanup(slow.close)
        request, release = Event(), Event()
        self.addCleanup(release.set)

        def wait(query):
            request.set()
            release.wait(5)
            return RESULT

        h.web.answer = wait
        h.say(TOPIC, wait=False)
        self.assertTrue(request.wait(3))
        h.say("搜到了吗？", wait=False)
        wait_for(lambda: any("等结果" in body and purpose == "status" for _, _, body, purpose in h.sent))
        release.set()
        h.flush()
        h.answer(contains=("跨层复用缓存",))
        self.assertEqual(len(h.web.queries), 1)
        self.assertEqual(len(h.received("status")), 1)

    def test_topic_boundary_does_not_publish_adjacent_remarks(self):
        h = self.h
        phone = "138" + "0" * 8
        h.model.try_web = [f"KV Cache 私人约定 晚上八点见 QN731 wxid_abc {phone}"]
        for aside in ("我晚上八点见朋友", "私人约定 QN731", f"手机 {phone}", "备注：wxid_abc", "「晚上八点见」"):
            with self.subTest(aside=aside):
                h.web.queries.clear()
                h.say("KV Cache，仅让一层供各层共享，" + aside + "，讲讲这个方案的细节？")
                self.assertEqual(len(h.web.queries), 1)
                self.assertIn("KV Cache", h.web.queries[0])
                self.assertNotRegex(h.web.queries[0], f"私人|八点|约定|QN731|wxid|{phone}|手机|备注")
        for line in ("不要联网，" + TOPIC, "只查本群聊天记录，" + TOPIC, "请翻译「" + TOPIC + "」"):
            with self.subTest(line=line):
                h.web.queries.clear()
                h.say(line)
                self.assertEqual(h.web.queries, [])

    def test_unrelated_quote_or_new_task_cannot_repeat_old_search(self):
        h = self.h
        h.say(TOPIC)
        self.assertNotRegex(self.progress("搜到了吗", data={"quote": {"svrid": "7876500000000002111"}}),
                            "已完成|已结束|已查到")
        self.progress("再搜一下", sender=web.B)
        h.say("换个话题聊会儿")
        self.progress("再搜一下")
        self.assertEqual(len(h.web.queries), 1)

    def test_delivery_question_still_uses_segment_evidence(self):
        self.h.say(TOPIC)
        self.h.model.public = False
        self.h.say("刚才那条答复发出去了吗？")
        self.assertIn("本机发送记录", self.h.model.rendered_states[-1])
        self.assertEqual(len(self.h.web.queries), 1)
