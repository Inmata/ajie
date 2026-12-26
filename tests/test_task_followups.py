"""Drive real ingress with offline services. Historic broad votes, simulated focused votes."""
from dataclasses import replace
import json
from types import SimpleNamespace
import unittest

import test_image_waiting as waiting
import test_song_request as songs
from support.media import bind_media
from wxbot_framework.app.ingress import MessageIngress
from wxbot_framework.memory.knowledge import KnowledgeStore
from wxbot_framework.integrations.voice_encode import prepare_voice
from wxbot_framework.messaging.ordering import MessageWatermarks
from wxbot_framework.sdk import Message


def distribution(options, **votes):
    rest = (1 - sum(votes.values())) / max(1, len(options) - len(votes))
    return {key: votes.get(key, rest) for key in options}


class DrawingFollowups(unittest.TestCase):
    def setUp(self):
        case = self.case = waiting.ImageWaitingTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.f = case.f
        self.f.songs = songs.Songbook(self.f.root)
        bind_media(self.f.ctx, songs=self.f.songs)
        self.addCleanup(self.f.songs.stopped.set)
        self.next = {"image_provide": .297682, "text": .249843, "image_new": .148836}
        self.intent, self.detail, self.authority = .955, {"provide": .909}, .756394
        self.focus = []
        original = self.f.ctx._jev.choices

        def judge(state, questions, **kw):
            result = original(state, questions, **kw)
            if "next" not in questions or "当前等待用户回答的生图任务" not in state:
                return result
            result["next"] = distribution(questions["next"][1], **self.next)
            result["authority"] = distribution(questions["authority"][1], yes=self.authority)
            if "image_detail" in questions:
                self.focus.append((questions["image_detail"][1], state["当前等待用户回答的生图任务"]))
                result["image_resume"] = distribution(questions["image_resume"][1], yes=self.intent)
                result["image_detail"] = distribution(questions["image_detail"][1], **self.detail)
            return result

        self.f.ctx._jev.choices = judge

    def ask(self):
        self.case.harness.spoken = "这次是画叫这个名字的群友，还是真马？"
        self.case.plan.side_effect = [{"澄清问题": "你说的“煞笔马”具体是指哪位群友，还是指一匹马？"},
                                      {"绘图指令": "画一匹煞笔马"}]
        self.case.ask(command="@a姐\u2005/生图 煞笔马")
        self.job, = self.f.drawing._jobs.values()

    def send(self, text, **opts):
        message = self.case.msg(text, **opts)
        self.case.submit(message)
        return message

    def assert_resumed(self, *answers):
        self.assertEqual(len(self.f.backend.images), 1)
        job, = self.f.drawing._jobs.values()
        self.assertEqual(job.source_id, self.job.source_id)
        self.assertEqual(job.prompt, self.job.prompt)
        self.assertIn("煞笔马", job.prompt)
        self.assertEqual("\n".join(job.revisions), "\n".join(answers))
        self.assertEqual(self.case.harness.draws[0][1], ())

    def test_animals_answer_the_pending_subject_not_a_new_image(self):
        self.ask()
        self.send("@a姐\u2005画一匹煞笔马")
        self.assert_resumed("画一匹煞笔马")
        self.assertIn("真马", self.focus[-1][1]["机器人追问"])

    def interrupt(self):
        owner = self.case.harness.author
        self.f.members.remember_wechat_name(owner, "小许", room=waiting.ROOM)
        self.ask()
        rival = self.case.msg("@小许，昨天你说的那家店在哪儿？", sender="wxid_other")
        self.case.submit(replace(rival, data={**rival.data, "at_members": [owner]}))

    def test_readdressing_bot_after_another_member_asks_the_owner_a_question(self):
        self.interrupt()
        self.send("@a姐\u2005画一匹煞笔马")
        self.assert_resumed("画一匹煞笔马")

    def test_strong_direct_answer_after_interruption_still_resumes(self):
        self.interrupt()
        self.next = {"image_provide": .955}
        self.send("@a姐\u2005画一匹煞笔马")
        self.assert_resumed("画一匹煞笔马")

    def test_answer_to_interruption_is_not_an_image_request(self):
        self.interrupt()
        self.next = {"image_provide": .955}
        self.send("在观前街")
        self.assertFalse(self.f.backend.images)
        self.assertFalse(self.case.harness.draws)

    def test_real_subject_collision_still_rechecks_the_person_vs_animal(self):
        self.case.harness.subject = "unknown"
        self.f.knowledge.entity(waiting.ROOM, "小马", pinned=True)
        self.send("@a姐\u2005画一张小马的照片")
        self.case.ack()
        job, = self.f.drawing._jobs.values()
        self.assertTrue(job.subject_question)
        self.case.harness.subject = "independent"
        self.send("@a姐\u2005画一匹小马")
        self.assertEqual(len(self.case.harness.draws), 1)
        prompt, refs = self.case.harness.draws[0]
        self.assertIn("小马的照片", prompt)
        self.assertIn("画一匹小马", prompt)
        self.assertEqual(refs, ())

    def unresolved(self):
        self.ask()
        self.detail = {"provide": .54, "other": .46}
        first = self.send("@a姐\u2005画一匹煞笔马")
        self.assertEqual(self.f.backend.images, [])
        self.next = {"image_provide": .474294, "text": .177585}
        self.authority = .717323
        self.detail = {"confirm": .94}
        return first

    def test_confirm_last_unresolved_input_carries_only_that_owners_answer(self):
        self.unresolved()
        self.case.harness.route = "silent"
        self.send("画只蓝色的猫", sender="wxid_bystander")
        self.send("@a姐\u2005刚才那个")
        self.assert_resumed("画一匹煞笔马", "刚才那个")

    def test_recalling_the_unresolved_answer_blocks_confirmation(self):
        first = self.unresolved()
        number = first.data["native_message_id"]
        self.case.submit(replace(self.case.msg(f"<revokemsg><newmsgid>{number}</newmsgid></revokemsg>"),
                                 type=10002))
        self.send("@a姐\u2005刚才那个")
        self.assertFalse(self.f.backend.images)
        self.assertTrue(self.focus)
        self.assertNotIn("confirm", self.focus[-1][0])

    def test_intervening_owner_topic_is_not_a_confirmable_drawing_instruction(self):
        self.unresolved()
        self.next = {"text": .97}
        self.intent, self.detail = .02, {"other": .94}
        self.send("@a姐\u2005苏州博物馆在哪？")
        self.next, self.detail, self.intent = {"image_provide": .474}, {"confirm": .96}, .96
        self.send("@a姐\u2005刚才那个")
        self.assertFalse(self.f.backend.images)
        self.assertTrue(self.focus)
        self.assertNotIn("confirm", self.focus[-1][0])

    def test_delegating_the_design_does_not_drop_the_original_prompt(self):
        self.case.harness.spoken = "小狐狸吃生鱼片，你想怎么画？"
        self.case.ask(command="@a姐\u2005/生图 小狐狸爱吃生鱼片")
        self.next = {"image_delegate": .44, "text": .19}
        self.detail = {"delegate": .92}
        self.send("随便画")
        self.assertEqual(len(self.f.backend.images), 1)
        payload = json.loads(self.case.plan.call_args.args[1])["任务"]
        self.assertIn("小狐狸爱吃生鱼片", payload["本次请求"])
        self.assertEqual(["随便画"], payload["已收到的补充"])

    def test_uncertain_or_denied_or_wrong_recipient_is_not_consent(self):
        self.ask()
        self.intent = .55
        self.send("@a姐\u2005可能吧")
        self.intent, self.authority = .99, .01
        self.send("@a姐\u2005先别画")
        self.next = {"image_provide": .94}
        self.send("@a姐\u2005仅讨论画一匹马是什么意思")
        self.authority = .99
        self.case.harness.route = "silent"
        self.send("@a姐\u2005画一匹小马", sender="wxid_bystander")
        self.assertFalse(self.f.backend.images)
        self.assertIs(next(iter(self.f.drawing._jobs.values())), self.job)

    def test_unconfirmed_same_owner_answer_survives_a_busy_room(self):
        self.unresolved()
        self.bystanders()
        self.send("@a姐\u2005刚才那个")
        self.assert_resumed("画一匹煞笔马", "刚才那个")

    def test_unquoted_brief_answer_in_a_busy_room_still_uses_the_pending_contract(self):
        self.ask()
        self.bystanders()
        self.intent, self.authority = .02, .03
        self.send("只是举个例子，别画了")
        self.assertTrue(self.focus)
        self.assertEqual(len(self.f.backend.images), 0)

    def bystanders(self):
        for i in range(12):
            self.f.message(f"不相干的群聊 {i}", sender="wxid_else")

    def test_scoped_veto_even_when_general_action_is_confident(self):
        self.ask()
        self.next = {"image_provide": .965}
        self.intent, self.detail = .015, {"other": .925}
        self.send("@a姐\u2005我只是举个例子，别画了")
        self.assertEqual(len(self.f.backend.images), 0)

    def test_no_delegate_bypass_for_missing_reference(self):
        self.case.harness.spoken = "你说的是哪张原图？"
        self.case.ask(command="@a姐\u2005/生图 按原图改成水彩", image_quote=True)
        self.detail = {"delegate": .99}
        self.next = {"image_delegate": .46}
        self.send("@a姐\u2005随便画")
        self.assertFalse(self.f.backend.images)
        self.assertFalse(self.focus)


