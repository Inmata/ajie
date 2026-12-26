"""Ingress through the real HTTP clients, with synthetic group history and no external calls."""
import io
import json
import threading
import time
import unittest
from urllib.error import HTTPError, URLError
from unittest.mock import patch

import test_web_search_contract as chat
from test_llm import TricklingServer
from wxbot_framework.conversation.slow_replies import SlowReplies, RESEARCH_WORKERS
from wxbot_framework.integrations import llm
from wxbot_framework.integrations.deadline_http import HTTP_CANCEL, build_deadline_opener
from wxbot_framework.integrations.jev import JevClient
from wxbot_framework.integrations.llm import LLMClient
from wxbot_framework.integrations.reply_budget import CURRENT, ReplyBudget, ReplyCallLimit

DEEP = "深度审查群里的聊天记录，不掺杂个人情感，找出大家最常提到的项目并说明依据"
DETAIL = "详细查群里资料，然后做详细回答，大家最常提哪个项目？"
FACT = "我们这次主要讨论的是林场项目"
ANSWER = "大家一直在讨论林场项目。"


class DeepResearch(unittest.TestCase):
    def setUp(self):
        replay = self.replay = chat.SearchContracts()
        self.addCleanup(replay.doCleanups)
        replay.setUp()
        replay.seed(FACT)
        model = replay.model
        model.local = True
        model.try_local = ["林场"]
        model.topics = ((FACT, ANSWER),)
        options = {"base_url": "http://127.0.0.1:1", "api_key": "offline", "timeout_seconds": 45,
                   "chat_timeout_seconds": 60, "detail_max_tokens": 2048}
        self.client = replay.f.ctx._llm = LLMClient(options)
        self.reviewer = JevClient(options)
        self.calls = []
        self.slow = False
        self.scope = "research"
        self.history = "topic"
        choose, judge = model.choices, model.noul

        def choices(state, questions, **kw):
            result = choose(state, questions, **kw)
            if "scope" in questions and model.local:
                result["scope"] = {self.scope: 1}
                result["history"] = {self.history: 1}
            return result

        def noul(state, questions, **kw):
            if CURRENT.get() and CURRENT.get().stage == "核对回复":
                return self.reviewer.noul(state, questions, **kw)
            return judge(state, questions, **kw)

        model.choices, model.noul = choices, noul
        self.real_open = llm.urlopen
        self.enterContext(patch("wxbot_framework.integrations.llm.urlopen", self.reply))
        self.enterContext(patch("wxbot_framework.integrations.jev.urlopen", self.reply))

    def reply(self, request, timeout):
        data = json.loads(request.data)
        budget = CURRENT.get()
        stage = budget.stage if budget else "进度"
        self.calls.append((stage, timeout))
        if self.slow and stage in ("查群聊资料", "写回复", "核对回复"):
            # First pass is fast. The second lookup alone exceeds the old 45s,
            # preparation, overall 220s/250s caps; final writing also exceeds 120s.
            seconds = 8 if len(self.calls) == 1 else 300
            if timeout is not None and timeout < seconds:
                raise TimeoutError("synthetic deadline")
            prior = budget.clock()
            budget._clock = lambda: prior + seconds
            if seconds == 300:
                time.sleep(.15)  # let the real ReplyWait watchdog run
        if "questions" in data:
            return io.BytesIO(json.dumps({"answers": {k: {"noul": .01} for k in data["questions"]}}).encode())
        model = self.replay.model
        content = data["messages"][-1]["content"]
        if "response_format" in data:
            output = json.dumps(model.complete_json("", content))
        else:
            output = model.complete_text("", content)
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": output}}]}).encode())

    def check_finished(self, question):
        self.slow = True
        self.replay.say(question)
        self.assertGreaterEqual(self.calls.count(("查群聊资料", None)), 2, self.calls)
        self.assertIn(("写回复", None), self.calls)
        self.assertIn(("核对回复", None), self.calls)
        self.replay.answer(contains=("林场项目",))
        self.assertFalse(self.replay.web.queries)
        self.assertTrue(self.replay.model.plan_inputs[-1]["取材记录"])

    def test_deep_review_through_existing_history_route(self):
        self.check_finished(DEEP)

    def test_explicit_detailed_request(self):
        self.check_finished(DETAIL)

    def test_profile_and_summary_material_route(self):
        self.history = "material"
        self.check_finished("深入查一下本群资料和总结，找出讨论最多的项目，再具体说明理由。")

    def test_special_detail_is_not_a_negative(self):
        self.scope = "fact"
        self.check_finished("查群里以前那次讨论，特别详细地核实一下每个人怎么说的")

    def test_a_noun_or_rejected_detail_does_not_unbound_a_fact_lookup(self):
        self.scope = "fact"
        for i, text in enumerate((
                "查群里标准版原来多少钱，我不要你详细回答，只说数字",
                "帮我翻一下群里提到的那个详细地址，直接给我地址。",
                "翻一下群里标准版说过几次，不想听详细的，告诉我一个数字",
                "查下群里谁提过深度学习？",
                "群里谁说过“详细查一下讨论记录”？")):
            with self.subTest(text=text):
                self.calls.clear()
                self.replay.say(text, sender=f"wxid_noun_{i}")
                self.assertIn(("查群聊资料", 45), self.calls)
                self.assertTrue(all(timeout is not None for _, timeout in self.calls))

    def test_targeted_lookup_keeps_deadlines(self):
        self.scope = "fact"
        self.replay.say("不要详细分析，只查一下群里说的哪个项目？")
        self.assertIn(("查群聊资料", 45), self.calls)
        self.assertTrue(all(timeout is not None for _, timeout in self.calls))
        self.replay.answer(contains=("林场项目",))

    def test_ordinary_detailed_question_still_times_out(self):
        self.replay.model.local = False
        self.replay.say("详细说说蓝天为什么是蓝的？")
        self.assertIn(("写回复", 60), self.calls)
        self.assertTrue(all(timeout is not None for _, timeout in self.calls))

    def parallel(self):
        f = self.replay.f
        f.plugin._slow = SlowReplies(f.ctx.logger)
        self.addCleanup(f.plugin._slow.close)
        self.addCleanup(f.plugin._wait.close)

    def test_saturated_research_does_not_block_normal_mentions(self):
        self.parallel()
        replay = self.replay
        entered, release = threading.Semaphore(0), threading.Event()
        normal, busy = threading.Event(), threading.Event()

        def hold(request, timeout):
            if CURRENT.get().stage == "查群聊资料":
                entered.release()
                release.wait(5)
            return self.reply(request, timeout)

        def observe(text):
            if "普通回答" in text:
                normal.set()
            if "并发已满" in text:
                busy.set()

        replay.on_send = observe
        with patch.object(llm, "urlopen", hold):
            try:
                for i in range(RESEARCH_WORKERS):
                    replay.say(DEEP, sender=f"wxid_deep_{i}", wait=False)
                for _ in range(RESEARCH_WORKERS):
                    self.assertTrue(entered.acquire(timeout=2))
                replay.say(DEEP, sender="wxid_full", wait=False)
                self.assertTrue(busy.wait(2), replay.sent)
                replay.model.local = False
                replay.model.topics = ()
                replay.model.fallback_draft = "普通回答"
                replay.say("中午吃什么？", sender="wxid_new", wait=False)
                self.assertTrue(normal.wait(2), replay.sent)
            finally:
                replay.model.local = True
                replay.model.topics = ((FACT, ANSWER),)
                release.set()
                replay.flush()
        self.assertEqual(sum("林场项目" in text for text in replay.answers()), RESEARCH_WORKERS)

    def test_cancel_before_writing_starts_no_fallback_request(self):
        self.parallel()
        entered, release = threading.Event(), threading.Event()
        original = self.client.complete_text

        def pause(*args, **kw):
            if CURRENT.get().stage == "写回复":
                entered.set()
                release.wait(3)
            return original(*args, **kw)

        with patch.object(self.client, "complete_text", pause):
            try:
                self.replay.say(DEEP, wait=False)
                self.assertTrue(entered.wait(2))
                before = len(self.calls)
                self.replay.say("别查了", wait=False)
            finally:
                release.set()
                self.replay.flush()
        self.assertEqual(self.calls[before:], [])
        self.assertFalse(self.replay.answers())

    def test_cancel_closes_the_real_socket(self):
        self.parallel()
        server = TricklingServer()
        self.addCleanup(server.close)
        self.client.base_url = f"http://127.0.0.1:{server.port}"
        self.enterContext(patch.object(llm, "_opener", build_deadline_opener({})))
        entered, stopped = threading.Event(), threading.Event()
        original = server.trickle

        def trickle(conn):
            entered.set()
            original(conn)

        def hold(request, timeout):
            try:
                return self.real_open(request, timeout)
            finally:
                stopped.set()

        server.trickle = trickle
        with patch.object(llm, "urlopen", hold):
            self.replay.say(DEEP, wait=False)
            self.assertTrue(entered.wait(2))
            self.replay.say("先别回", sender="wxid_someone_else", wait=False)
            self.assertFalse(stopped.wait(.1))
            self.replay.say("先别回", wait=False)
            self.assertTrue(stopped.wait(1))
            self.replay.flush()
        self.assertFalse(self.replay.answers())

    def interrupt(self, *, stop):
        self.parallel()
        entered, stopped = threading.Event(), threading.Event()

        def hold(request, timeout):
            event = HTTP_CANCEL.get()
            entered.set()
            if event and event.wait(3):
                stopped.set()
                raise OSError("cancelled")
            return self.reply(request, timeout)

        with patch.object(llm, "urlopen", hold):
            m = self.replay.say(DEEP, wait=False)
            self.assertTrue(entered.wait(2))
            if stop:
                self.replay.f.plugin._wait.close()
            else:
                number = m.data["native_message_id"]
                self.replay.ingress.submit(chat.Message(
                    f"<revokemsg><newmsgid>{number}</newmsgid></revokemsg>", chat.ROOM, type=10002,
                    is_group=True, sender_id=m.sender_id, session_id=m.session_id))
            self.assertTrue(stopped.wait(1))
            self.replay.flush()
        self.assertFalse(self.replay.answers())

    def test_recall_stops_inflight_request(self):
        self.interrupt(stop=False)

    def test_shutdown_stops_inflight_request(self):
        self.interrupt(stop=True)

    def test_upstream_timeout_is_not_a_local_deadline(self):
        for i, error in enumerate((TimeoutError(), URLError(TimeoutError()))):
            attempts = []

            def interrupt_second(request, timeout):
                if CURRENT.get().stage == "查群聊资料":
                    attempts.append(timeout)
                    if len(attempts) == 2:
                        raise error
                return self.reply(request, timeout)

            with self.subTest(error=error), patch.object(llm, "urlopen", interrupt_second):
                self.replay.model.rendered_states.clear()
                self.replay.say(DEEP, sender=f"wxid_network_{i}")
                self.assertEqual(attempts, [None, None])
                status = self.replay.model.rendered_states[-1]["本群资料查询"]
                self.assertIn("没连上", status)
                self.assertNotIn("时间预算", status)

    def test_upstream_failure_is_not_retried_forever(self):
        requests = []

        def fail(request, timeout):
            if CURRENT.get().stage == "查群聊资料":
                requests.append(HTTP_CANCEL.get())
                raise HTTPError(request.full_url, 502, "upstream", {}, None)
            return self.reply(request, timeout)

        with patch.object(llm, "urlopen", fail):
            self.replay.say(DEEP)
        self.assertEqual(len(requests), 1)
        self.assertTrue(requests[0].is_set())
        self.assertNotIn("林场项目", "".join(self.replay.answers()))

    def test_slow_json_can_repair_once_without_spending_reserved_answer_calls(self):
        budget = ReplyBudget(0, clock=lambda: 0)
        until = budget.local_research(deep=True)
        token = CURRENT.set(budget)
        self.addCleanup(CURRENT.reset, token)
        results = iter(["bad", '{"fixed":true}', "{}", "{}", "{}"])
        events = []

        def malformed(request, timeout):
            self.assertIsNone(timeout)
            events.append(HTTP_CANCEL.get())
            return io.BytesIO(json.dumps({"choices": [{"message": {"content": next(results)}}]}).encode())

        with (budget.work("查群聊资料", until, reserve_llm=2, research=True),
              patch.object(llm, "urlopen", malformed),
              patch.object(llm, "time") as clock):
            clock.monotonic.side_effect = iter([0, 360] + [720] * 50)
            self.assertEqual(self.client.complete_json("系统", "请求"), {"fixed": True})
            for _ in range(3):
                self.client.complete_json("系统", "请求")
            with self.assertRaises(ReplyCallLimit):
                self.client.complete_json("系统", "请求")
        self.assertEqual(len(events), 5)
        self.assertTrue(all(event.is_set() for event in events))
        self.assertIsNone(HTTP_CANCEL.get())
