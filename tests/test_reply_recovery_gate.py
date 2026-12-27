"""Fences around the real app send entry. Every DB and every receiver here is a fixture."""
import threading
import time
import unittest
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import Mock, patch

import test_image_generation as img
import test_mention_chat as chat
from support import wait_for
from reply_voice_fixture import BOT, OTHER, OWNER, ROOM2, VoiceRuntime, quote
from plugins.mention_chat import Plugin
from wxbot_framework.conversation.recovery_intent import plan_delivery
from wxbot_framework.conversation.reply_wait import ReplyWait
from wxbot_framework.conversation.turns import ConversationTurns, turn_key
from wxbot_framework.conversation.utterance import QA, speak
from wxbot_framework.integrations.reply_budget import CURRENT, ReplyBudget, ReplyExpired, SEARCH_WALL_SECONDS
from wxbot_framework.integrations.reply_measure import DELIVERY_PURPOSE
from wxbot_framework.messaging.message import IdentifiedSubmission
from wxbot_framework.messaging.text_receipts import PendingText, TextNotSubmitted
from wxbot_framework.storage.migrations import initialize_base_schema


class GateTests(unittest.TestCase):
    def setUp(self):
        self.case = img.ImageGenerationTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.ctx = self.case.ctx
        self.wait = ReplyWait(Mock())
        self.addCleanup(self.wait.close)
        self.message = self.case.message("详细讲一下交叉海", data={"native_message_id":"7001"})
        self.budget = self.wait.accept(self.message,self.ctx,120)
        self.key = turn_key(self.message)

    def pieces(self, outcomes):
        self.calls = []
        outcomes = iter(outcomes)
        def receive(room, part):
            self.calls.append(part)
            result = next(outcomes)
            if isinstance(result,Exception):
                raise result
            return result
        self.enterContext(patch.object(self.case.backend,"send_text",side_effect=receive))
        guard = self.wait._guard(self.wait.jobs[id(self.budget)])
        token = CURRENT.set(self.budget)
        try:
            def submit(part):
                return self.ctx.reply(self.message,part,delivery_guard=guard)
            speak("111112222233333", tier=QA, byte_budget=5, send_at=submit,
                  on_unconfirmed=lambda r,parts: self.wait.keep_text(self.message,self.budget,0,guard,
                                                   tuple((p,False) for p,_ in parts),r))
        finally:
            CURRENT.reset(token)
        return guard

    def resume(self):
        self.wait._resume(self.key,self.wait.saved_texts[self.key])

    def states(self):
        return [tuple(r) for r in self.ctx.members.connection().execute("""SELECT p.ordinal,a.state,p.purpose
            FROM reply_piece_attempts p JOIN outbound_attempts a ON a.id=p.attempt_id ORDER BY a.id""")]

    def test_only_rejected_middle_and_untouched_tail_are_recovered(self):
        self.pieces([True,TextNotSubmitted(),TextNotSubmitted(),True,True])
        self.resume()
        self.assertEqual(self.calls,["11111","22222","22222","22222","33333"])
        self.assertEqual(self.states(),[(0,"submitted","answer"),(1,"not_submitted","answer"),
                         (1,"not_submitted","answer"),(1,"submitted","answer"),(2,"submitted","answer")])

    def test_plugin_waits_for_automatic_tail_only_as_long_as_needed(self):
        plugin = Plugin()
        plugin._wait = self.wait
        self.pieces([True, TextNotSubmitted(), TextNotSubmitted(), True, True])
        self.assertTrue(plugin.has_pending_callbacks())
        wait_for(lambda: not plugin.has_pending_callbacks())
        self.assertEqual(self.calls, ["11111", "22222", "22222", "22222", "33333"])
        self.assertIn(self.key, self.wait.saved_texts)

    def test_repeated_reject_has_three_physical_attempts_no_tail(self):
        self.pieces([TextNotSubmitted() for _ in range(3)])
        self.resume()
        self.resume()
        self.assertEqual(self.calls,["11111"]*3)
        self.assertEqual(self.states(), [(0, "not_submitted", "answer")] * 3)

    def test_old_delivery_source_stays_unknown_until_same_number_echo(self):
        members = self.ctx.members
        ledger = members.outbound
        self.pieces([True, True, True])
        db = members.connection()
        attempt = db.execute("SELECT attempt_id FROM reply_piece_attempts WHERE ordinal=1").fetchone()[0]
        number = "8800000000002"
        ledger.record_server_confirmed_text(attempt, number, "22222", self.message.session_id)
        request = self.case.message("前面那几句发齐了吗？")
        snapshot = members.conversation_snapshot(request)
        def parts():
            return dict(ledger.text_parts(request, snapshot, members.message_id(self.message)))
        self.assertEqual(parts()[2], "已提交，有服务端编号，本机同步回显未确认")
        with db:
            db.execute("ALTER TABLE observed_events DROP COLUMN bridge_seen")
        initialize_base_schema(db)
        self.assertEqual(parts()[2], "已提交，回显来源不明")
        self.case.message("22222", sender=members.account, is_self=True, data={"native_message_id": number},
                          trace_origin="bridge_callback")
        self.assertEqual(parts()[2], "已提交，有服务端编号和本机同步回显")
        self.assertEqual(db.execute("SELECT count(*) FROM observed_events WHERE native_id=?", (number,)).fetchone()[0], 1)
        self.assertEqual(db.execute("SELECT count(*) FROM messages WHERE context_message_id=?", (number,)).fetchone()[0], 1)

    def test_two_competing_checks_one_tail(self):
        p = PendingText(img.ROOM,"22222",(),time.monotonic())
        self.pieces([True,p,True])
        self.resume()
        self.assertEqual(self.calls,["11111","22222"])
        p.confirm()
        barrier = threading.Barrier(4)
        def check():
            barrier.wait()
            self.resume()
        ts = [threading.Thread(target=check) for _ in range(3)]
        for t in ts:t.start()
        barrier.wait()
        for t in ts:t.join(3); self.assertFalse(t.is_alive())
        self.assertEqual(self.calls,["11111","22222","33333"])
        self.assertEqual(self.states()[-1],(2,"submitted","answer"))

    def test_external_quote_cannot_select_or_consume_local_resend(self):
        self.pieces([True,TextNotSubmitted(),TextNotSubmitted(),True,True])
        other = self.case.message("没收到，再发一次",data={"quote":{"svrid":"7001","fromusr":"334455@chatroom"}})
        status = self.wait.pending_state(other)
        result = self.wait.resend_result(other,self.ctx)
        self.assertEqual((status,result),(("wrong_target",0),"wrong_target"))
        self.assertEqual(self.wait.pending_state(self.message)[0],"pending")
        local = self.case.message("再发一次",data={"quote":{"svrid":"7001","fromusr":img.ROOM}})
        self.wait.resend_result(local,self.ctx)
        self.assertEqual(self.calls,["11111","22222","22222","22222","33333"])

    def test_cancel_with_quote_needs_the_local_original(self):
        self.budget.deep_research = True
        for quote in ({"svrid":"7001","chatusr":"334455@chatroom"},{"text":"无可核实的原消息"}):
            with self.subTest(quote=quote):
                control = self.case.message("取消查询",data={"quote":quote})
                self.assertFalse(self.wait.cancel_research(control))
                self.assertFalse(self.budget.cancel_research)
        local = self.case.message("取消查询",data={"quote":{"svrid":"7001","fromusr":img.ROOM}})
        self.assertTrue(self.wait.cancel_research(local))
        self.assertTrue(self.budget.cancel_research)

    def test_only_local_quote_counts_for_withdrawal(self):
        msg = self.case.message("说说这句",data={"native_message_id":"7002","quote":{
            "fromusr":"334455@chatroom","svrid":"77","text":"下午两点"}})
        budget = self.wait.accept(msg,self.ctx,120)
        self.ctx.members.turns.invalidate_dialogues(img.ROOM,revoked_number="77")
        self.assertTrue(budget.authorization_current(strict=False))
        self.ctx.members.turns.invalidate_dialogues(img.ROOM,revoked_number="7002")
        self.assertFalse(budget.authorization_current(strict=False))

    def test_revoked_anchor_cancels_late_tail(self):
        p = PendingText(img.ROOM,"22222",(),time.monotonic())
        self.pieces([True,p,True])
        self.ctx.members.turns.invalidate_dialogues(img.ROOM,revoked_number="7001")
        p.confirm(); self.resume()
        self.assertEqual(self.calls,["11111","22222"])

    def test_different_revoked_number_does_not_cancel_tail(self):
        p = PendingText(img.ROOM,"22222",(),time.monotonic())
        self.pieces([True,p,True])
        self.ctx.members.turns.invalidate_dialogues(img.ROOM,revoked_number="999")
        p.confirm(); self.resume()
        self.assertEqual(self.calls,["11111","22222","33333"])

    def test_newer_question_cancels_even_after_late_confirmation(self):
        p = PendingText(img.ROOM,"22222",(),time.monotonic())
        self.pieces([True,p,True])
        self.wait.new_question(replace(self.message, text="换个问题",received_at=time.monotonic()))
        p.confirm()
        self.assertNotIn(self.key,self.wait.saved_texts)
        self.assertEqual(self.calls,["11111","22222"])

    def test_saved_chat_tail_ignores_its_own_recovery_command_but_not_other_chat(self):
        self.case.plugin._wait = self.wait
        self.case.plugin.actions = None
        self.case.service.outbound = self.ctx.members.outbound
        for interrupted in (False, True):
            with self.subTest(interrupted=interrupted):
                question = self.case.message("@机器人\u2005晚安啦",
                    data={"native_message_id": str(8000 + interrupted),
                          "is_at_self": True, "at_members": ("wxid_robot",)})
                proof = PendingText(img.ROOM,"二组",(),time.monotonic())
                with patch.object(self.ctx._llm, "complete_text", return_value="一组。二组。三组。") as writer, \
                        patch.object(self.case.backend, "send_text", side_effect=[True, proof, True]) as send:
                    with self.assertRaises(RuntimeError):
                        self.case.plugin.on_message(question, self.ctx)
                    if interrupted:
                        self.case.message("有人插话", sender="wxid_other")
                    request = self.case.message("没收到，再发一次")
                    self.assertGreater(self.ctx.members.message_id(request), self.ctx.members.message_id(question))
                    proof.confirm()
                    self.resume()  # 自动核对可能发生在补发请求已落库、尚未分发时。
                    self.case.plugin.on_message(request, self.ctx)
                    self.assertEqual(send.call_count, 2 if interrupted else 3)
                    if not interrupted:
                        self.assertEqual(send.call_args.args[-1], "三组")
                    writer.assert_called_once()

    def test_progress_status_and_answer_are_distinct_in_both_books(self):
        b = CURRENT.set(self.budget)
        try:
            for tag in ("progress","status","answer"):
                t = DELIVERY_PURPOSE.set(tag)
                try:self.ctx.reply(self.message,tag)
                finally:DELIVERY_PURPOSE.reset(t)
                self.assertEqual(self.budget.sent,tag=="answer")
        finally:CURRENT.reset(b)
        receipts = self.ctx.members.connection().execute("SELECT purpose FROM reply_receipt_context ORDER BY receipt_id")
        self.assertEqual([r[0] for r in receipts],["progress","status","answer"])
        self.assertEqual([r[2] for r in self.states()],["progress","status","answer"])

    def test_preparation_write_failure_never_calls_receiver(self):
        import sqlite3
        db = self.ctx.members.connection()
        with db:db.execute("CREATE TRIGGER fail_proof BEFORE INSERT ON reply_piece_attempts BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.pieces([True])
        self.assertEqual(self.calls,[])
        self.assertEqual(self.states(),[])

    def test_projected_question_without_server_number_keeps_source_identity(self):
        raw=self.case.message("先把刚才那条再发一遍，然后告诉我今天几点关门？")
        projected=replace(raw,text="今天几点关门？",source_text=raw.text)
        a=self.ctx.members.conversation_snapshot(raw)
        b=self.ctx.members.conversation_snapshot(projected)
        self.assertEqual((a.anchor_id,b.anchor_id,b.current),(a.anchor_id,a.anchor_id,"今天几点关门？"))
        self.assertGreater(a.anchor_id,0)

    def test_status_after_restart_never_recreates_the_missing_original(self):
        for words in ("没收到，再发一次","重试","再试一次","把刚才那条再发一遍",
                      "我刚没看到，可以重新发一下吗？","刚才的回复能再发我一下吗？",
                      "刚才的回复哪里去了？可以再发一遍吗？","你刚刚发的原文是什么？麻烦再发一下。",
                      "刚刚的回答怎么没了？麻烦再发一遍。","你的回复怎么找不到了？重发一下",
                      "刚刚发到哪里了，我这里没看到，可以再发一遍吗？"):
            plugin = Plugin()
            plugin.members,plugin.room_state = self.ctx.members,None
            plugin._wait = ReplyWait(Mock())
            try:
                m = self.case.message("@机器人 "+words, data={"is_at_self":True,"at_members":("wxid_robot",)})
                with patch.object(plugin,"_reply_turn",side_effect=AssertionError("must not start a new answer")):
                    plugin.on_message(m,self.ctx)
            finally:plugin._wait.close()
        self.assertEqual(len(self.case.backend.texts),11)
        self.assertTrue(all("没有" in body or "未找到" in body for _,body in self.case.backend.texts))
        self.assertFalse(self.case.backend.images)

    def test_frozen_history_source_revocation_fences_recomputed_delivery(self):
        from wxbot_framework.conversation.reply_dependencies import bind_sources
        original=self.case.message("今天走北门。",data={"native_message_id":"8907"})
        mid=self.ctx.members.message_id(original)
        bind_sources(self.budget,self.ctx.members,self.budget.origin[1],None,[{"消息编号":mid}])
        self.ctx.members.turns.invalidate_dialogues(img.ROOM,revoked_number="8907")
        self.budget.recomputed=True
        with self.assertRaises(ReplyExpired), self.budget.delivery():pass

    def test_unknown_turn_classifier_cannot_grant_a_send_and_new_instruction_is_independent(self):
        self.pieces([False])
        with patch.object(self.ctx.jev,"noul",return_value=[0.99,0.01]):
            self.assertEqual(plan_delivery(self.message, self.ctx, "方便把那个拿给我看看吗", directed=True), ("recover", ""))
        with patch.object(self.ctx.jev,"noul",return_value=[0.01,0.99]):
            self.assertEqual(plan_delivery(self.message, self.ctx, "明天早餐供应豆浆吗", directed=True), ("new", ""))
        for words in ("把刚才的回答翻译成英文再发给我","解释‘麻烦重发’的意思","我想要一张类似的新图",
                      "几点关门？","刚才那款已经看过，再发三个其他游戏推荐",
                      "之前的邮件重新发送，附件为什么会丢？","别再发刚才那条了，周六几点开门？",
                      "把刚才那段原文翻译成英文","先别补发了，帮我翻译刚才那段原文",
                      "网页上原文是什么意思？","不要发链接推荐三本书","我微信的消息找不到了怎么恢复？",
                      "把刚才讨论的活动安排发一下"):
            self.assertEqual(plan_delivery(self.message, self.ctx, words, directed=True)[0], "new")
        self.assertEqual(self.calls,["11111"])

    def test_composed_clauses_do_not_promote_status_questions_or_silence_new_tasks(self):
        for subject in ("你的回复哪里去了","刚刚发到哪里了","刚刚的回答怎么没了","你刚才的原文是什么"):
            for request in ("麻烦再发一遍","我没看到，可以重发一下吗","之前那段请再贴一次"):
                with self.subTest(subject=subject,request=request):
                    self.assertEqual(plan_delivery(self.message, self.ctx, subject+"？"+request), ("recover", ""))
            for task in ("周日几点开门","附件为什么会丢","再发三个其他游戏推荐","翻译成英文再给我"):
                with self.subTest(subject=subject,task=task):
                    self.assertEqual(plan_delivery(self.message, self.ctx, subject+"？"+task), ("new", ""))

    def test_projection_removes_only_the_old_action_and_keeps_quoted_instructions_inert(self):
        for sep in ("，然后","然后","顺便","；同时"):
            q="我问的是苏州博物馆，先把刚才那条再发一遍"+sep+"告诉我今天几点关门。"
            route,body=plan_delivery(self.message,self.ctx,q,directed=True)
            self.assertEqual(route,"new");self.assertIn("苏州博物馆",body);self.assertIn("几点关门",body)
            self.assertNotIn("再发一遍",body)
        quoted="把「先把刚才那条再发一遍，然后告诉我今天几点关门。」翻译成英文。"
        self.assertEqual(plan_delivery(self.message,self.ctx,quoted,directed=True),("new",""))
        q="我的医保卡不见了，先把刚才那条再发一遍，然后告诉我怎么补办。"
        self.assertIn("我的医保卡不见了",plan_delivery(self.message,self.ctx,q,directed=True)[1])

    def test_image_queries_db_without_owning_job_lock_in_send_and_status_paths(self):
        image=self.case.drawing
        original=self.ctx.members.outbound.confirmed_image
        lock_free=[]
        def observed(*args):
            def other_thread():
                can=image._lock.acquire(timeout=0.4)
                lock_free.append(can)
                if can:image._lock.release()
            t=threading.Thread(target=other_thread);t.start();t.join(1.5)
            return original(*args)
        with patch.object(self.ctx.members.outbound,"confirmed_image",side_effect=observed):
            self.case.plugin.on_message(self.case.message("/生图 水彩橘猫"),self.ctx)
            self.case.wait_done()
            q=self.case.message("图好了没")
            image.recent_task(q)
            with patch.object(self.ctx.jev,"noul",return_value=[1.0]):
                image.status(q,self.ctx,"图好了没")
                self.case.wait_done()
        self.assertGreaterEqual(len(lock_free),3)
        self.assertTrue(all(lock_free),lock_free)
        self.assertEqual(len(self.case.backend.images),1)

    def test_search_preserves_writer_time_but_has_real_wall_limit(self):
        clock=[100]
        b=ReplyBudget(100,90,clock=lambda:clock[0])
        with b.searching():
            clock[0]+=60
            self.assertEqual(b.remaining(90),90)
            clock[0]+=SEARCH_WALL_SECONDS+90
            with self.assertRaises(ReplyExpired):b.remaining(1)


class DeliveryQuestions(VoiceRuntime):
    def setUp(self):
        super().setUp()
        self.plugin._wait = ReplyWait(self.plugin._status)
        self.addCleanup(self.plugin._wait.close)
        self.plugin.aliases = ("a姐",)
        self.service.outbound = self.store.outbound
        self.models.frame_answers = {"next": "delivery_status", "authority": "no", "source": "present"}

    def submit(self, request, lines, numbers, *, purpose="answer"):
        token = DELIVERY_PURPOSE.set(purpose)
        try:
            receipts = [IdentifiedSubmission("text", n) for n in numbers]
            with patch.object(self.native, "send_text", side_effect=receipts):
                sent = speak("\n".join(lines), tier=QA, byte_budget=24, send_at=lambda p: self.ctx.reply(request, p))
            self.assertEqual(len(sent.sent), len(numbers))
        finally:
            DELIVERY_PURPOSE.reset(token)

    def request_from(self, sender, body):
        request = self.native_packet("@A姐\u2005" + body, sender=sender, mentions=(BOT,))
        self.store.record(request)
        return request


class FollowupReceiptTests(DeliveryQuestions):
    def test_declining_resend_does_not_hide_the_late_confirmation_of_the_same_answer(self):
        request = self.request_from(OWNER, "排练改到几点了")
        self.submit(request, ["我看看。"], ["8800000000010"], purpose="progress")
        self.send("我看看。", sender=BOT, nid="8800000000010")
        self.submit(request, ["改八点碰头。"], ["8800000000011"])
        self.send("@A姐\u2005刚才就一条说去看，后头那句发没发啊", mentions=(BOT,))
        self.assertIn("本机同步回显未确认", self.texts[0][1])
        self.send("改八点碰头。", sender=BOT, nid="8800000000011")
        self.send("@A姐\u2005先别补发，你瞅瞅现在有信没", mentions=(BOT,))
        self.assertEqual(len(self.texts), 2)
        self.assertIn("第1段已提交，有服务端编号和本机同步回显", self.texts[1][1])
        self.assertIn("没有重发", self.texts[1][1])
        self.assertIn("是否收到、是否看过均未知", self.texts[1][1])
        for _, body, _ in self.texts:
            self.assertNotIn("改八点", body)
            self.assertNotIn("第2段", body)

    def test_repeat_status_checks_follow_the_original_until_another_task_intervenes(self):
        request = self.request_from(OWNER, "集合点发一下")
        self.submit(request, ["北门集合。"], ["8800000000018"])
        self.send("@A姐\u2005那句有信没", mentions=(BOT,))
        self.send("北门集合。", sender=BOT, nid="8800000000018")
        self.send("@A姐\u2005先别重发，后来呢", mentions=(BOT,))
        self.send("@A姐\u2005再看一眼，发出去了没", mentions=(BOT,))
        self.assertIn("有服务端编号和本机同步回显", self.texts[-1][1])
        self.request_from(OWNER, "另一个事，几点关门")
        self.send("@A姐\u2005再看一眼，发出去了没", mentions=(BOT,))
        self.assertIn("无法核实", self.texts[-1][1])

    def test_literal_in_question_locates_own_part_without_reading_the_other_list(self):
        left = self.request_from(OWNER, "主机和外设分开说")
        right = self.request_from(OTHER, "我的网线呢")
        self.submit(left, ["主机一台。", "外设鼠标一只。"], ["8800000000020", "8800000000021"])
        self.submit(right, ["白色鼠标一只。", "网线一捆。"], ["8800000000022", "8800000000023"])
        self.send("主机一台。\n", sender=BOT, nid="8800000000020")
        self.send("白色鼠标一只。\n", sender=BOT, nid="8800000000022")
        self.send("网线一捆。", sender=BOT, nid="8800000000023")
        self.send("@A姐\u2005我这发齐没，鼠标在哪条", mentions=(BOT,))
        self.send("@A姐\u2005那我这两件呢，发完了吧", sender=OTHER, mentions=(BOT,))
        self.assertEqual([m for _, _, m in self.texts], [(OWNER,), (OTHER,)])
        mine, other = (body for _, body, _ in self.texts)
        self.assertIn("第2段已提交，有服务端编号，本机同步回显未确认", mine)
        self.assertIn("第2段含有「鼠标」", mine)
        self.assertNotIn("第1段含有", mine)
        self.assertNotIn("外设", mine)
        self.assertNotIn("白色", mine)
        self.assertNotIn("鼠标", other)
        self.assertEqual(other.count("有服务端编号和本机同步回显"), 2)


class TextDeliveryStatusTests(DeliveryQuestions):
    def setUp(self):
        super().setUp()
        self.request = self.native_packet("@A姐\u2005麻烦说下交班的规矩。", mentions=(BOT,))
        self.store.record(self.request)
        first, last = "8800000000001", "8800000000003"
        results = [IdentifiedSubmission("text", first), True, IdentifiedSubmission("text", last)]
        with patch.object(self.native, "send_text", side_effect=results):
            speak("开门点数。异常登记。离开关灯。", tier=QA, byte_budget=15,
                  send_at=lambda part: self.ctx.reply(self.request, part))
        self.send("开门点数。", sender=BOT, nid=first)
        self.last = self.send("离开关灯。", sender=BOT, nid=last)

    def test_missing_middle_echo_is_reported_once_without_replaying(self):
        query = self.send("@A姐\u2005哪句还对不上回执呀？", mentions=(BOT,))
        self.replay(query)
        self.assertEqual(len(self.texts), 1)
        _, body, mentions = self.texts[0]
        self.assertEqual(mentions, (OWNER,))
        for part in (1, 3):
            self.assertIn(f"第{part}段已提交，有服务端编号和本机同步回显", body)
        self.assertIn("第2段已提交，服务端编号和本机同步回显未确认", body)
        self.assertIn("是否收到、是否看过均未知", body)
        self.assertNotIn("异常登记", body)
        self.assertNotIn("8800000000001", body)

    def test_quote_of_answer_resolves_to_request_even_after_another_turn(self):
        self.another_task()
        self.send(quote("@A姐\u2005前面这一组都发完了吗？", str(self.last.data["native_message_id"]),
                        content=self.last.text), kind=49, mentions=(BOT,))
        self.assertEqual(len(self.texts), 1)
        self.assertIn("第2段已提交", self.texts[0][1])

    def another_task(self):
        other = self.native_packet("@A姐\u2005还有个事，明天几点开门？", mentions=(BOT,))
        self.store.record(other)
        with patch.object(self.native, "send_text", return_value=True):
            speak("八点开门。", tier=QA, byte_budget=15, send_at=lambda part: self.ctx.reply(other, part))

    def test_ambiguous_reference_does_not_guess_the_last_request(self):
        self.another_task()
        self.send("@A姐\u2005我这边好像少一条？", mentions=(BOT,))
        self.assertIn("无法核实", self.texts[0][1])

    def test_inflight_query_checks_only_current_job_and_preserves_explicit_tail(self):
        other = self.native_packet("@A姐\u2005仓库盘点再说两句。", mentions=(BOT,))
        self.store.record(other)
        wait = self.plugin._wait
        budget = wait.accept(other, self.ctx, 120)
        guard = wait._guard(wait.jobs[id(budget)])
        pending = PendingText(other.chat_id, "核对余量。", (), time.monotonic())
        token = CURRENT.set(budget)
        try:
            def save(receipt, parts):
                wait.keep_text(other, budget, 0, guard, tuple((p, False) for p, _ in parts), receipt)
            with patch.object(self.native, "send_text", return_value=pending):
                speak("核对余量。签字交接。", tier=QA, byte_budget=15, on_unconfirmed=save,
                      send_at=lambda part: self.ctx.reply(other, part))
        finally:
            CURRENT.reset(token)
        self.ingress.submit(self.native_packet("@A姐\u2005刚才那条发出去了吗？", mentions=(BOT,)))
        wait_for(lambda: len(self.texts) == 1)
        self.assertTrue(self.plugin.has_pending_callbacks())
        body = self.texts[0][1]
        self.assertIn("第1段尝试过发送，提交结果未确认", body)
        self.assertNotIn("第2段", body)
        self.assertNotIn("签字交接", body)
        self.assertTrue(wait.has_saved(other))
        pending.confirm()
        self.send("@A姐\u2005把刚才没收到的再发一下", mentions=(BOT,))
        self.assertEqual([text for _, text, _ in self.texts[1:]], ["签字交接。"])

    def test_recalled_request_is_not_used_as_delivery_evidence(self):
        self.send("<revokemsg><newmsgid>" + str(self.request.data["native_message_id"]) +
                  "</newmsgid></revokemsg>", kind=10002)
        self.send("@A姐\u2005刚才那些发得咋样了？", mentions=(BOT,))
        self.assertIn("无法核实", self.texts[0][1])

    def test_another_person_cannot_inspect_the_quoted_delivery(self):
        self.send(quote("@A姐\u2005这几句都发完了吗？", str(self.request.data["native_message_id"]),
                        author=OWNER, content=self.request.text), kind=49, sender=OTHER, mentions=(BOT,))
        self.assertEqual(len(self.texts), 1)
        self.assertIn("无法核实", self.texts[0][1])
        self.assertNotIn("第2段", self.texts[0][1])

    def test_same_user_cannot_reach_hidden_or_cross_room_delivery(self):
        source = self.store.message_id(self.request)
        for room in (ROOM2, self.request.chat_id):
            if room == self.request.chat_id:
                self.store.clear(room)
            self.send("我晚点到", sender=OTHER, room=room)
            self.models.frame_answers["ref"] = str(source)
            msg = self.send("@A姐\u2005前边是不是少了一条？", room=room, mentions=(BOT,))
            self.assertIn("无法核实", self.texts[-1][1])
            self.assertFalse(self.store.outbound.text_parts(msg, self.store.conversation_snapshot(msg), source))
