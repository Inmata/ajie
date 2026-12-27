"""Isolated MessageIngress replays. Observe decisions, never authorize a second action to diagnose one."""
import json
import tempfile
import unittest

import test_history_research as history
import test_web_search_contract as web
from wxbot_framework import diagnostics as diag
from wxbot_framework.diagnostics.reader import query


class ForegroundTrace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = tmp.name
        self.rec = diag.install(self.path)
        self.addCleanup(diag.uninstall)

    def replay(self, case=web.SearchContracts):
        h = case()
        self.addCleanup(h.doCleanups)
        h.setUp()
        return h

    def events(self):
        self.assertTrue(self.rec.sync(timeout=3))
        events, offset = [], 0
        while True:
            data = query(self.path, limit=200, after=offset)
            self.assertFalse(data["gaps"])
            events.extend(data["rows"])
            if not data["truncated"]:
                break
            self.assertGreater(data["next_after"], offset)
            offset = data["next_after"]
        self.assertTrue(events, "No inspectable evidence after MessageIngress")
        return events

    @staticmethod
    def fields(events, kind):
        return [r["fields"] for r in events if r["kind"] == kind]

    def test_internal_label_rejection_is_visible_but_only_corrected_answer_is_sent(self):
        h = self.replay()
        replies = iter(("刚才我是回 [P1] 的。", "我刚刚说顺嘴了。"))
        h.model.complete_text = lambda *args, **kwargs: next(replies)
        h.say("你咋又提这事了", data={"is_at_self": True})
        self.assertEqual(h.answers(), ["我刚刚说顺嘴了。"])
        rows = self.events()
        refused, = self.fields(rows, "writer.rejection")
        self.assertEqual((refused["reason"], refused["attempt_no"]), ("speaker_label", 1))
        self.assertEqual(len(self.fields(rows, "writer.draft")), 1)

    def test_clearing_history_during_initial_draft_prevents_resending_it_for_rewrite(self):
        h = self.replay()
        writes = []

        def write(system, user, **kwargs):
            writes.append(user)
            if len(writes) == 1:
                h.f.members.clear(web.ROOM)
                return "刚才我是回 [P1] 的。"
            return "我说顺嘴了。"

        h.model.complete_text = write
        h.say("你咋又提这事了", data={"is_at_self": True})
        self.assertEqual(len(writes), 1)
        self.assertIn("你咋又提这事了", writes[0])
        self.assertFalse(h.sent)

    def test_revoking_quoted_message_during_draft_blocks_another_model_request(self):
        h = self.replay()
        writes = []
        quoted = h.say("蓝风筝是我挑的", at=False, sender=web.A)
        number = quoted.data["native_message_id"]

        def write(system, user, **kwargs):
            writes.append(user)
            if len(writes) == 1:
                h.f.members.turns.invalidate_dialogues(web.ROOM, revoked_number=number)
                return "刚才我是回 [P1] 的。"
            return "我说顺嘴了。"

        h.model.complete_text = write
        h.say("你咋又提这事了", data={"is_at_self": True, "quote": {
            "ref_type": "1", "svrid": number, "chatusr": web.A, "fromusr": web.ROOM,
            "content": "蓝风筝是我挑的"}})
        self.assertIn("蓝风筝", writes[0])
        self.assertEqual(len(writes), 1)
        self.assertFalse(h.sent)

    def test_explicit_silence_is_not_a_lost_answer(self):
        h = self.replay()
        h.say("先不用回了", data={"is_at_self": True})
        self.assertFalse(h.sent)
        rows = self.events()
        self.assertEqual(self.fields(rows, "front.address")[0]["action"], "structural")
        self.assertTrue(self.fields(rows, "front.address")[0]["selected"])
        self.assertEqual(self.fields(rows, "front.stop")[0]["reason"], "requested_silence")
        self.assertFalse(self.fields(rows, "writer.begin"))

    def test_plan_rejection_is_not_zero_matched_rows(self):
        h = self.replay(history.HistoryResearch)
        h.responses = ["计划：先查。\n{bad}"]
        h.replay.say(history.SEARCH)
        self.assertFalse(h.writes)
        rows = self.events()
        rejection = next(r for r in rows if r["kind"] == "plan.close" and r["fields"]["reason"] == "parse")
        self.assertEqual(rejection["fields"]["actual"], 0)
        self.assertFalse([r for r in rows if r["kind"] == "plan.call" and r["parent"] == rejection["subject"]])
        self.assertFalse(self.fields(rows, "history.page"))

    def test_multibatch_stats_pages_selection_and_actual_writer_are_different(self):
        h = self.replay(history.HistoryResearch)
        h.seed()
        a, batch = history.action, history.batch
        extra = [a(person=f"成员{i:02}", order="spread", limit=6 if i <= 6 else 4) for i in range(1, 11)]
        h.responses = [batch(a("history_stats", group_by="speaker", ranks=30, speaker="member"),
                             a(order="spread", speaker="member", limit=30), prefix=False), batch(*extra)]
        h.replay.say(history.COMPARE)
        actual, coverage = h.writes[0]
        self.assertEqual([len(b) for b in h.calls[-1]["取材记录"]], [2, 5, 5])
        rows = self.events()
        close = next(r for r in rows if r["kind"] == "plan.close" and r["fields"]["total"] == 10)
        self.assertEqual((close["fields"]["actual"], close["fields"]["batch"]), (10, 2))
        actions = [r for r in rows if r["kind"] == "plan.call" and r["parent"] == close["subject"]]
        self.assertEqual(len({r["subject"] for r in actions}), 10)
        stats = self.fields(rows, "history.stats")[0]
        self.assertEqual(stats["count"], 31)
        self.assertGreater(stats["total"], len(actual))
        self.assertIn(30, [x["returned"] for x in self.fields(rows, "history.page")])
        selected = self.fields(rows, "history.selection")[0]
        self.assertEqual(selected["count"], coverage["本轮已读条数"])
        writer = self.fields(rows, "writer.begin")[0]
        self.assertEqual(writer["count"], len(actual))
        received = self.fields(rows, "writer.message")
        self.assertEqual(len(received), len(actual))
        selected = [f for f in self.fields(rows, "history.chosen") if f["target_ref"]]
        self.assertEqual([(f["target_ref"], f["version_ref"], f["offset"]) for f in received],
                         [(f["target_ref"], f["version_ref"], f["offset"]) for f in selected])
        self.assertEqual(len({r["root"] for r in rows if r["kind"] in
                              ("plan.call", "history.stats", "writer.begin", "reply.accept")}), 1)

    def test_public_projection_and_actual_client_dispatch_not_progress(self):
        h = self.replay()
        h.public_turn("苏州博物馆 本周五 官网开放公告", "夹具公开来源：" + web.OPEN)
        h.model.topics = ((web.OPEN, web.OPEN + "。"),)
        h.say("帮我查一下苏州博物馆本周五开不开。")
        self.assertTrue(h.web.queries)
        h.answer(contains=(web.OPEN,))
        rows = self.events()
        route = next(r for r in rows if r["kind"] == "public.project")
        call = next(r for r in rows if r["kind"] == "public.invoke")
        self.assertEqual(call["parent"], route["subject"])
        self.assertEqual(call["fields"]["target_ref"], diag.ref(f"public:{call['scope']}:{h.web.queries[0]}"))
        self.assertEqual(call["fields"]["target_ref"], route["fields"]["target_ref"])
        self.assertEqual(call["root"], next(r["root"] for r in rows if r["kind"] == "reply.accept"))
        data = json.dumps(rows, ensure_ascii=False)
        for sensitive in ("博物馆", web.OPEN, web.ROOM, web.A, "7803400000"):
            self.assertNotIn(sensitive, data)


    def test_trace01_cancel_one_parallel_lookup_preserves_the_other_and_its_receipt(self):
        from datetime import datetime, timezone
        from threading import Event

        from wxbot_framework.conversation.slow_replies import SlowReplies
        from wxbot_framework.diagnostics.dashboard import SUMMARY_EVENTS, summarize, summary_rows
        from wxbot_framework.diagnostics.reply_flow import build_flow

        h = self.replay()
        slow = h.f.plugin._slow = SlowReplies(h.f.ctx.logger)
        self.addCleanup(slow.close)
        h.model.public_topics = ("甲展馆", "乙展馆")
        h.model.topics = ((web.OPEN, web.OPEN),)
        blocked, release, answered = Event(), Event(), Event()

        def lookup(query):
            if "甲展馆" in query:
                blocked.set()
                release.wait(8)
            return web.OPEN

        h.web.answer = lookup
        h.on_send = lambda _: answered.set() if h.purpose.get() == "answer" else None
        try:
            h.say("查一下甲展馆周五开放的官方公告。", sender="wxid_search_first", wait=False)
            self.assertTrue(blocked.wait(3))
            cancelled, = h.f.plugin.cancellable_tasks()
            h.say("查一下乙展馆周五开放的官方公告。", sender="wxid_search_second", wait=False)
            self.assertTrue(answered.wait(3))
            self.assertTrue(h.f.plugin.cancel_task(cancelled))
        finally:
            release.set()
        h.flush()
        data = self.events()
        roots = {r["root"] for r in data if r["kind"] == "reply.accept"}
        self.assertIn(cancelled, roots)
        completed, = roots - {cancelled}
        tasks = {root: [r for r in data if r["root"] == root] for root in roots}
        flows = {root: build_flow(events, {}, timezone.utc) for root, events in tasks.items()}
        self.assertIn("管理员取消", flows[cancelled]["outcome"])
        self.assertNotIn("正文提交失败", flows[cancelled]["outcome"])
        self.assertIsNone(flows[cancelled]["first_ms"])
        self.assertIsNotNone(flows[completed]["complete_ms"])
        self.assertTrue(any(m["kind"] == "progress" for m in flows[cancelled]["markers"]))
        self.assertEqual(sum(m["kind"] == "first" for m in flows[completed]["markers"]), 1)
        for root, query in zip((cancelled, completed), h.web.queries, strict=True):
            record, = [r for r in tasks[root] if r["kind"] == "public.invoke"]
            self.assertEqual(record["fields"]["target_ref"], diag.ref(f"public:{record['scope']}:{query}"))
            self.assertNotIn(query, json.dumps(flows[root], ensure_ascii=False))
        subset = ((r["occurred_ns"], r["monotonic_ns"], r["root"], r["kind"], r["scope"], r["fields"],
                   r["subject"], r["parent"], r["run"], r["event_id"]) for r in data if r["kind"] in SUMMARY_EVENTS)
        summary = summary_rows(subset, {r["scope"]: web.ROOM for r in data}, {})
        _, recent = summarize(summary, {"group_names": {}}, datetime.now(timezone.utc))
        status = {row["id"]: row["status"] for row in recent}
        self.assertEqual((status[cancelled], status[completed]), ("cancelled", "success"))

    def test_web_veto_overrides_model(self):
        h = self.replay()
        h.public_turn("量子计算比特", "不应启动")
        h.say("不要联网，只解释我这句话在问什么：量子计算稳定实用到多少比特？")
        self.assertFalse(h.web.queries)
        rows = self.events()
        self.assertIn("web_blocked", [r["reason"] for r in self.fields(rows, "front.route")])
        self.assertFalse(self.fields(rows, "public.invoke"))
        self.assertTrue(self.fields(rows, "reply.closed"))


    def test_real_quote_and_later_lookup_do_not_share_an_anchor_by_recency(self):
        h = self.replay()
        h.say("星光手机 A2 多少钱？", data={"is_at_self": True})
        number, _, body, _ = h.sent[0]
        h.say("月亮浏览器 B3 多少钱？")
        self.assertEqual(h.sent[1][2], body)  # Same visible answers; compare true IDs.
        h.public_turn("查一下", "夹具公开来源：公告")
        h.say("查一下", data={"quote": {"svrid": number, "fromusr": web.ROOM, "chatusr": web.BOT,
                                      "ref_type": "1", "text": body}})
        rows = self.events()
        accept = self.fields(rows, "reply.accept")
        quote = self.fields(rows, "front.quote")[0]
        self.assertEqual(quote["role"], "bot")
        self.assertEqual(quote["link_ref"], accept[0]["target_ref"])
        self.assertEqual(self.fields(rows, "front.adopt")[-1]["target_ref"], quote["target_ref"])
        # At this baseline the actual prior_question diverges. Do not "fix"
        # the bot in diagnostics. Verify which of the two it really looked up.
        self.assertEqual(len(h.web.queries), 1)
        looked_up = h.web.queries[0]
        self.assertTrue(("A2" in looked_up) ^ ("B3" in looked_up))
        anchor = self.fields(rows, "public.anchor")[-1]
        self.assertTrue(anchor["selected"])
        index = 0 if "A2" in looked_up else 1
        self.assertEqual(anchor["target_ref"], accept[index]["target_ref"])
        self.assertEqual(self.fields(rows, "public.invoke")[-1]["target_ref"],
                         self.fields(rows, "public.bind")[index]["target_ref"])
        self.assertNotIn("浏览器", json.dumps(rows, ensure_ascii=False))

    def test_injected_projection_drift_is_observed_on_both_sides(self):
        from unittest.mock import patch
        from wxbot_framework.conversation.public_search import PublicTurn
        original = PublicTurn.project

        def drift(turn, value):
            projected = original(turn, value)
            return "B3" if projected else projected

        h = self.replay()
        h.public_turn("星光手机 A2", "夹具公告")
        with patch.object(PublicTurn, "project", drift):
            h.say("请联网搜索星光手机 A2 的最新官网公告。")
        self.assertEqual(h.web.queries, ["B3"])
        rows = self.events()
        call = next(r for r in rows if r["kind"] == "public.invoke")
        decision = next(r for r in rows if r["kind"] == "public.authorized" and r["parent"] == call["parent"])
        projected = next(r for r in rows if r["kind"] == "public.project" and r["subject"] == call["parent"])
        self.assertTrue(decision["fields"]["target_ref"])
        self.assertNotEqual(decision["fields"]["target_ref"], call["fields"]["target_ref"])
        self.assertEqual(projected["fields"]["target_ref"], call["fields"]["target_ref"])
        self.assertEqual(call["fields"]["target_ref"], diag.ref(f"public:{call['scope']}:B3"))
        report = query(self.path, view="trace", root=call["root"], limit=300)
        self.assertFalse(report["truncated"])
        self.assertEqual(report["projections"][0]["comparison"], "authorized_to_project")
        self.assertEqual(report["projections"][0]["boundary"], "local_client_call")
        from wxbot_framework.diagnostics.comparison import projections
        for missing in ("public.authorized", "public.project"):
            subset = [row for row in rows if row["kind"] != missing]
            self.assertEqual(projections(subset)[0]["comparison"], "unknown")
        self.assertFalse(projections([row for row in rows if row["kind"] != "public.invoke"]))

    def test_notice_and_final_writer_timeout_have_distinct_obligations(self):
        from wxbot_framework.integrations.llm import LLMTimeoutError
        h = self.replay(web.WebProgressContracts)
        original = h.h.model.complete_text

        def fail(system, payload, **kwargs):
            if web.OPEN in payload:
                raise LLMTimeoutError("do-not-copy-the-synthetic-provider-token")
            if payload.startswith('{"群友原话"'):
                facts = json.JSONDecoder().raw_decode(payload)[0]["实际状态"]
                if "超时" in facts.get("结果", ""):
                    return "这轮写答复超时了，还没能给你核实结果。"
            return original(system, payload, **kwargs)

        h.h.model.complete_text = fail
        started, progress, _ = h.run_blocked("查一下苏州博物馆本周五开不开？", *h.recorder())
        self.assertTrue(started and progress)
        self.assertEqual([kind for *_, kind in h.h.sent], ["progress", "status"])
        self.assertFalse(h.h.answers())
        self.assertIn("超时", h.h.sent[-1][2])
        rows = self.events()
        self.assertEqual([r["role"] for r in self.fields(rows, "status.handoff")], ["status"])
        self.assertEqual([r["status"] for r in self.fields(rows, "status.end")], ["submitted"])
        self.assertIn("submitted", [r["state"] for r in self.fields(rows, "reply.progress")])
        attempts = [r for r in rows if r["kind"] == "writer.attempt"]
        self.assertEqual([r["fields"]["reason"] for r in attempts], ["initial", "retry"])
        self.assertEqual(attempts[1]["parent"], attempts[0]["subject"])
        self.assertEqual([r["reason"] for r in self.fields(rows, "writer.failed")], ["timeout"] * 2)
        self.assertFalse(self.fields(rows, "reply.closed")[0]["submitted"])
        self.assertEqual(self.fields(rows, "reply.closed")[0]["reason"], "timeout")
        self.assertFalse(self.fields(rows, "writer.part"))
        self.assertNotIn("synthetic-provider-token", json.dumps(rows))

    def test_duplicate_planned_calls_reuse_the_first_result(self):
        h = self.replay(history.HistoryResearch)
        request = history.action(keywords=["林场"])
        h.responses = [history.batch(request, request, finish=True)]
        h.replay.say(history.REVIEW)
        rows = self.events()
        booked = next(r for r in rows if r["kind"] == "plan.close" and r["fields"]["total"] == 2)
        self.assertEqual((booked["fields"]["actual"], booked["fields"]["cached"]), (1, 1))
        first = next(r for r in rows if r["kind"] == "plan.call" and r["parent"] == booked["subject"])
        hit = next(r for r in rows if r["kind"] == "plan.cached" and r["parent"] == booked["subject"])
        self.assertEqual(hit["fields"]["link_ref"], first["subject"])
        self.assertEqual(len(self.fields(rows, "history.read")), 1)


    def test_closed_history_does_not_inherit_caller_in_queue(self):
        from unittest.mock import patch
        from wxbot_framework.conversation.slow_replies import SlowReplies
        h = self.replay()
        slow = h.f.plugin._slow = SlowReplies(h.f.ctx.logger)
        self.addCleanup(slow.close)
        caller, scope = diag.new_ref(), diag.scope_ref("other", "other")
        observed = []
        original = h.model.choices

        def observe(*args, **kwargs):
            observed.append((diag.current_root(), diag.current_scope()))
            return original(*args, **kwargs)

        with patch.object(h.model, "choices", observe), patch.object(h.f.members, "daily_clear", True):
            with diag.bound(caller, scope=scope):
                h.say("今天心情怎么样？")
                self.assertEqual((diag.current_root(), diag.current_scope()), (caller, scope))
        self.assertTrue(observed)
        self.assertEqual(set(observed), {(None, None)})
        rows = self.events()
        self.assertFalse([r for r in rows if r["kind"].startswith(("front.", "writer.", "slow.", "reply."))])

    def test_oversized_material_does_not_serialize_whole_sequence(self):
        from wxbot_framework.conversation import foreground_trace as trace
        with diag.bound(diag.new_ref(), scope=diag.scope_ref("fixture", "room")):
            refs = [{"id": i+1, "text": "Never retained"} for i in range(4096)]
            trace.sources("writer.message", diag.new_ref(), refs)
        rows = self.events()
        bound = self.fields(rows, "front.coverage")[-1]
        self.assertTrue(bound["truncated"])
        self.assertFalse(bound["complete"])
        self.assertEqual(bound["total"], len(refs))
        self.assertEqual(bound["kept"], len(self.fields(rows, "writer.message")))
        self.assertLessEqual(bound["kept"], 128)
        self.assertNotIn("Never retained", json.dumps(rows))

    def test_interruption_does_not_turn_partial_batch_into_zero_calls(self):
        from unittest.mock import patch
        from wxbot_framework.conversation.context_tools import ContextTools
        from wxbot_framework.integrations.llm import LLMTimeoutError
        h = self.replay(history.HistoryResearch)
        original = ContextTools.call
        seen = []

        def stop_at_second(catalog, name, *args, **kwargs):
            # The planner catalog delegates to a separate evidence catalog.
            # Count only the boundary of the first catalog.
            if name == "search_messages" and "order" in kwargs and (not seen or seen[0] is catalog):
                seen.append(catalog)
                if len(seen) == 2:
                    raise LLMTimeoutError("interrupted")
            return original(catalog, name, *args, **kwargs)

        h.responses = [history.batch(history.action(order="latest", limit=2),
                                     history.action(order="earliest", limit=2),
                                     history.action(order="spread", limit=2))]
        with patch.object(ContextTools, "call", stop_at_second):
            h.replay.say(history.SEARCH)
        self.assertEqual(len(seen), 2)
        rows = self.events()
        summary = next(x for x in self.fields(rows, "plan.close") if x["reason"] == "interrupted")
        self.assertFalse(summary["complete"])
        self.assertEqual((summary["total"], summary["actual"], summary["returned"]), (3, 2, 1))
