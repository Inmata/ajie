"""验收离线回放在真实框架入口与隔离收件端之间的行为。"""

from io import StringIO
import json
import logging
from pathlib import Path
import subprocess
import sys
import unittest
import wave

from tempfile import TemporaryDirectory
from tools.acceptance.replay import CASE, Events, VoiceStages, arrival_offsets, bound, expectation, text_fixture_verdict
from wxbot_framework.integrations.reply_measure import DELIVERY_PURPOSE


ROOT = Path(__file__).resolve().parents[1]


def sample(number, body, mode="command", receipts=("text",), room=1):
    return dict(
        case_id=f"case-{number}", cohort="合成测试", source_id=100 + number,
        arrived_at=f"2026-12-01T00:00:{number:02}+00:00", room=f"1800000{room}@chatroom",
        sender="wxid_acceptance_owner", body=body, mode=mode, snapshot=[], context_message_id=f"native-{number}", reply_to=0,
        receipts=[dict(kind=kind, status="submitted", output="保密替身内容。") for kind in receipts],
    )


class AcceptanceReplayTest(unittest.TestCase):
    def test_scale_preserves_short_gaps_and_can_truncate_idle_period(self):
        cases = [sample(0, ""), sample(2, ""), sample(50, "")]
        self.assertEqual(arrival_offsets(cases, 1), [0, 2, 50])
        self.assertEqual(arrival_offsets(cases, 0.5, 6), [0, 1, 4])
        self.assertEqual(arrival_offsets(cases, 0), [0, 0, 0])

    def test_historical_text_compares_body_without_requiring_old_split(self):
        case = dict(receipts=[
            dict(kind="text", status="submitted", output="第一段"),
            dict(kind="text", status="submitted", purpose="progress", output="已收到"),
            dict(kind="text", status="submitted", purpose="status", output="进展说明"),
            dict(kind="text", status="submitted", output="第二段"),
        ])
        self.assertEqual(expectation(case), "answer")
        verdict = text_fixture_verdict(case, [("text", "第一段 第二段")])
        self.assertTrue(verdict["text_matches_fixture"])
        self.assertEqual((verdict["historical_text_parts"], verdict["actual_text_parts"]), (2, 1))
        self.assertFalse(verdict["historical_answer_roles_known"])
        self.assertFalse(text_fixture_verdict(case, [("text", "第一段")])["text_matches_fixture"])
        self.assertFalse(text_fixture_verdict(case, [("text", "第一段第二段"), ("voice", "")])["text_matches_fixture"])
        planned = dict(case, expectation=["text", "text"])
        self.assertEqual(expectation(planned), ["text", "text"])
        self.assertEqual(text_fixture_verdict(planned, [("text", "第一段第二段")]), {})

    def test_history_difference_marks_punctuation_numbers_and_missing_tail_without_text(self):
        case = dict(receipts=[dict(kind="text", status="submitted", purpose="answer", output="秘文，余额12.3。")])
        punctuation = text_fixture_verdict(case, [("text", "秘文"), ("text", "余额12.3")])
        self.assertFalse(punctuation["text_matches_fixture"])
        self.assertEqual(punctuation["text_difference"]["category"], "layout_only")
        self.assertNotIn("秘文", str(punctuation))
        for actual in ("秘文，余额123。", "秘文"):
            diff = text_fixture_verdict(case, [("text", actual)])["text_difference"]
            self.assertEqual(diff["category"], "content_changed")
            self.assertFalse(diff["numbers_match"])
            self.assertNotEqual(diff["tail"], "matched")

    def test_identical_bodies_keep_delivery_roles_and_only_verified_writing_advances_series(self):
        stream = StringIO()
        case = sample(0, "")
        key = case["case_id"]
        events = Events([case], stream, series=True)
        body = "我去翻翻群里的旧记录。"
        events.emit(key, "model", purpose="写回复", status="failed")
        for role in ("progress", "status"):
            with bound(DELIVERY_PURPOSE, role):
                events.delivery(key, case["room"], body, "text")
        self.assertEqual(events.answers[key], [])
        events.emit(key, "model", purpose="写回复", status="ok")
        events.emit(key, "candidate", write_attempts=[1, 2], body=body)
        self.assertFalse(events.delivered_write(key))
        with bound(DELIVERY_PURPOSE, "answer"):
            events.delivery(key, case["room"], body, "text")
        self.assertEqual(events.answers[key], [("text", body)])
        self.assertTrue(events.delivered_write(key))
        rows = [json.loads(s) for s in stream.getvalue().splitlines()]
        self.assertEqual([e["purpose"] for e in rows if e["kind"] == "received"],
                         ["progress", "status", "answer"])
        events.emit(key, "model", purpose="写回复", status="failed")
        self.assertFalse(events.delivered_write(key))

    def test_at_delivery_strips_only_the_transport_header(self):
        from tools.acceptance.replay import Receiver

        case = sample(1, "接着讲")
        key = case["case_id"]
        events = Events([case], StringIO())
        receiver = Receiver(events)
        chunks = ["第一步\n\n", "    下一步引用 @小明\u2005的说法"]
        with bound(CASE, key):
            for text in chunks:
                receiver.send_at_text(case["room"], "@甲\u2005 @乙\u2005\n" + text, ["a", "b"])
        self.assertEqual(events.answers[key], [("text", part) for part in chunks])

    def test_restricted_answer_starts_writing_before_review(self):
        stream = StringIO()
        case = sample(0, "")
        events = Events([case], stream, series=True)
        for purpose in ("理解问题", "点名后的文字答复", "核对回复"):
            events.emit(case["case_id"], "model", purpose=purpose, status="ok")
        before, answer, review = map(json.loads, stream.getvalue().splitlines())
        self.assertEqual([before["phase"], answer["phase"], review["phase"]], ["preparation", "writing", "review"])
        self.assertEqual(answer["write_attempt"], 1)

    def test_worker_phase_is_attributed_to_parent_request(self):
        stream = StringIO()
        handler = VoiceStages(Events([sample(0, "")], stream))

        def trace(event, stamp):
            details = dict(event=event, stage="子进程合成", request="same-request", pid=22,
                           monotonic_ns=stamp, error=None, elapsed_ms=1, cpu_ms=1, thread_cpu_ms=1)
            handler.handle(logging.LogRecord("voice", logging.INFO, "", 0, "语音计时 %s",
                                             (json.dumps(details),), None))

        with bound(CASE, "case-0"):
            trace("开始", 1_000_000)
        trace("结束", 2_000_000)
        handler.flush_events()
        event = json.loads(stream.getvalue())
        self.assertEqual((event["case_id"], event["start_ns"], event["at_ns"]),
                         ("case-0", 1_000_000, 2_000_000))

    def run_replay(self, cases, *args):
        temporary = TemporaryDirectory(prefix="helper-replay-test-")
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name)
        source = home / "samples.json"
        source.write_text(json.dumps(dict(schema=1, cases=cases), ensure_ascii=False), encoding="utf-8")
        output = home / "run"
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(ROOT / "tools/acceptance/replay.py"),
             "--source", str(ROOT), "--manifest", str(source), "--out", str(output), *args],
            capture_output=True, text=True, encoding="utf-8", timeout=25,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        raw = (output / "events.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("保密", raw)
        self.assertFalse((output / "isolated/snapshot.db").exists())
        records = [json.loads(line) for line in raw.splitlines()]
        self.assertTrue(all(event["source"] == "offline" and event["cohort"] == "合成测试" for event in records))
        return records

    def test_real_ingress_routes_commands_and_fixture_mentions_without_faking_blocked_cases(self):
        cases = [
            dict(sample(0, "/人格 保密输入"), expectation=["text"]),
            sample(1, "请讲保密输入的问题。", "mention", room=2),
            dict(sample(2, "/清空", room=3), expectation=["text"]),
            sample(3, "请用语音讲保密输入。", "mention", receipts=("voice",), room=4),
            sample(4, "无历史证据", "mention", receipts=(), room=5),
        ]
        events = self.run_replay(cases, "--recorded-response", "--time-scale", "0")
        ends = {event["case_id"]: event["status"] for event in events if event["kind"] == "end"}
        self.assertEqual(ends, {"case-0": "ok", "case-1": "ok", "case-2": "ok",
                                "case-3": "blocked", "case-4": "blocked"})
        self.assertEqual(
            {event["case_id"] for event in events if event["kind"] == "received" and event["verified"]},
            {"case-0", "case-1", "case-2"},
        )
        calls = [event for event in events if event["kind"] == "model"]
        self.assertTrue(calls)
        fixtures = [event for event in calls if event["status"] == "fixture"]
        self.assertTrue(fixtures)
        self.assertTrue(all(event["case_id"] == "case-1" and event["usage_source"] == "fixture"
                            and "usage" not in event for event in fixtures))
        self.assertTrue(any(event["case_id"] == "case-4" and event["kind"] == "ingress" for event in events))
        self.assertTrue(any(e["case_id"] == "case-4" and e["status"] == "blocked" for e in calls))
        self.assertFalse(any(e["case_id"] == "case-4" and e["kind"] == "submitted" for e in events))

    def test_recorded_reply_is_opt_in(self):
        records = self.run_replay([sample(0, "请讲保密输入的问题。", "mention")])
        self.assertEqual([event["status"] for event in records if event["kind"] == "end"], ["blocked"])
        self.assertTrue(any(e["kind"] == "model" and e["status"] == "blocked" for e in records))
        self.assertFalse(any(event["kind"] in ("received", "submitted") for event in records))

    def test_recorded_song_requires_catalog_audio_and_native_voice_receipt(self):
        case = sample(0, "给我唱首歌", "mention", receipts=("voice",))
        case["receipts"][0]["output"] = "唱了保密歌手的《保密曲目》（清唱）"
        blocked = self.run_replay([case], "--recorded-response")
        self.assertEqual([event["status"] for event in blocked if event["kind"] == "end"], ["blocked"])
        self.assertFalse(any(event["kind"] == "received" for event in blocked))
        with TemporaryDirectory() as directory:
            catalog = Path(directory)
            (catalog / "曲库.json").write_text(json.dumps({"songs": [
                {"artist": "保密歌手", "title": "保密曲目", "audio": "test.wav", "vocalAudio": "test.wav"},
            ]}), encoding="utf-8")
            with wave.open(str(catalog / "test.wav"), "wb") as stream:
                stream.setparams((1, 2, 24000, 0, "NONE", ""))
                stream.writeframes(b"\x01\x10\xff\x0f" * 6000)
            records = self.run_replay([case], "--recorded-response", "--song-catalog", str(catalog))
        self.assertEqual([event["status"] for event in records if event["kind"] == "end"], ["ok"])
        self.assertEqual([event["medium"] for event in records if event["kind"] == "received"], ["voice"])
        self.assertTrue(any(event.get("stage") == "曲库选歌与发送" and event["status"] == "ok" for event in records))
        self.assertFalse(any(event.get("stage") in ("回复模型", "合成语音") for event in records))


if __name__ == "__main__":
    unittest.main()
