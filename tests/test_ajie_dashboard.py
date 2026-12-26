"""核对任务终态、逐条首答配对及日期窗口，使用脱敏事件。"""
from datetime import datetime, timedelta
import unittest
from zoneinfo import ZoneInfo

from wxbot_framework.diagnostics.dashboard import summarize


class Dashboard(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 26, 16, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
        self.rows = []

    def event(self, kind, seconds, *, root="A", **fields):
        ns = int(seconds * 1e9)
        utc = int((self.now - timedelta(hours=1)).timestamp()) * 1_000_000_000 + ns
        self.rows.append((utc, ns, root, kind, "room", fields))

    def receive(self, *, root="A", seconds=0, mentioned=True):
        self.event("ingress.received", seconds, root=root, is_self=False, mentioned=mentioned)

    def send(self, role, seconds, *, root="A", status="backend_submit_only", timed=True):
        self.event("delivery.attempt", seconds, root=root, role=role, status=status,
                   boundary_ns=int(seconds * 1e9) if timed else None)

    def summary(self):
        return summarize(self.rows, {"group_names": {"room": "测试群"}}, self.now)

    def test_identically_named_rooms_keep_distinct_task_ids_for_local_filtering(self):
        names = {"123000@chatroom": "测试群", "223000@chatroom": "测试群"}
        utc = int(self.now.timestamp()) * 1_000_000_000
        rows = [(utc, 0, root, "ingress.received", room, {"mentioned": True})
                for root, room in zip(("A", "B"), names)]
        _, tasks = summarize(rows, {"group_names": names}, self.now)
        self.assertEqual({task["id"]: task["room"] for task in tasks}, {"A": "123000@chatroom", "B": "223000@chatroom"})

    def test_progress_status_and_repeat_never_substitute_for_answer(self):
        self.receive()
        self.send("progress", 1)
        self.event("image.error", 2, reason="timeout")
        self.send("status", 3)
        self.receive(root="B", seconds=4, mentioned=False)
        self.send("repeat", 5, root="B")
        metrics, (repeat, failure) = self.summary()
        self.assertEqual((metrics["progress"], metrics["status"], metrics["repeat"]), (1, 1, 1))
        self.assertEqual((metrics["replies"], metrics["paired"], metrics["unpaired"]), (0, 0, 1))
        self.assertEqual(sum(r["replies"] for r in metrics["trend"]), 0)
        self.assertEqual((repeat["stage"], failure["status"]), ("自动加一", "failed"))
        self.assertIn("已发状态说明", failure["summary"])
        self.assertIsNone(metrics["p95_ms"])

    def test_second_part_failed_keeps_first_clock_but_not_completed(self):
        self.receive()
        self.send("progress", .3)
        self.send("answer", 1.25)
        self.send("answer", 2, status="not_submitted")
        self.event("reply.closed", 3, reason="submitted")
        metrics, (task,) = self.summary()
        self.assertEqual((task["status"], task["first_answer_ms"], task["duration_ms"]), ("partial", 1250, 3000))
        self.assertEqual((metrics["paired"], metrics["partial"], metrics["p50_ms"]), (1, 1, 1250))

    def test_interrupted_tail_without_attempt_is_partial(self):
        self.receive()
        self.send("answer", 2)
        self.event("front.exit", 3, submitted=True, state="interrupted", reason="complete")
        metrics, (task,) = self.summary()
        self.assertEqual((metrics["partial"], task["status"]), (1, "partial"))

    def test_unrecovered_model_failure_is_visible_before_close_event(self):
        self.receive()
        self.event("model.attempt", .75, status="failed")
        metrics, (task,) = self.summary()
        self.assertEqual((task["status"], metrics["unpaired"]), ("failed", 1))

    def test_confirmed_retry_wins_over_prior_timeout(self):
        self.receive()
        self.event("writer.failed", .5, reason="timeout")
        self.event("model.attempt", .75, status="failed")
        self.send("status", 1)
        self.send("answer", 1.7, status="server_ack_only")
        self.send("answer", 2)
        self.event("front.exit", 3, state="ended", reason="complete")
        metrics, (task,) = self.summary()
        self.assertEqual((metrics["paired"], metrics["replies"], metrics["status"]), (1, 2, 1))
        self.assertEqual((task["status"], metrics["partial"], metrics["p50_ms"]), ("success", 0, 1700))

    def test_missing_confirmation_clock_never_uses_next_bubble(self):
        self.receive()
        self.send("answer", .5, timed=False)
        self.send("answer", 1)
        self.receive(root="B", seconds=2)
        self.send("answer", 3, root="B", status="confirmation_pending")
        self.event("ingress.received", 4, root="C", is_self=False)
        self.event("delivery.attempt", 5, root="C", status="backend_submit_only")
        metrics, tasks = self.summary()
        self.assertEqual((metrics["paired"], metrics["unpaired"], metrics["untimed"]), (1, 1, 1))
        self.assertEqual((metrics["coarse"], metrics["unknown"], metrics["replies"]), (1, 2, 2))
        self.assertIsNone(metrics["p50_ms"])
        self.assertTrue(all(t["first_answer_ms"] is None for t in tasks))

    def test_nearest_rank_95th_and_median_use_one_observation_per_mention(self):
        for n in range(1, 21):
            self.receive(root=str(n), seconds=n * 30)
            self.send("answer", n * 30 + n, root=str(n))
        metrics, _ = self.summary()
        self.assertEqual((metrics["p50_ms"], metrics["p95_ms"]), (10500, 19000))

    def test_daily_counts_separate_from_24_hour_trend_and_missing_usage(self):
        self.now = self.now.replace(hour=0)
        self.receive()
        self.send("answer", 1)
        self.event("ingress.received", 1800, is_self=True, root="self")
        self.receive(root="B", seconds=1801)
        self.event("model.attempt", 1802, root="B", status="started")
        self.event("model.attempt", 1803, root="B", status="returned", input_tokens=2, output_tokens=3)
        self.event("model.attempt", 1804, root="B", status="failed", input_tokens=8)
        self.send("answer", 1806, root="B")
        metrics, _ = self.summary()
        self.assertEqual((metrics["messages"], metrics["replies"], metrics["paired"]), (1, 1, 1))
        self.assertEqual((metrics["tokens"], metrics["usage_missing"], metrics["p95_ms"]), (13, 1, 5000))
        self.assertEqual([r["messages"] for r in metrics["trend"][-2:]], [1, 1])
        self.assertEqual([r["replies"] for r in metrics["trend"][-2:]], [1, 1])

    def test_24_real_hours_including_both_fall_back_hours(self):
        self.now = datetime(2026, 11, 1, 3, 30, tzinfo=ZoneInfo("America/New_York"))
        self.receive(seconds=-2 * 3600)
        self.receive(root="B", seconds=-3600)
        metrics, _ = self.summary()
        trend = metrics["trend"]
        self.assertEqual(len(trend), 24)
        self.assertEqual([r["time"] for r in trend if r["messages"]],
                         ["2026-11-01T01:00:00-04:00", "2026-11-01T01:00:00-05:00"])
