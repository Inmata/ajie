"""Synthetic media through application ingress. Nothing reaches WeChat or a real model."""
from contextvars import Context
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_image_choice_contract as choice
import test_image_receiver as receiver
import test_image_waiting as waiting
import test_voice_reply as voices
import test_song_request as songs
from plugins.mention_chat import image_choice, image_reply
from support.recyclable_tempdir import RecyclableTemporaryDirectory
from wxbot_framework import diagnostics as diag
from wxbot_framework.app.ingress import MessageIngress
from wxbot_framework.diagnostics.reader import query
from wxbot_framework.integrations.voice_asr import VoiceTranscriber
from wxbot_framework.integrations.voice_encode import prepare_voice
from wxbot_framework.messaging.ordering import MessageWatermarks
from wxbot_framework.sdk import Message


class TraceMediaTests(unittest.TestCase):
    def setUp(self):
        directory = RecyclableTemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.logs = Path(directory.name)
        self.record = diag.install(self.logs)
        self.addCleanup(diag.uninstall)
        self.scope = diag.scope_ref("wxid_robot", songs.ROOM, 0)
        self.enterContext(diag.bound(diag.new_ref(), scope=self.scope))

    def events(self, kind):
        self.assertTrue(self.record.sync())
        page = query(self.logs, limit=500)
        self.assertFalse(page["gaps"])
        self.assertFalse(page["truncated"])
        rows = page["rows"]
        for secret in ("wxid_", "雨爱", "确认稿.wav", "人声.wav", waiting.NUMBER, waiting.QUESTION,
                       waiting.CONTINUATION, songs.ROOM, "encrypted_input", "song-voice", *receiver.SECRETS):
            self.assertNotIn(secret, str(rows))
        return [event for event in rows if event["kind"] == kind]

    def test_answer_vote_keeps_actual_values_and_all_candidates_not_rounded_audit(self):
        offered = {"invent_appearance": "encrypted_input"}
        for score in (.6499999, .65, .6500001):
            scores = {"image_answer": {"invent_appearance": score, "unclear": .2, "other": .8 - score},
                      "image_answer_relation": {"answering": .75, "other": .25}}
            result, _ = image_choice.outcome(scores, offered, directed=True)
            self.assertEqual("portrait_fiction" if score >= .65 else "clarify_choice", result)
        votes = self.events("image.vote")
        self.assertEqual(len(votes), 3)
        self.assertCountEqual([row["fields"]["probability"] for row in votes], [.6499999, .65, .6500001])
        self.assertEqual({row["fields"]["threshold"] for row in votes}, {.65})
        self.assertEqual(len(self.events("image.option")), 15)

    def test_bound_continuation_keeps_two_roots_and_one_worker_submission(self):
        fixture = waiting.ImageWaitingTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        plugins = fixture.harness.ingress.app.plugins
        dispatch = plugins.dispatch

        def receive(message):
            with diag.bound(message.trace_ref, scope=message.trace_scope):
                dispatch(message)
        plugins.dispatch = receive
        fixture.ask()
        fixture.harness.route = "image_delegate"
        with diag.bound(diag.new_ref(), scope=self.scope):
            fixture.submit(fixture.msg(waiting.CONTINUATION, quoted=True))
        self.assertEqual(len(fixture.f.backend.images), 1)
        queued = self.events("image.queued")
        self.assertEqual(len(queued), 2)
        roots = {event["root"] for event in queued}
        self.assertEqual(len(roots), 2)
        self.assertEqual(roots, {event["root"] for event in self.events("ingress.received")})
        job, = self.events("image.submit")
        dispatch, = self.events("image.dispatch")
        self.assertTrue(job["fields"]["link_ref"])
        self.assertEqual(job["fields"]["link_ref"], dispatch["fields"]["link_ref"])
        second, = [row for row in queued if row["subject"] == job["subject"]]
        first, = [row for row in queued if row["subject"] != job["subject"]]
        self.assertEqual(first["subject"], second["parent"])
        self.assertEqual(second["root"], job["root"])
        self.assertTrue(any(row["fields"]["mode"] == "quoted" for row in self.events("image.binding")))
        self.assertEqual(self.events("image.delivery")[0]["root"], job["root"])

    def song_fixture(self):
        f = songs.SongTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        def receive(msg):
            with diag.bound(msg.trace_ref, scope=msg.trace_scope):
                f.plugin.on_message(msg, f.ctx)

        app = SimpleNamespace(config={}, members=f.members, plugins=SimpleNamespace(
            capture=MessageWatermarks().capture, is_active=lambda _: False, dispatch=receive))
        ingress = MessageIngress(app)

        def send(body):
            f.sequence += 1
            with diag.bound(diag.new_ref(), scope=self.scope):
                ingress.submit(Message(body, songs.ROOM, sender_id="wxid_admin", is_group=True,
                                       session_id=f.backend.session_id, sequence=f.sequence,
                                       data={"native_message_id": str(7670000 + f.sequence)}))
        return f, send

    def test_song_track_versions_and_missing_vocal_are_not_lookup_failure(self):
        f, send = self.song_fixture()
        send("/点歌 雨爱")
        send("/点歌 伴奏 雨爱")
        (f.root / "曲库.json").write_text(json.dumps({"songs": [
            {"title": "雨爱", "artist": "test", "audio": "确认稿.wav"}]}), "utf-8")
        send("/点歌 雨爱")
        self.assertEqual([prepare_voice(clip)[1] for _, clip in f.backend.voices], [500, 1000])
        self.assertEqual(len(f.backend.texts), 1)
        tracks = self.events("song.track")
        self.assertEqual(len(tracks), 3)
        self.assertCountEqual([(e["fields"]["solo"], e["fields"]["available"]) for e in tracks],
                              [(True, True), (False, True), (True, False)])
        self.assertEqual(len({e["fields"]["target_ref"] for e in tracks if e["fields"]["available"]}), 2)
        self.assertEqual(len(self.events("song.submit")), 2)
        self.assertEqual(len({e["subject"] for e in self.events("song.catalog")}), 3)

    def test_spoken_tail_synthesis_failure_only_falls_back_unsent_part(self):
        f, send = self.song_fixture()
        with patch.object(f.plugin.voice_reply, "_synthesize", side_effect=[(b"first audio", "a"), (None, "a")]):
            send("/语音 " + "甲" * 80 + "encrypted_input")
        self.assertEqual(len(f.backend.voices), 1)
        self.assertEqual(f.backend.texts, ["encrypted_input"])
        parts = self.events("voice.part")
        self.assertCountEqual([(e["fields"]["ordinal"], e["fields"]["status"]) for e in parts],
                              [(0, "submitted"), (1, "text_tail")])

    def test_download_fallback_is_bound_without_queueing_private_fields(self):
        case = receiver.ImageReceiverTests()
        case.setUp()
        self.addCleanup(case.tearDown)

        def download(meta, path):
            if meta.cdnbigimgurl:
                raise ValueError("encrypted_input")
            return case.write_png(meta, path)

        worker = case.make(download)
        self.assertTrue(worker.submit(dict(receiver.EVENT, raw_content=receiver.XML_WITH_ORIGINAL)))
        self.assertTrue(receiver.wait_until(lambda: case.events))
        case.assert_public(case.events[0])
        self.assertEqual(case.events[0]["image_quality"], "standard")
        calls = self.events("image.download")
        self.assertEqual([(r["fields"]["mode"], r["fields"]["status"]) for r in calls],
                         [("original", "failed"), ("standard", "ready")])
        self.assertEqual({r["root"] for r in calls}, {diag.current_root()})

    def test_asr_decode_and_declared_mismatch_are_not_same(self):
        asr = VoiceTranscriber.__new__(VoiceTranscriber)
        asr._decode = lambda src, dest, rate: dest.write(bytes(20))
        result = SimpleNamespace(text="encrypted_input")
        stream = SimpleNamespace(result=result, accept_waveform=lambda *_: None)
        asr._recognizer = SimpleNamespace(create_stream=lambda: stream, decode_stream=lambda _: None)
        self.assertEqual(asr.transcribe(b"#!SILK_V3", '<voicemsg length="99"/>'), "")
        self.assertEqual(asr.transcribe(b"#!SILK_V3", "<voicemsg/>"), result.text)
        self.assertEqual([r["fields"]["status"] for r in self.events("voice.asr")],
                         ["length_mismatch", "decode", "recognized"])

    def test_worker_local_request_warmup_and_return_not_a_wechat_receipt(self):
        case = voices.VoiceTests()
        self.addCleanup(case.doCleanups)
        worker = case.worker()
        self.assertEqual(worker.synthesize("星瞳", "encrypted_input"), b"audio")
        stages = self.events("voice.worker")
        self.assertEqual([r["fields"]["stage"] for r in stages], ["warmup", "sent", "returned"])
        self.assertEqual(len({r["subject"] for r in stages}), 1)
        self.assertEqual(self.events("voice.submit"), [])

    def test_partial_submission_is_not_recipient_or_body_evidence(self):
        f, send = self.song_fixture()
        f.backend.voice_result = None
        with patch.object(f.plugin.voice_reply, "_synthesize", return_value=(b"first audio", "a")):
            send("/语音 " + "甲" * 80 + "encrypted_input")
        self.assertEqual(len(f.backend.voices), 1)
        self.assertEqual(f.backend.texts, [])
        only, = self.events("voice.part")
        self.assertEqual(only["fields"]["status"], "unverified")

    def image_fixture(self, *, through_ingress=True):
        case = waiting.fixtures.images.ImageGenerationTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.addCleanup(case.tearDown)
        if through_ingress:
            on_message = case.plugin.on_message
            build = case.message
            plugins = SimpleNamespace(capture=MessageWatermarks().capture,
                                      dispatch=lambda msg: on_message(msg, case.ctx))
            ingress = MessageIngress(SimpleNamespace(config={}, members=case.members, plugins=plugins))
            def raw_message(*args, **kwargs):
                data = dict(kwargs.pop("data", {}))
                data["native_message_id"] = str(7710000 + case.sequence)
                return build(*args, record=False, data=data, **kwargs)
            self.enterContext(patch.object(case, "message", new=raw_message))
            self.enterContext(patch.object(case.plugin, "on_message", new=lambda msg, _ctx: ingress.submit(msg)))
        return case

    def test_old_stage_drafts_rejected_twice_no_receipt_invented(self):
        case = self.image_fixture()
        case.test_progress_stays_current_over_two_stage_changes_under_one_budget()
        discarded = self.events("status.discard")
        self.assertEqual([r["fields"]["revision"] for r in discarded], [1, 2])
        latest, = [r for r in self.events("status.end") if r["subject"] == discarded[0]["subject"]]
        self.assertEqual(latest["fields"], {"revision": 3, "status": "submitted"})
        delivery, = self.events("image.delivery")
        self.assertEqual(delivery["fields"], {"status": "submitted", "has_number": False})
        self.assertEqual(self.events("image.observation"), [])
        original, request = self.events("ingress.received")
        self.assertEqual(delivery["root"], original["root"])
        self.assertNotEqual(original["root"], request["root"])
        self.assertEqual({r["root"] for r in [*discarded, latest]}, {request["root"]})

    def test_untraced_plugin_input_does_not_inherit_the_callers_scope(self):
        case = self.image_fixture(through_ingress=False)
        outer = diag.current_root()
        case.test_progress_stays_current_over_two_stage_changes_under_one_budget()
        self.assertEqual(diag.current_root(), outer)
        self.assertEqual(self.events("status.draft"), [])
        self.assertEqual(self.events("status.discard"), [])
        self.assertEqual(self.events("image.queued"), [])

    def test_real_visual_selector_keeps_both_scores_and_exact_artifact_handoff(self):
        case = self.image_fixture()
        case.test_visual_condition_uses_observations_and_never_picks_between_two_matches()
        details = self.events("image.visual")
        self.assertEqual([e["fields"]["probability"] for e in details], [.96, .02, .94, .91])
        unique, ambiguous = self.events("ingress.received")
        self.assertEqual([e["root"] for e in details], [unique["root"]] * 2 + [ambiguous["root"]] * 2)
        selected, = self.events("image.material")
        consumed, = self.events("image.consumed")
        self.assertEqual(selected["fields"]["target_ref"], details[0]["fields"]["target_ref"])
        self.assertEqual(selected["fields"]["target_ref"], consumed["fields"]["target_ref"])
        submitted, = self.events("image.submit")
        self.assertEqual({selected["root"], consumed["root"], submitted["root"]}, {unique["root"]})
        version, = [r["fields"]["version_ref"] for r in self.events("image.result")
                    if r["fields"]["status"] == "obtained"]
        self.assertTrue(version)
        self.assertEqual(self.events("image.handoff")[0]["fields"]["version_ref"], version)


    def test_unconfirmed_offer_must_not_claim_fiction_or_generation(self):
        f = choice.ImageChoiceContractTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.test_pending_receipt_does_not_turn_a_followup_into_a_new_picture()
        question, = self.events("image.question")
        self.assertFalse(question["fields"]["has_number"])
        self.assertEqual(self.events("image.submit"), [])
        self.assertTrue(any(not row["fields"]["has_number"] for row in self.events("image.binding")))

    def test_same_title_lists_both_then_fully_specified_version_selects_correct_one(self):
        f, send = self.song_fixture()
        items = [{"title": "雨爱", "artist": artist, "aliases": ["雨天"], "audio": "确认稿.wav",
                  "vocalAudio": "人声.wav"} for artist in ("甲", "乙")]
        (f.root / "曲库.json").write_text(json.dumps({"songs": items}), "utf-8")
        send("/点歌 雨天")
        self.assertFalse(f.backend.voices)
        ambiguous, = self.events("song.ambiguous")
        self.assertEqual(ambiguous["fields"]["count"], 2)
        send("/点歌 乙的《雨爱》")
        self.assertEqual(len(f.backend.voices), 1)
        candidates = self.events("song.candidate")
        selected, = self.events("song.track")
        self.assertEqual(selected["fields"]["ordinal"], 1)
        self.assertEqual({e["fields"]["reason"] for e in candidates if e["subject"] == ambiguous["subject"]},
                         {"alias"})
        self.assertEqual({e["fields"]["reason"] for e in candidates if e["subject"] == selected["parent"]},
                         {"artist", "title"})

    def test_unknown_source_and_revoked_scope_never_record_media(self):
        def vote():
            image_choice.outcome({"image_answer": {"other": .9, "status": .1},
                                  "image_answer_relation": {"answering": .1, "other": .9}}, {}, directed=True)

        Context().run(vote)
        self.assertFalse(self.events("image.vote"))
        diag.revoke(self.scope)
        vote()
        self.assertFalse(self.events("image.vote"))

    def test_status_in_another_scope_cannot_refer_to_the_prior_job(self):
        f = waiting.ImageWaitingTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.ask()
        old, = self.events("image.queued")
        job = next(iter(f.f.plugin.image_reply._jobs.values()))
        new_root = diag.new_ref()
        new_scope = diag.scope_ref("wxid_robot", songs.ROOM, 1)
        self.assertNotEqual(old["scope"], new_scope)
        with diag.bound(new_root, scope=new_scope):
            self.assertTrue(f.f.plugin.image_reply.status(f.msg("图呢"), f.f.ctx, "图呢", known_job=job))
            f.f.wait_done()
        self.assertTrue(self.record.sync())
        rows = query(self.logs, root=new_root, limit=500)["rows"]
        actual = [r for r in rows if r["kind"] in ("image.status", "image.snapshot", "image.notice")]
        self.assertTrue(actual)
        for row in actual:
            self.assertEqual(row["fields"], {"status": "stale"})
            self.assertIsNone(row["parent"])
            self.assertIsNone(row["subject"])
        self.assertNotIn(old["subject"], str(rows))

    def test_disabled_receiver_generator_and_status_do_not_bind_a_diagnostic_context(self):
        diag.uninstall()
        case = receiver.ImageReceiverTests()
        case.setUp()
        self.addCleanup(case.tearDown)
        f = waiting.ImageWaitingTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        with patch.object(diag, "bound", wraps=diag.bound) as bound:
            worker = case.make(case.write_png)
            self.assertTrue(worker.submit(dict(receiver.EVENT)))
            self.assertTrue(receiver.wait_until(lambda: case.events))
            f.ask()
            f.harness.route = "image_delegate"
            f.submit(f.msg(waiting.CONTINUATION, quoted=True))
            self.assertEqual(len(f.f.backend.images), 1)
            bound.assert_not_called()

    def test_cancel_at_dispatch_does_not_claim_a_client_call(self):
        f = waiting.fixtures.ImageSubjectScope()
        f.setUp()
        self.addCleanup(f.doCleanups)
        within = image_reply._within
        stops = []

        def stop_before_thread(work, timeout, stopped=None):
            if any(job.stage == "submitting" for job in f.f.plugin.image_reply._jobs.values()):
                stops.append(True)
                stopped.set()
            return within(work, timeout, stopped)

        with patch.object(image_reply, "_within", side_effect=stop_before_thread):
            f.send("/生图 一朵蓝花")
        self.assertEqual(stops, [True])
        self.assertFalse(f.draws)
        self.assertEqual(self.events("image.submit"), [])
        planned, = self.events("image.dispatch")
        self.assertEqual(planned["fields"]["action"], "submit")
        cancelled, = self.events("image.attempt_error")
        self.assertEqual(cancelled["fields"]["status"], "cancelled")
        self.assertEqual(cancelled["fields"]["link_ref"], planned["fields"]["link_ref"])
        end, = self.events("image.worker_end")
        self.assertEqual(end["fields"]["stage"], "cancelled")
        self.assertEqual(end["subject"], planned["subject"])
