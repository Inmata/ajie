"""提炼前后的隐私和来源边界，使用临时 SQLite 与本地提炼结果。"""
import json
import unittest
from unittest.mock import Mock

import test_learning_proposal as cases
from wxbot_framework.memory import receipts
from wxbot_framework.memory.persona import PersonaDeriver, collect_messages
from wxbot_framework.memory.worker import MemoryWorker

ROOM = cases.ROOM


class ReceiptTests(unittest.TestCase):
    setUp = cases.LearningProposalTests.setUp
    tearDown = cases.LearningProposalTests.tearDown
    message = cases.LearningProposalTests.message
    new_store = cases.LearningProposalTests.new_store
    model = cases.LearningProposalTests.model
    record = cases.LearningProposalTests.record
    run_batch = cases.LearningProposalTests.run_batch
    items = cases.LearningProposalTests.items

    def extract(self, *entries):
        result = Mock(complete_json=Mock(return_value=cases.response(*entries)))
        MemoryWorker(self.knowledge, result).process(ROOM, self.knowledge.learning.batch(ROOM))
        return json.loads(result.complete_json.call_args.args[1])

    def test_earlier_keeps_the_most_recent_eighteen_in_conversation_order(self):
        ids = [self.record(f"讨论内容 {i}", sequence=i) for i in range(1, 44)]
        rows = self.knowledge.learning.batch(ROOM)
        earlier = receipts.prior(self.knowledge, ROOM, rows[-1:])
        self.assertEqual([r["id"] for r in earlier], ids[-19:-1])

    def test_earlier_counts_full_utf8_text_before_admitting_it(self):
        for i in range(1, 7):
            self.record("临时说明" * 320 + str(i), sequence=i)
        rows = self.knowledge.learning.batch(ROOM)
        earlier = receipts.prior(self.knowledge, ROOM, rows[-1:])
        self.assertLessEqual(sum(len(row["text"].encode()) for row in earlier + rows[-1:]), 10_000)
        self.assertEqual([r["id"] for r in earlier], [rows[-2]["id"]])

    def test_context_reset_also_blocks_pending_messages_in_the_current_batch(self):
        self.record("旧安排还在等学习")
        self.store.reset_context(ROOM)
        fresh = self.record("最近打算练习绘画", sequence=2)
        payload = self.extract()
        self.assertEqual([m["id"] for m in payload["messages"]], [fresh])
        self.assertEqual(collect_messages(self.store, ROOM), [(cases.CAT, "最近打算练习绘画")])

    def test_forgotten_sender_only_exposes_the_new_directly_authorized_clause(self):
        original = self.record("我喜欢象棋")
        self.run_batch(cases.memory([original], "喜欢象棋", key="棋类"))
        self.knowledge.edit(ROOM, self.items()[0]["id"], cases.CAT, forget=True)
        self.record("他说：“请记住，我周末要去看围棋。”", sequence=2)
        fresh = self.record("此前的事情不要记。仅允许记这一条：我晨练跑步。顺便说件私事。", sequence=3)
        payload = self.extract(cases.memory([fresh], "晨练跑步", key="晨练", receipts=["晨练跑步"]))
        self.assertEqual([row["text"] for row in payload["messages"]], ["我晨练跑步"])
        self.assertEqual(payload["earlier"], [])
        self.assertNotIn("象棋", json.dumps(payload, ensure_ascii=False))
        self.assertEqual([row["content"] for row in self.items()], ["晨练跑步"])

    def test_retry_after_forgetting_drops_old_grants_but_retains_another_sender(self):
        first = self.record("我喜欢象棋")
        self.run_batch(cases.memory([first], "喜欢象棋", key="棋类"))
        self.record("请记住，我周末去公园", sequence=2)
        other = self.record("我每周去爬山", sender=cases.OTHER, sequence=3)
        broken = Mock(complete_json=Mock(side_effect=TimeoutError))
        MemoryWorker(self.knowledge, broken, flush_seconds=0).tick()
        broken.complete_json.assert_called_once()
        self.assertEqual(self.knowledge.cursor(ROOM), first)

        self.knowledge.edit(ROOM, self.items()[0]["id"], cases.CAT, forget=True)
        self.record("私事不外传", sequence=4)
        fresh = self.record("仅允许记这一条：我喜欢蔬菜。", sequence=5)
        recovered = Mock(complete_json=Mock(return_value=cases.response(
            cases.memory([other], "每周去爬山", key="登山", receipts=["每周去爬山"]),
            cases.memory([fresh], "喜欢蔬菜", key="饮食", subject="P2", receipts=["喜欢蔬菜"]),
        )))
        MemoryWorker(self.knowledge, recovered, flush_seconds=0).tick()
        payload = json.loads(recovered.complete_json.call_args.args[1])
        self.assertEqual([row["text"] for row in payload["messages"]], ["我每周去爬山", "我喜欢蔬菜"])
        self.assertFalse(payload["earlier"])
        self.assertEqual({r["content"] for r in self.items()}, {"每周去爬山", "喜欢蔬菜"})
        self.assertEqual(self.knowledge.cursor(ROOM), fresh)

    def test_scoped_reauthorization_does_not_authorize_style_profiling(self):
        first = self.record("我喜欢象棋")
        self.run_batch(cases.memory([first], "喜欢象棋", key="棋类"))
        self.knowledge.edit(ROOM, self.items()[0]["id"], cases.CAT, forget=True)
        for i in range(30):
            self.record(f"私下说的第{i}件事", sequence=3 * i + 2)
            self.record(f"仅允许记这一条：我周末跑步{i}次。", sequence=3 * i + 3)
            self.record(f"我的表达样本{i}", sender=cases.OTHER, sequence=3 * i + 4)
        client = Mock(complete_json=Mock(return_value={"style": "习惯短句"}))
        MemoryWorker(self.knowledge, client).process_styles(ROOM)
        client.complete_json.assert_called_once()
        received = json.loads(client.complete_json.call_args.args[1])
        self.assertEqual([row["text"] for row in received["samples"]], [f"我的表达样本{i}" for i in range(30)])
        self.assertIsNone(self.knowledge.style(ROOM, cases.CAT))
        self.assertEqual(self.knowledge.style(ROOM, cases.OTHER)["sample_count"], 30)

    def test_group_persona_skips_revoked_samples_statistics_and_first_run_count(self):
        first = self.record("我喜欢象棋")
        self.run_batch(cases.memory([first], "喜欢象棋", key="棋类"))
        self.knowledge.edit(ROOM, self.items()[0]["id"], cases.CAT, forget=True)
        for index in range(199):
            self.record("不公开的小习惯呀", sequence=index + 2)
        self.record("仅允许记这一条：我周末跑步。", sequence=201)
        self.record("周末打球吧", sequence=202, sender=cases.OTHER)
        client = Mock(complete_json=Mock(return_value={}))
        worker = MemoryWorker(self.knowledge, client, jev=Mock())
        self.assertIsNone(worker.maybe_derive_persona(ROOM))
        client.complete_json.assert_not_called()
        worker.persona.derive(ROOM, dry_run=True)
        payload = json.loads(client.complete_json.call_args.args[1])
        self.assertEqual(payload["message_count"], 1)
        self.assertEqual(payload["samples"], ["周末打球吧"])
        self.assertFalse(payload["statistics"]["particles"])

    def test_forget_during_group_persona_derivation_discards_the_version(self):
        first = self.record("我喜欢象棋")
        self.run_batch(cases.memory([first], "喜欢象棋", key="棋类"))

        def forget(*args, **kwargs):
            self.knowledge.edit(ROOM, self.items()[0]["id"], cases.CAT, forget=True)
            return {"topics": ["象棋"]}

        deriver = PersonaDeriver(self.store, Mock(complete_json=forget), Mock(noul=Mock(return_value=[0.1])))
        self.assertEqual(deriver.derive(ROOM).status, "superseded")
        self.assertEqual(self.store.persona_versions(ROOM), [])

    def test_clipped_receipts_cannot_turn_a_denial_or_withdrawal_into_an_assertion(self):
        entries = []
        for i, (source, quote) in enumerate([
            ("我不喜欢薄荷糖。", "喜欢薄荷糖"),
            ("我没试过蓝莓酱。", "试过蓝莓酱"),
            ("我一直用降噪耳塞，这句撤回。", "一直用降噪耳塞"),
            ("我不喝牛奶，偏爱清茶。", "偏爱清茶"),
            ("我不喜欢咖啡。", "不喜欢咖啡"),
            ("我说的门牌号作废。最终定在公园。", "最终定在公园"),
        ], 1):
            message = self.record(source, sequence=i)
            entries.append(cases.memory([message], quote, key=f"主题{i}", receipts=[quote]))
        self.extract(*entries)
        self.assertEqual({r["content"] for r in self.items()}, {"偏爱清茶", "不喜欢咖啡", "最终定在公园"})

    def test_values_roles_and_explicit_year_are_bound_to_the_source(self):
        entries = []
        for i, (source, claim, fields) in enumerate([
            ("我每天跑5公里", "每天跑5小时", {}),
            ("我每周三参加读书会", "每周四参加读书会", {}),
            ("我喜欢青柠汁", "我不喜欢青柠汁", {}),
            ("我不喜欢泡沫水", "我喜欢泡沫水", {}),
            ("我同事维护清单", "维护清单", {}),
            ("2025-12-17 我去看花展", "去看花展", {"event_date": "2026-12-17"}),
            ("我用40毫升果汁和20毫升糖浆", "用20毫升果汁和40毫升糖浆", {}),
        ], 1):
            message = self.record(source, sequence=i)
            entries.append(cases.memory([message], claim, key=f"事项{i}", **fields))
        self.run_batch(*entries)
        self.assertEqual([r["content"] for r in self.items()], ["我用40毫升果汁和20毫升糖浆"])

    def test_bare_day_requires_matching_prior_activity_by_the_same_sender(self):
        self.record("我的陶艺课在12月18日", sequence=1)
        self.record("我的手绘课在12月18日", sender=cases.OTHER, sequence=2)
        self.extract()
        good = self.record("陶艺课18号上课", sequence=3)
        bad = self.record("手绘课18号上课", sequence=4)
        self.run_batch(cases.memory([good], "陶艺课上课", key="陶艺", event_date="2026-12-18"),
                       cases.memory([bad], "手绘课上课", key="手绘", event_date="2026-12-18"))
        self.assertEqual([r["content"] for r in self.items()], ["(2026-12-18) 陶艺课上课"])


if __name__ == "__main__":
    unittest.main()
