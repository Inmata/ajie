"""用合成事件核对实际后台收件、提交边界及可回查的匿名节点。"""
from datetime import datetime, timedelta, timezone
from itertools import count
import json
from unittest import TestCase

from wxbot_framework.diagnostics.reply_flow import build_flow
from wxbot_framework.diagnostics.task_evidence import FIRST_EVENTS, Submissions


ZONE = timezone(timedelta(hours=8))
WALL = int(datetime(2026, 12, 1, tzinfo=ZONE).timestamp()) * 10**9
MS = 1_000_000
IDS = count()


def event(ms, kind, *, subject=None, parent=None, run="one", **fields):
    return dict(event_id=f"{next(IDS):032x}", run=run, kind=kind, fields=fields,
                subject=subject, parent=parent, monotonic_ns=ms*MS, occurred_ns=WALL+ms*MS)


def node(flow, row):
    return next(n for n in flow["nodes"] if row["event_id"] in n["events"])


def facts(entry):
    return {f["label"]: f["value"] for f in entry["facts"]}


class FlowTiming(TestCase):
    def test_first_request_and_detail_use_the_same_physical_boundary(self):
        rows = [
            event(10, "ingress.received"),
            event(15, "delivery.request", subject="notice", medium="text", role="progress"),
            event(16, "delivery.attempt", parent="notice", role="progress", status="backend_submit_only", boundary_ns=11*MS),
            event(21, "delivery.request", subject="later", medium="text", role="answer"),
            event(22, "delivery.attempt", parent="later", role="answer", status="server_ack_only", boundary_ns=20*MS),
            event(23, "delivery.request", subject="earlier", medium="text", role="answer"),
            event(24, "delivery.attempt", parent="earlier", role="answer", status="confirmation_pending", boundary_ns=12*MS),
            event(25, "reply.closed", reason="submitted"),
            event(60, "delivery.confirmation", parent="earlier", role="answer", status="backend_submit_only", boundary_ns=17*MS),
            event(65, "delivery.attempt", parent="other", role="answer", status="backend_submit_only", boundary_ns=11*MS, run="two"),
        ]
        rows[8]["occurred_ns"] += 2000*MS
        flow = build_flow(rows, {}, ZONE)
        self.assertEqual((flow["first_ms"], flow["complete_ms"], flow["elapsed_ms"]), (7, 10, 50))
        self.assertEqual([(m["kind"], m["ms"]) for m in flow["markers"]],
                         [("start", 0), ("progress", 1), ("first", 7), ("complete", 10), ("last", 50)])
        self.assertEqual(Submissions([r for r in rows if r["kind"] in FIRST_EVENTS]).first_answer_request(), rows[5]["event_id"])
        self.assertEqual(node(flow, rows[8])["at"], "2026-12-01T00:00:00.017+08:00")
        for medium in ("voice", "image"):
            rows[5]["fields"]["medium"] = medium
            self.assertIsNone(Submissions(rows).first_answer_request())
        self.assertIsNone(Submissions(rows[1:]).first_answer_request())

    def test_missing_first_ack_does_not_promote_an_observed_later_piece(self):
        rows = [
            event(0, "ingress.received"),
            event(3, "writer.part", subject="p0", ordinal=0),
            event(6, "writer.submission", parent="p0", submitted=True),
            event(8, "writer.part", subject="p1", ordinal=1),
            event(19, "delivery.request", subject="b", parent="p1", medium="text", role="answer"),
            event(20, "delivery.attempt", parent="b", status="backend_submit_only", role="answer", boundary_ns=18*MS),
            event(21, "writer.submission", parent="p1", submitted=True),
            event(23, "front.exit", state="ended", reason="complete", count=2),
        ]
        flow = build_flow(rows, {}, ZONE)
        self.assertIsNone(flow["first_ms"])
        self.assertIsNone(flow["complete_ms"])
        self.assertIsNone(Submissions([r for r in rows if r["kind"] in FIRST_EVENTS]).first_answer_request())
        self.assertTrue(any("缺少首答" in warning for warning in flow["warnings"]))
        self.assertTrue(any(m["kind"] == "last" and m["ms"] == 18 for m in flow["markers"]))
        rows[3]["monotonic_ns"] = 18 * MS
        self.assertIsNone(Submissions([rows[0], *rows[3:]]).first_answer_request())
        rows[4]["fields"].update(link_ref="op", index=1)
        self.assertIsNone(Submissions([rows[0], *rows[4:]]).first_answer_request())

    def test_time_gaps_include_late_log_tail_but_overlapping_calls_count_only_once(self):
        rows = [
            event(100, "ingress.received"),
            event(126, "model.attempt", subject="a", status="returned", start_ns=110*MS, duration_ns=15*MS),
            event(130, "model.attempt", subject="b", status="returned", start_ns=115*MS, duration_ns=15*MS),
            event(168, "delivery.request", subject="s", medium="text", role="answer", start_ns=145*MS, duration_ns=20*MS),
            event(178, "delivery.attempt", parent="s", status="backend_submit_only", role="answer", boundary_ns=161*MS),
            event(189, "reply.closed", reason="submitted"),
        ]
        flow = build_flow(rows, {}, ZONE)
        self.assertEqual((flow["first_ms"], flow["elapsed_ms"]), (61, 89))
        self.assertEqual([(g["start_ms"], g["duration_ms"]) for g in flow["gaps"]], [(0, 10), (30, 15), (65, 24)])
        self.assertEqual(sum(g["duration_ms"] for g in flow["gaps"]) + 20 + 20, flow["elapsed_ms"])

    def test_parallel_models_queue_and_gaps_cover_entire_observed_period(self):
        rows = [
            event(10, "ingress.received", mentioned=True),
            event(14, "ingress.decision", reason="plugins"),
            event(20, "plugin.queue", plugin="mention_chat", status="enqueued"),
            event(25, "plugin.callback", plugin="mention_chat", status="started"),
            event(28, "reply.accept", subject="budget"),
            event(30, "plugin.callback", plugin="mention_chat", status="returned"),
            event(40, "slow.job", subject="job", state="queued"),
            event(50, "slow.job", subject="job", state="started"),
            event(60, "model.attempt", subject="a", status="started", model_ref="requested"),
            event(65, "model.attempt", subject="b", status="started"),
            event(80, "model.attempt", subject="a", status="returned", actual_model_ref="actual",
                  input_tokens=0, output_tokens=4, response_ref="private", cache_read_tokens=6),
            event(92, "model.attempt", subject="b", status="returned", start_ns=65*MS, duration_ns=25*MS),
            event(116, "delivery.request", subject="text", role="answer", medium="text", status="returned",
                  start_ns=100*MS, duration_ns=15*MS, delay_ms=600, lock_wait_ns=MS),
            event(117, "delivery.attempt", parent="text", role="answer",
                  status="backend_submit_only", boundary_ns=114*MS),
            event(120, "reply.closed", subject="budget", reason="submitted"),
        ]
        flow = build_flow(rows, {"requested": "请求名称", "actual": "返回名称"}, ZONE)
        self.assertEqual((flow["first_ms"], flow["complete_ms"], flow["elapsed_ms"]), (104, 104, 110))
        self.assertEqual([(g["start_ms"], g["duration_ms"]) for g in flow["gaps"]],
                         [(4, 6), (20, 10), (40, 10), (80, 10), (105, 5)])
        a, b = node(flow, rows[8]), node(flow, rows[9])
        self.assertNotEqual(a["lane"], b["lane"])
        self.assertEqual((a["parents"], b["parents"]), ([], []))
        self.assertEqual((a["duration_ms"], b["duration_ms"]), (20, 25))
        self.assertEqual(a["events"], [r["event_id"] for r in (rows[8], rows[10])])
        self.assertEqual([facts(a)[key] for key in ("请求模型", "返回模型", "输入用量", "缓存读取", "缓存写入")],
                         ["请求名称", "返回名称", "0", "6", "未记录"])
        self.assertNotIn("private", json.dumps(flow))
        self.assertEqual(facts(node(flow, rows[2]))["插件"], "艾特对话")
        self.assertEqual(facts(node(flow, rows[12]))["等待发送锁（毫秒）"], "1")
        self.assertCountEqual([e for n in flow["nodes"] for e in n["events"]], [r["event_id"] for r in rows])

    def test_same_tick_and_very_late_confirmation_are_not_event_log_times(self):
        rows = [
            event(10, "ingress.received"),
            event(11, "delivery.attempt", role="progress", status="backend_submit_only", boundary_ns=10*MS),
            event(14, "delivery.attempt", role="status", status="backend_submit_only", boundary_ns=13*MS),
            event(16, "delivery.attempt", role="repeat", status="backend_submit_only", boundary_ns=15*MS),
            event(30, "delivery.attempt", role="answer", subject="p", status="confirmation_pending",
                  boundary_ns=28*MS),
            event(35, "reply.closed", reason="submitted"),
            event(90, "delivery.confirmation", role="answer", subject="p", status="backend_submit_only",
                  boundary_ns=70*MS),
            event(105, "delivery.server_ack", role="answer", subject="p", status="server_ack_only"),
        ]
        rows[6]["occurred_ns"] += 90_000*MS
        pending = build_flow(rows[:6], {}, ZONE)
        self.assertIsNone(pending["first_ms"])
        self.assertIsNone(pending["complete_ms"])
        self.assertIn("进度", pending["outcome"])
        self.assertIn("待核实", pending["outcome"])
        flow = build_flow(rows, {}, ZONE)
        markers = {m["kind"]: m for m in flow["markers"]}
        self.assertEqual(markers["progress"]["ms"], 0)
        self.assertEqual(markers["first"]["at"], "2026-12-01T00:00:00.070+08:00")
        self.assertEqual((flow["first_ms"], flow["complete_ms"]), (60, 60))
        self.assertIn("1 段", flow["outcome"])
        self.assertNotIn("已送达", json.dumps(flow, ensure_ascii=False))
        self.assertIn(node(flow, rows[4])["id"], node(flow, rows[6])["parents"])

    def test_old_untimed_first_does_not_borrow_later_boundary(self):
        rows = [event(0, "ingress.received"),
                event(6, "delivery.attempt", role="answer", status="backend_submit_only"),
                event(10, "delivery.attempt", role="answer", status="server_ack_only", boundary_ns=9*MS),
                event(11, "front.exit", reason="complete", state="ended", count=2)]
        flow = build_flow(rows, {}, ZONE)
        self.assertIsNone(flow["first_ms"])
        self.assertIsNone(node(flow, rows[1])["start_ms"])
        self.assertEqual(flow["complete_ms"], 9)
        self.assertTrue(any("首答" in w for w in flow["warnings"]))

    def test_missing_ingress_and_run_change_do_not_fabricate_intervals(self):
        rows = [event(2, "ingress.received"), event(3, "model.attempt", subject="m", status="started"),
                event(103, "model.attempt", subject="m", status="returned", run="two"),
                event(110, "delivery.attempt", role="answer", status="server_ack_only",
                      boundary_ns=109*MS, run="two")]
        flow = build_flow(rows, {}, ZONE)
        self.assertIsNone(node(flow, rows[1])["duration_ms"])
        self.assertIsNone(node(flow, rows[2])["start_ms"])
        self.assertIsNone(flow["first_ms"])
        self.assertEqual(flow["elapsed_ms"], 1)
        self.assertTrue(any("跨时钟" in w for w in flow["warnings"]))
        for subset in ([], rows[2:]):
            flow = build_flow(subset, {}, ZONE)
            self.assertEqual(flow["markers"], [])
            self.assertIsNone(flow["elapsed_ms"])
            self.assertIsNone(flow["first_ms"])
            self.assertTrue(flow["warnings"])

    def test_start_only_end_only_zero_and_duration_only(self):
        rows = [event(1, "ingress.received"), event(3, "model.attempt", subject="m", status="started"),
                event(4, "vision.attempt", status="result", duration_ns=MS),
                event(5, "delivery.attempt", role="answer", status="backend_submit_only", boundary_ns=MS),
                event(8, "model.attempt", status="returned", start_ns=7*MS, duration_ns=0)]
        flow = build_flow(rows, {}, ZONE)
        self.assertEqual(flow["first_ms"], 0)
        self.assertIsNone(flow["complete_ms"])
        self.assertEqual(node(flow, rows[1])["status"], "unknown")
        self.assertIsNone(node(flow, rows[2])["start_ms"])
        self.assertEqual(node(flow, rows[2])["duration_ms"], 1)
        self.assertEqual(node(flow, rows[4])["duration_ms"], 0)
        self.assertEqual(flow["gaps"], [dict(start_ms=0, duration_ms=7)])

    def test_callback_return_alone_is_not_a_start_time(self):
        rows = [event(1, "ingress.received"), event(15, "plugin.callback", plugin="echo", status="returned")]
        flow = build_flow(rows, {}, ZONE)
        self.assertIsNone(node(flow, rows[1])["start_ms"])
        self.assertEqual(node(flow, rows[1])["at"], "2026-12-01T00:00:00.015+08:00")
        self.assertEqual(flow["gaps"], [dict(start_ms=0, duration_ms=14)])


