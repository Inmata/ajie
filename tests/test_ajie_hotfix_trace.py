"""用已授权的隔离管理台走完整的记录、投影、冻结和现场查看路径。"""
import json
import time
from unittest import TestCase

import test_ajie_reply_trace as fixture
from wxbot_framework import diagnostics as diag
from wxbot_framework.integrations.voice_local import LocalVoice


def acknowledge(role="answer", medium="text"):
    return diag.emit("delivery.attempt", parent=diag.new_ref(), medium=medium, role=role,
                     ordinal=1, status="server_ack_only", boundary_ns=time.monotonic_ns())


class HotfixTrace(TestCase):
    def setUp(self):
        self.trace = fixture.ReplyTraceTest()
        self.trace.setUp()
        self.addCleanup(self.trace.doCleanups)

    def finish(self, root):
        self.trace.api({"action": "stop"})
        self.trace.root = root
        return self.trace.act()

    def received(self):
        root = diag.new_ref()
        self.assertTrue(diag.emit("ingress.received", root=root, scope=self.trace.scope, is_self=False, mentioned=True))
        return root

    def test_public_vote_without_query_and_late_model_are_ended(self):
        self.trace.start(capture=False)
        original, target = self.received(), diag.new_ref()
        with diag.bound(original, scope=self.trace.scope):
            diag.emit("reply.accept", target_ref=target)
            diag.emit("front.public_vote", selected=True, score=.678, threshold=.55)
            diag.emit("public.bind", chars=0)
            diag.emit("plan.begin", count=0)
            diag.emit("plan.close", reason="no_calls", complete=True)
            diag.emit("reply.closed", reason="no_result")
            acknowledge("status")
        later = self.received()
        with diag.bound(later, scope=self.trace.scope):
            diag.emit("front.adopt", action="other_option", target_ref=target)
            diag.emit("reply.closed", reason="unknown")
            diag.emit("model.attempt", status="returned")
        detail = self.finish(original)
        summary = detail["flow"]["diagnosis"]
        self.assertIn("没有发起", summary["title"])
        self.assertIn("得分 0.678", summary["steps"][0]["text"])
        self.assertIn("状态说明，未见正文", summary["steps"][-1]["text"])
        self.assertNotIn("无需调用工具", str(detail["flow"]))
        self.assertEqual([r["id"] for r in detail["related"]], [original, later])
        self.trace.root = later
        detail = self.trace.act()
        self.assertNotEqual(detail["task"]["status"], "running")
        summary = detail["flow"]["diagnosis"]
        self.assertIn("已结束，模型晚了", summary["title"])
        self.assertIn("未保留", summary["steps"][0]["text"])
        self.assertIn("未见提交", summary["steps"][-1]["text"])

    def test_same_question_three_turns_and_distinct_outcomes(self):
        self.trace.start(capture=False)
        original, target = self.received(), diag.new_ref()
        with diag.bound(original, scope=self.trace.scope):
            diag.emit("reply.accept", target_ref=target)
            diag.emit("front.route", selected=True)
            diag.emit("public.invoke")
            diag.emit("public.close", state="result")
            acknowledge()
            diag.emit("reply.closed", reason="submitted")
        turns = [original]
        for reason in ("search_status", "wait_status"):
            root = self.received()
            turns.append(root)
            with diag.bound(root, scope=self.trace.scope):
                diag.emit("public.followup", target_ref=target, reason=reason, state="result")
                acknowledge("status")
                diag.emit("status.end", status="submitted")
        extra = {}
        for state in ("empty", "failed", "timeout"):
            extra[state] = self.received()
            with diag.bound(extra[state], scope=self.trace.scope):
                diag.emit("reply.accept", target_ref=diag.new_ref())
                diag.emit("public.invoke")
                diag.emit("public.close", state=state)
        detail = self.finish(original)
        self.assertIn("正文已提交", detail["flow"]["diagnosis"]["steps"][-1]["text"])
        for turn in turns:
            self.trace.root = turn
            detail = self.trace.act()
            self.assertEqual([r["id"] for r in detail["related"]], turns)
            self.assertNotEqual(detail["task"]["status"], "running")
            summary = detail["flow"]["diagnosis"]
            self.assertEqual(summary["end"], "已结束")
            for step in summary["steps"]:
                self.assertIn(step["node"], {n["id"] for n in detail["flow"]["nodes"]})
            if turn != original:
                self.assertIn("未重新搜索", summary["steps"][1]["text"])
                self.assertIn("状态说明", summary["steps"][-1]["text"])
        for state, title in (("empty", "没有返回内容"), ("failed", "执行失败"), ("timeout", "超时")):
            self.trace.root = extra[state]
            self.assertIn(title, self.trace.act()["flow"]["diagnosis"]["title"])

    def test_worker_attempts_are_numbered_per_segment_and_readings_stay_private(self):
        self.trace.start()
        root, request = self.received(), diag.new_ref()
        reading = "ay. eye."
        binding = ("request", self.trace.scope, root, request, {2: reading})
        with diag.bound(root, scope=self.trace.scope):
            diag.emit("voice.synthesis", subject=request)
            diag.emit("voice.worker", subject=request, stage="warmup", ready=False)
            diag.emit("voice.worker", subject=request, stage="sent", delay_ms=45130)
            for event in ("重试片段", "重试片段", "重试片段", "片段音频"):
                LocalVoice._worker_sample(binding, dict(event=event, segment=2, language="en",
                                          seed=64, chars=8, duration_ns=80000000, audible_samples=12000))
            diag.emit("voice.worker", subject=request, stage="returned", ready=True)
            diag.emit("voice.synthesized", subject=request, ready=True)
            acknowledge(medium="voice")
            diag.emit("voice.submit", subject=request, submitted=True)
        detail = self.finish(root)
        self.assertNotIn(reading, json.dumps(detail))
        speech = detail["flow"]["speech"]
        self.assertEqual(speech["steps"][0]["text"], "45.13 秒")
        self.assertIn("已确认提交", speech["steps"][2]["text"])
        segment, = speech["segments"]
        self.assertEqual((segment["language"], segment["label"], segment["retries"], segment["elapsed"]),
                         ("英文", "第 2 段", 3, "320 毫秒"))
        node = next(n for n in detail["flow"]["nodes"] if n["id"] == segment["node"])
        self.assertIn("第 2 段", node["title"])
        scene = self.trace.act(reveal=True)["scene"]
        self.assertEqual([s["value"] for item in scene["items"] if item["event"] in node["events"]
                          for s in item["sections"] if s["label"] == "合成读法"], [reading])
        self.trace.act("mark", op="freeze")
        self.assertNotIn(reading, str(self.trace.act()))

    def test_legacy_audio_sample_has_no_reconstructed_reading_or_receipt(self):
        self.trace.start(capture=False)
        root, request = self.received(), diag.new_ref()
        with diag.bound(root, scope=self.trace.scope):
            diag.emit("voice.synthesis", subject=request)
            diag.emit("voice.sample", subject=request, ordinal=1, status="candidate", kept=18500)
            diag.emit("voice.synthesized", subject=request, ready=True)
        speech = self.finish(root)["flow"]["speech"]
        self.assertIn("未见提交确认", speech["title"])
        segment, = speech["segments"]
        self.assertFalse(segment["captured"])
        self.assertEqual(segment["language"], "读法未知")
        self.assertEqual(segment["elapsed"], "耗时未知")