class SongFollowups(unittest.TestCase):
    def setUp(self):
        self.f = f = songs.SongTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.write_songs(["担忧畜生的排名", "雨爱"])
        f.writer.return_value = "【文字】点歌可以指定清唱还是带伴奏。"
        f.plugin.aliases = ("a姐",)
        f.set_context_route("text")
        f.backend.send_at_text = lambda room, text, *_: f.backend.send_text(room, text)
        f.ctx._knowledge = KnowledgeStore(f.members)
        f.ctx._knowledge.initialize()

        def legacy(state, qs, **kw):
            if "当前艾特正文" in state and "唱" in state["当前艾特正文"]:
                return [.03, .04, .74, .17, .07]
            return [.72 if "合成一次答复" in q["true"] else .01 for q in qs]

        f.ctx._jev.noul = legacy
        self.queue = []
        self.ingress = MessageIngress(SimpleNamespace(config={}, members=f.members,
            plugins=SimpleNamespace(capture=MessageWatermarks().capture, dispatch=self.queue.append,
                                    is_active=lambda _: False)))

    def enter(self, text):
        self.f.sequence += 1
        msg = Message("@a姐\u2005" + text, songs.ROOM, sender_id="wxid_member", is_group=True,
                      session_id=self.f.backend.session_id, sequence=self.f.sequence,
                      data={"native_message_id": str(200001 + self.f.sequence), "at_members": ["wxid_robot"]})
        self.ingress.submit(msg)
        return self.queue[-1]

    def dispatch(self):
        for msg in self.queue:
            self.f.plugin.on_message(msg, self.f.ctx)
        self.queue.clear()

    def test_accompaniment_is_not_merged_into_an_inflight_format_question(self):
        self.enter("我忘了啥格式行不")
        order = self.enter("唱担忧畜生的排名 带伴奏")
        self.dispatch()
        self.assertFalse(self.f.members.turns.merged(order))
        self.assertEqual([1000], [prepare_voice(clip)[1] for _, clip in self.f.backend.voices])

    def test_complete_song_request_after_format_question_uses_this_turn_style(self):
        self.enter("点歌怎么带伴奏？")
        self.dispatch()
        self.enter("带伴奏唱《雨爱》")
        self.dispatch()
        self.enter("唱雨爱")
        self.dispatch()
        self.assertEqual([1000, 500], [prepare_voice(clip)[1] for _, clip in self.f.backend.voices])

    def test_variants_and_punctuation_survive_inflight_format_discussion(self):
        for request, duration in (("唱雨爱，带伴奏", 1000), ("唱《雨爱》，带伴奏", 1000),
                                  ("唱雨爱 加伴奏", 1000), ("唱雨爱不要伴奏", 500),
                                  ("唱《雨爱》 伴奏", 1000), ("唱雨爱 伴奏", 1000),
                                  ("唱雨爱，不要带伴奏", 500), ("唱雨爱 带伴奏～", 1000),
                                  ("唱雨爱，不要清唱", 1000),
                                  ("来一首雨爱", 500), ("来首雨爱，清唱版", 500),
                                  ("加上伴奏唱一首雨爱", 1000)):
            with self.subTest(request=request):
                self.f.backend.voices.clear()
                self.enter("我忘了啥格式行不")
                order = self.enter(request)
                self.dispatch()
                self.assertFalse(self.f.members.turns.merged(order))
                self.assertEqual([duration], [prepare_voice(clip)[1] for _, clip in self.f.backend.voices])

    def test_common_verbs_and_matching_titles_do_not_authorize_media(self):
        self.f.write_songs(["北京", "外卖", "假"])
        for text in ("我忘了啥格式行不", "来北京", "点外卖", "放假"):
            self.enter(text)
            self.dispatch()
        self.assertEqual(len(self.f.backend.voices), 0)

    def test_discussing_format_or_title_is_not_permission(self):
        for text in ("唱《雨爱》 带伴奏是什么格式？", "雨爱", "别唱雨爱", "示例：唱雨爱 带伴奏"):
            self.enter(text)
            self.dispatch()
        legacy = self.f.ctx._jev.noul
        self.f.set_context_route("text", authorized=False)
        self.f.ctx._jev.noul = legacy
        self.enter("唱雨爱 带伴奏")
        self.dispatch()
        self.assertEqual(len(self.f.backend.voices), 0)