class FlowEvidence(TestCase):
    def test_same_piece_retried_with_new_request_closes_once_after_ack(self):
        for linked in (False, True):
            link = {"link_ref": "op", "index": 0} if linked else {}
            rows = [
                event(0, "ingress.received"),
                event(4, "delivery.request", subject="a", role="answer", medium="text", status="returned", **link),
                event(5, "delivery.attempt", parent="a", ordinal=1, role="answer", medium="text", status="not_submitted"),
                event(6, "delivery.attempt", parent="a", ordinal=2, role="answer", medium="text", status="not_submitted"),
                event(7, "reply.saved", revision=0, ordinal=0, count=1, state="not_submitted"),
                event(8, "reply.closed", reason="not_submitted"),
                event(9, "front.exit", count=0, submitted=False, state="failed", reason="unknown"),
                event(900, "reply.recovery", automatic=True, revision=0, ordinal=0, count=1),
                event(910, "reply.tail", revision=0, ordinal=0, offset=0, total=1, confirmed=False, count=1),
                event(950, "delivery.request", subject="b", role="answer", medium="text", status="returned", **link),
                event(970, "delivery.attempt", parent="b", role="answer", medium="text",
                      status="backend_submit_only", boundary_ns=945*MS),
                event(980, "reply.recovered", state="resumed", revision=0),
            ]
            with self.subTest(linked=linked):
                self.assertIsNone(build_flow(rows[:-1], {}, ZONE)["complete_ms"])
                flow = build_flow(rows, {}, ZONE)
                self.assertEqual((flow["first_ms"], flow["complete_ms"]), (945, 945))
                self.assertEqual(Submissions(rows).first_answer_request(), rows[9]["event_id"])
                self.assertEqual(node(flow, rows[2])["status"], "failed")
                self.assertIn("1 段，已见收尾", flow["outcome"])
        rows[9]["fields"]["link_ref"] = "unrelated"
        self.assertIsNone(build_flow(rows, {}, ZONE)["complete_ms"])

    def test_voice_budget_close_is_not_delivery_of_the_unfinished_tail(self):
        rows = [
            event(0, "ingress.received"),
            event(2, "voice.plan", subject="plan", count=3),
            event(10, "delivery.request", subject="v", medium="voice", role="answer"),
            event(12, "delivery.attempt", parent="v", medium="voice", role="answer",
                  status="backend_submit_only", boundary_ns=11*MS),
            event(13, "voice.part", subject="plan", ordinal=0, count=3, status="submitted"),
            event(14, "voice.synthesis", subject="next", parent="plan", ordinal=1),
            event(30, "reply.closed", reason="submitted"),
        ]
        flow = build_flow(rows, {}, ZONE)
        self.assertEqual(flow["first_ms"], 11)
        self.assertIsNone(flow["complete_ms"])
        self.assertIn("其余分段未确认", flow["outcome"])
        rows.extend([
            event(35, "voice.synthesized", subject="next", ready=False),
            event(36, "voice.part", subject="plan", ordinal=1, count=3, status="text_tail"),
            event(37, "writer.remaining", ordinal=1),
            event(39, "writer.part", subject="p", ordinal=1),
            event(42, "delivery.request", subject="t", parent="p", medium="text", role="answer"),
            event(46, "delivery.attempt", parent="t", medium="text", role="answer",
                  status="backend_submit_only", boundary_ns=44*MS),
            event(49, "front.exit", count=2, state="ended", reason="complete"),
        ])
        flow = build_flow(rows, {}, ZONE)
        self.assertEqual((flow["first_ms"], flow["complete_ms"]), (11, 44))
        self.assertIsNone(Submissions(rows).first_answer_request())
        missing = rows[:6] + rows[7:12] + [
            event(46, "delivery.attempt", parent="t", medium="text", role="answer",
                  status="confirmation_pending"),
            event(52, "reply.saved", ordinal=0, count=2, state="pending"),
            event(54, "delivery.confirmation", parent="t", medium="text", role="answer",
                  status="backend_submit_only", boundary_ns=53*MS),
            event(55, "reply.tail", ordinal=0, confirmed=True, offset=1, count=1),
            event(69, "reply.recovered", state="resumed"),
        ]
        self.assertIsNone(build_flow(missing, {}, ZONE)["complete_ms"])
        restored = missing[:-1] + [
            event(61, "delivery.request", subject="last", medium="text", role="answer"),
            event(67, "delivery.attempt", parent="last", medium="text", role="answer",
                  status="backend_submit_only", boundary_ns=66*MS),
            missing[-1],
        ]
        self.assertEqual(build_flow(restored, {}, ZONE)["complete_ms"], 66)

    def test_no_answer_reason_survives_unrelated_plugin_and_queue_shutdown(self):
        rows = [event(0, "ingress.received"), event(1, "reply.accept"),
                event(4, "delivery.attempt", role="progress", status="backend_submit_only", boundary_ns=3*MS),
                event(9, "reply.closed", reason="timeout"), event(11, "plugin.queue", plugin="memory_learning", status="inactive")]
        flow = build_flow(rows, {}, ZONE)
        self.assertIn("超时", flow["outcome"])
        self.assertNotIn("未启用", flow["outcome"])
        self.assertIsNone(flow["first_ms"])
        with_failure = [rows[0], rows[1], rows[-1], event(12, "writer.failed", reason="timeout")]
        self.assertIn("超时", build_flow(with_failure, {}, ZONE)["outcome"])
        queued = [rows[0], event(2, "slow.job", subject="j", state="queued", phase="following"),
                  event(14, "slow.job", subject="j", state="unconsumed", phase="following")]
        stopped = build_flow(queued, {}, ZONE)
        self.assertEqual(node(stopped, queued[1])["duration_ms"], 12)
        self.assertEqual(node(stopped, queued[1])["status"], "cancelled")
        self.assertIn("未执行", stopped["outcome"])

    def test_scores_before_decision_and_rewrite_link_to_the_right_source(self):
        rows = [event(0, "ingress.received"),
                event(2, "front.vote", parent="d", phase="next", choice="silent", score=0.12, total=2),
                event(2, "front.vote", parent="d", phase="next", choice="text", score=0.88, total=2),
                event(3, "front.history_vote", parent="d", threshold=.55, score=.6, selected=True),
                event(4, "front.decision", subject="d", action="text"),
                event(5, "writer.attempt", subject="draft", reason="initial"),
                event(6, "writer.begin", subject="draft"),
                event(8, "writer.failed", parent="draft", reason="timeout"),
                event(10, "writer.attempt", subject="new", parent="draft", reason="retry"),
                event(11, "writer.delivery_plan", parent="new"),
                event(12, "writer.remaining", chars=12)]
        flow = build_flow(rows, {}, ZONE)
        vote = node(flow, rows[1])
        self.assertIs(vote, node(flow, rows[2]))
        self.assertEqual(set(facts(vote).values()), {"0.12", "0.88", "2"})
        self.assertIn(vote["id"], node(flow, rows[4])["parents"])
        self.assertEqual(facts(node(flow, rows[3]))["阈值"], "0.55")
        self.assertEqual(node(flow, rows[6])["status"], "failed")
        self.assertIn(node(flow, rows[7])["id"], node(flow, rows[8])["parents"])
        self.assertEqual(facts(node(flow, rows[8]))["重试"], "是")
        self.assertEqual(node(flow, rows[9])["title"], "投递前整理")
        self.assertEqual(facts(node(flow, rows[10]))["字数"], "12")

    def test_nested_tools_cache_and_image_attempts_with_shared_job(self):
        rows = [event(0, "ingress.received"), event(1, "plan.begin", subject="p"),
                event(2, "plan.call", subject="tool", parent="p", tool="search_public"),
                event(3, "public.project", parent="tool", subject="web", allowed=True),
                event(4, "public.invoke", parent="web", subject="invoke"),
                event(9, "public.close", subject="web", state="empty"),
                event(10, "plan.result", parent="tool", state="returned"),
                event(11, "plan.cached", tool="search_public", cached=True, link_ref="tool", edge="consumes"),
                event(12, "image.submit", subject="job", link_ref="op1", attempt=1),
                event(13, "image.read", subject="job", link_ref="op2", attempt=2),
                event(14, "image.result", subject="job", link_ref="op2", status="obtained"),
                event(16, "image.attempt_error", subject="job", link_ref="op1", fallback=True),
                event(20, "voice.synthesis", subject="v"), event(26, "voice.synthesized", subject="v", ready=False),
                event(27, "voice.fallback", reason="worker_failed")]
        flow = build_flow(rows, {}, ZONE)
        tool, web = node(flow, rows[2]), node(flow, rows[4])
        self.assertEqual(facts(tool)["工具"], "联网搜索")
        self.assertEqual((tool["duration_ms"], web["duration_ms"]), (8, 5))
        self.assertIn(node(flow, rows[3])["id"], web["parents"])
        self.assertIn("缓存", node(flow, rows[7])["detail"])
        self.assertIn(tool["id"], node(flow, rows[7])["parents"])
        self.assertEqual([node(flow, rows[i])["duration_ms"] for i in (8, 9, 12)], [4, 1, 6])
        self.assertEqual([node(flow, rows[i])["status"] for i in (8, 9, 12, 14)], ["failed", "ok", "failed", "skipped"])

    def test_plugin_direct_text_retry_and_callback_end(self):
        rows = [event(1, "ingress.received"), event(2, "plugin.callback", plugin="echo", status="started"),
                event(12, "delivery.request", subject="req", role="answer", status="returned",
                      start_ns=3*MS, duration_ns=9*MS),
                event(13, "delivery.attempt", subject="try1", parent="req", role="answer",
                      status="not_submitted", ordinal=1, boundary_ns=5*MS),
                event(14, "delivery.attempt", subject="try2", parent="req", role="answer",
                      status="backend_submit_only", ordinal=2, boundary_ns=11*MS),
                event(15, "plugin.callback", plugin="echo", status="returned")]
        self.assertIsNone(build_flow(rows[:-1], {}, ZONE)["complete_ms"])
        flow = build_flow(rows, {}, ZONE)
        self.assertEqual((flow["first_ms"], flow["complete_ms"]), (10, 10))
        self.assertEqual(facts(node(flow, rows[4]))["重试"], "是")
        self.assertEqual(node(flow, rows[3])["status"], "failed")
        self.assertIn(node(flow, rows[2])["id"], node(flow, rows[4])["parents"])
        self.assertIn("1 段", flow["outcome"])

    def test_other_plugin_return_and_later_cancellation_do_not_finish_the_reply(self):
        rows = [event(0, "ingress.received"),
                event(1, "plugin.callback", plugin="echo", status="started"),
                event(3, "delivery.attempt", role="answer", status="backend_submit_only", boundary_ns=2*MS),
                event(4, "plugin.callback", plugin="chat_records", status="started"),
                event(5, "plugin.callback", plugin="chat_records", status="returned")]
        self.assertIsNone(build_flow(rows, {}, ZONE)["complete_ms"])
        flow = build_flow(rows + [event(6, "reply.closed", reason="operator_cancelled")], {}, ZONE)
        self.assertIsNone(flow["complete_ms"])
        self.assertIn("管理员取消", flow["outcome"])

    def test_interrupted_or_missing_later_piece_is_not_complete(self):
        rows = [event(1, "ingress.received"),
                event(2, "writer.part", subject="p", ordinal=0),
                event(5, "delivery.attempt", role="answer", status="backend_submit_only", boundary_ns=4*MS),
                event(6, "writer.submission", parent="p", submitted=True)]
        for state, expected in (("interrupted", 1), ("ended", 2)):
            flow = build_flow(rows + [event(8, "front.exit", state=state, count=expected, reason="complete"),
                                      event(9, "reply.closed", reason="submitted")], {}, ZONE)
            self.assertEqual(flow["first_ms"], 3)
            self.assertIsNone(flow["complete_ms"])
            self.assertIn("中断" if state == "interrupted" else "未确认", flow["outcome"])
            self.assertIn("第 1 段", node(flow, rows[1])["title"])

    def test_saved_tail_requires_actual_late_receipts(self):
        rows = [event(0, "ingress.received"),
                event(3, "delivery.attempt", role="answer", status="backend_submit_only", boundary_ns=2*MS),
                event(5, "delivery.attempt", role="answer", subject="late", status="confirmation_pending"),
                event(6, "reply.saved", ordinal=1, count=2, state="pending"),
                event(7, "reply.closed", reason="submitted"),
                event(10, "delivery.confirmation", subject="late", role="answer",
                      status="backend_submit_only", boundary_ns=9*MS),
                event(11, "reply.tail", confirmed=True, total=2, count=1, offset=1),
                event(13, "delivery.attempt", role="answer", status="server_ack_only", boundary_ns=12*MS),
                event(15, "reply.recovered", state="resumed")]
        self.assertIsNone(build_flow(rows[:7], {}, ZONE)["complete_ms"])
        flow = build_flow(rows, {}, ZONE)
        self.assertEqual((flow["first_ms"], flow["complete_ms"]), (2, 12))
        self.assertIn("3 段", flow["outcome"])

    def test_resume_does_not_replace_missing_receipt(self):
        rows = [event(0, "ingress.received"),
                event(1, "delivery.attempt", role="answer", status="backend_submit_only", boundary_ns=MS),
                event(2, "reply.saved", ordinal=1, count=2, state="pending"),
                event(4, "reply.tail", confirmed=True, total=2, count=1, offset=1),
                event(5, "reply.recovered", state="resumed")]
        flow = build_flow(rows, {}, ZONE)
        self.assertIsNone(flow["complete_ms"])
        self.assertIn("其余分段未确认", flow["outcome"])

    def test_no_answer_reasons_and_status_only(self):
        for kind, reason, status, label in [
            ("front.stop", "silent", "skipped", "决定不接话"),
            ("reply.closed", "operator_cancelled", "cancelled", "管理员取消"),
            ("reply.interrupt", "expired", "failed", "过期"),
            ("writer.failed", "timeout", "failed", "超时"),
        ]:
            with self.subTest(reason=reason):
                rows = [event(0, "ingress.received"), event(5, kind, reason=reason),
                        event(7, "delivery.attempt", role="status", status="server_ack_only", boundary_ns=6*MS)]
                flow = build_flow(rows, {}, ZONE)
                self.assertEqual(node(flow, rows[1])["status"], status)
                self.assertIn("状态说明", flow["outcome"])
                self.assertIn(label, flow["outcome"])
                self.assertIsNone(flow["first_ms"])
                self.assertIsNone(flow["complete_ms"])
