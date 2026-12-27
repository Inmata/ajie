"""使用临时库验证现场取样、分组和回放的边界。"""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import unittest

from eval.field import body, freeze, load, replay_groups, summarize
from tools.acceptance.run import schedule
from support.recyclable_tempdir import RecyclableTemporaryDirectory


class FieldTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE messages(id INTEGER PRIMARY KEY, account, room, sender_id, text, received_at,
                is_self, bot_generated, context_message_id, context_kind, reply_to);
            CREATE TABLE reply_receipts(id INTEGER PRIMARY KEY, account, room, source_id, output, kind, status, created_at);
        """)
        self.index = {"history": []}

    def add(self, source, second, text, speaker="a", *, outer=False, reply_to=0, purposes=("answer",), room="r"):
        at = (datetime(2026, 1, 2, tzinfo=timezone.utc) + timedelta(seconds=second)).isoformat()
        self.db.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,0,0,?,'',?)",
                        (source, "bot", room, speaker, text if outer else "@甲\u2005" + text, at, str(source), reply_to))
        if outer:
            return
        events = []
        for i, role in enumerate(purposes):
            receipt_id = 10 * source + i
            self.db.execute("INSERT INTO reply_receipts VALUES(?,?,?,?,?,'text','submitted',?)",
                            (receipt_id, "bot", room, source, "当时交付的正文", at))
            events.append(dict(id=receipt_id, kind="text", status="submitted", created_at=at, purpose=role, ordinal=i))
        self.index["history"].append(dict(id=source, at=at, direct=True, events=events))

    def test_keeps_interleaving_bare_mention_and_failed_request_in_the_denominator(self):
        self.add(1, 0, "你还记得我说的没")
        self.add(2, 3, "啥啊", outer=True)
        self.add(3, 18, "AI能接这个吗", "b", purposes=("progress", "answer"))
        self.add(4, 138, "", purposes=())
        self.add(5, 259, "好嘛")
        sections = freeze(self.index, [], load(self.db, self.index))
        first, second = sections["holdout"]
        self.assertEqual([r["speaker"] for r in first], [1, 2, 1])
        self.assertEqual([r["source_id"] for r in first[1]["snapshot"]], [1, 2])
        self.assertNotIn("当时交付的正文", str(first[0]["snapshot"]))
        self.assertEqual(summarize([first, second]), {
            "条数": 4, "空艾特": 1, "不超过八字": 4, "无常用标点": 4, "含英文字母": 1, "重复原句": 0,
            "换行": 0, "方括号表情": 0, "项目符号": 0, "加号": 0,
            "片段": 2, "多人交错": 1, "有后续": 1, "有提示": 1, "未见正文": 1})
        self.assertEqual([c["source_id"] for c in replay_groups([first, second])], [5])
        self.assertEqual(body("@机器人"), "")
        self.assertEqual(body("@机器人 那刚才呢"), "那刚才呢")

    def test_old_context_quote_repetition_and_followups_never_cross_into_holdout(self):
        self.add(1, 0, "大佬细说")
        self.add(2, 5, "刚才那个")
        self.add(3, 160, "接这个", reply_to=2)
        self.add(4, 300, "接这个？")
        self.add(5, 440, "留着待测")
        self.add(6, 450, "刚才这个？", "b", reply_to=5)
        self.add(7, 600, "新素材", outer=True)
        self.add(8, 601, "你怎么看", reply_to=7)
        seen = [{"source_id": 8, "snapshot": [{"source_id": 1}]}]
        sections = freeze(self.index, seen, load(self.db, self.index))
        self.assertEqual([[x["source_id"] for x in group] for group in sections["holdout"]], [[5, 6]])
        dependent = sections["development"][-1][0]
        self.assertEqual([x["source_id"] for x in dependent["snapshot"]], [7])
        self.assertEqual(dependent["reply_to"], 7)

    def test_reviewed_dialogue_followups_and_linked_questions_become_development(self):
        from eval.field import reviewed_sources

        self.add(1, 0, "姐来一下")
        self.add(2, 5, "这是谁", "b")
        self.add(3, 180, "这是谁？")
        self.add(4, 350, "换个问法", reply_to=3)
        self.add(5, 520, "下一个话题")
        groups = freeze(self.index, [], load(self.db, self.index))["holdout"]
        base = Path(self.enterContext(RecyclableTemporaryDirectory()))
        (base / "holdout.jsonl").write_text("".join(json.dumps(g) + "\n" for g in groups), encoding="utf8")
        (base / "review-sample.json").write_text(json.dumps([[q["case_id"] for q in groups[0]]]), encoding="utf8")
        self.db.rollback()
        used = reviewed_sources(base)
        self.assertEqual(used, {1, 2})
        result = freeze(self.index, [], load(self.db, self.index), used)
        self.assertEqual([[r["source_id"] for r in g] for g in result["development"]], [[1, 2], [3], [4]])
        self.assertEqual([[r["source_id"] for r in g] for g in result["holdout"]], [[5]])

    def test_history_separates_rooms_and_keeps_both_halves_of_a_conversation(self):
        self.add(1, 0, "先说你")
        self.add(2, 10, "别扯我", "b")
        self.add(3, 11, "说啥呢", room="s")
        groups = freeze(self.index, [], load(self.db, self.index))["holdout"]
        records = replay_groups(groups)
        self.assertEqual([r["cohort"] for r in records], ["history"] * 3)
        self.assertEqual(records[0]["room"], records[1]["room"])
        self.assertNotEqual(records[0]["room"], records[2]["room"])
        self.assertFalse(records[2]["snapshot"])
        batches = list(schedule(records, 1))
        self.assertTrue(any(records[0] in g and records[1] in g for _, _, g, _ in batches))
        self.assertEqual([r["source_id"] for _, _, g, _ in batches for r in g], [1, 2, 3])

    def test_selects_whole_unread_scenes_across_time_without_looking_at_words_or_results(self):
        from eval.field import review_sample
        groups = [[dict(speaker=1)] for _ in range(71)]
        groups += [[dict(speaker=1), dict(speaker=1)] for _ in range(17)]
        groups += [[dict(speaker=1), dict(speaker=2), dict(speaker=1)] for _ in range(22)]
        picked = review_sample(groups)
        self.assertEqual([sum(len(g) == n for g in picked) for n in (1, 2, 3)], [21, 5, 6])
        self.assertEqual(len({id(g) for g in picked}), 32)
        self.assertIs(picked[0], groups[1])
        self.assertIs(picked[-1], groups[-2])
        self.assertEqual(review_sample(groups[:3]), groups[:3])

    def test_wrong_source_cannot_take_credit_for_a_reply(self):
        self.add(1, 0, "在吗")
        self.db.execute("UPDATE reply_receipts SET source_id=2")
        with self.assertRaisesRegex(ValueError, "回执"):
            load(self.db, self.index)

    def test_late_arrival_does_not_reveal_a_future_message(self):
        self.add(1, 0, "前情")
        self.add(2, 36, "迟到的下一句", outer=True)
        self.add(3, 12, "哪句")
        self.assertEqual([r["source_id"] for r in load(self.db, self.index)[1]["snapshot"]], [1])


class GroupReplayTests(unittest.TestCase):
    def test_import_uses_the_same_numbered_receipts_as_the_report(self):
        from eval.from_replay import response
        from tools.acceptance.gateway import HELIUM_LOW
        from tools.acceptance.report import build_report
        model = dict(kind="model", purpose="写回复", status="ok", model=HELIUM_LOW.model,
                     provider="agy-tui", served_model=HELIUM_LOW.model, reasoning_effort=HELIUM_LOW.effort,
                     response_id="fixture", pinned_route=True, gateway_tries="1", usage_source="response",
                     at_ns=1_000_000)
        rows = [dict(kind="ingress", at_ns=0), model]
        for i, text in enumerate(("门口集合。", "带上水杯。"), 1):
            part = dict(delivery_id=i, purpose="answer", medium="text", body=text)
            rows.append(dict(kind="submitted", at_ns=i*3_000_000, **part))
            rows.append(dict(kind="received", at_ns=i*3_000_000+1_000_000, verified=True, **part))
        rows.extend([dict(rows[3], at_ns=8_000_000), dict(kind="end", at_ns=9_000_000, expectation=2)])
        rows = [dict(e, cohort="synthetic") for e in rows]
        observation = build_report({"case": rows}, {})["pairs"][0]["baseline"]
        result = response(observation, rows)
        self.assertEqual([e["text"] for e in result["events"]], ["门口集合。", "带上水杯。"])
        self.assertEqual(result["evidence"], ["receipt"])
        invoked = dict(kind="stage", stage="模拟搜索未返回内容", status="empty", cohort="synthetic",
                       at_ns=500_000, query="内部材料不进入评审包")
        trial = [rows[0], dict(invoked, stage="判断语音偏好"), invoked, *rows[1:]]
        shown = response(build_report({"case": trial}, {})["pairs"][0]["baseline"], trial)
        self.assertEqual(shown["events"], [
            dict(kind="tool", stage="模拟搜索未返回内容", at_ms=0.5, verified=True),
            *result["events"],
        ])
        self.assertEqual(shown["evidence"], ["receipt", "tool"])
        rows.pop(5)
        with self.assertRaisesRegex(ValueError, "收件分段"):
            response(observation, rows)

    def test_route_retake_replaces_the_whole_pair_only_and_rechecks_the_account(self):
        from hashlib import sha256
        from unittest.mock import patch
        from eval.from_replay import replay_inputs
        from tools.acceptance.gateway import HELIUM_LOW
        from tools.acceptance.run import retake_cases

        base = Path(self.enterContext(RecyclableTemporaryDirectory()))
        audit = dict(valid=False, sides={"baseline": {"unverified_cases": ["A-2"]},
                                       "candidate": {"unverified_cases": []}})
        prompts = [dict(case_id=k, cohort="synthetic", body=k) for k in ("A-1", "A-2", "B-1")]
        repeat = retake_cases(prompts, audit)
        self.assertEqual(repeat, prompts[:2])
        self.assertFalse(retake_cases(prompts, {"valid": True}))
        self.assertFalse(retake_cases([dict(prompts[0], cohort="history")], audit))

        bills = []
        def capture(label, questions, verdict, version="candidate"):
            path = base / label
            (path / "report").mkdir(parents=True)
            manifest = json.dumps(dict(schema=1, cases=questions)).encode()
            (path / "synthetic-1.json").write_bytes(manifest)
            runs = []
            for side in ("baseline", "candidate"):
                leg = "synthetic-1-" + side
                (path / leg).mkdir()
                runs.append(dict(leg=leg, live_gateway=True, recorded_response=False, offline_http_fixture=False,
                                 commit=version if side == "candidate" else side, batch_size=1,
                                 manifest_sha256=sha256(manifest).hexdigest()))
                with (path / leg / "events.jsonl").open("w", encoding="utf8") as stream:
                    for q in questions:
                        rid = f"{label}-{side}-{q['case_id']}"
                        bills.append(dict(response_id=rid, status="200", requested_model=HELIUM_LOW.model,
                                          provider="agy-tui", served_model="gemini-helium", effort="low",
                                          tries="1", provider_key_id="same"))
                        print(json.dumps(dict(kind="model", case_id=q["case_id"], cohort="synthetic", status="ok",
                                             model=HELIUM_LOW.model, response_id=rid, pinned_route=True, at_ns=1)), file=stream)
            data = dict(route_audit=verdict, runs=runs, pairs=[])
            (path / "report/report.json").write_text(json.dumps(data), encoding="utf8")
            return path, data

        root, report = capture("first", prompts, audit)
        retry, _ = capture("retry", repeat, {"valid": True})
        with patch("eval.from_replay.billing_rows", return_value=bills):
            _, selected, _, _ = replay_inputs(root, report, [retry])
            for side, by_id in selected.items():
                for uid in ("A-1", "A-2", "B-1"):
                    source = "first" if uid == "B-1" else "retry"
                    self.assertEqual(by_id[uid][0]["response_id"], f"{source}-{side}-{uid}")
            bills[-1]["provider_key_id"] = "another"
            with self.assertRaisesRegex(ValueError, "账号"):
                replay_inputs(root, report, [retry])
            for label, cases, version, reason in (
                ("incomplete", repeat[1:], "candidate", "整段"),
                ("extra", prompts, "candidate", "整段"),
                ("new", repeat, "changed", "版本"),
                ("changed", [repeat[0], dict(repeat[1], body="换题")], "candidate", "不一致"),
            ):
                with self.subTest(label=label), self.assertRaisesRegex(ValueError, reason):
                    other, _ = capture(label, cases, {"valid": True}, version)
                    replay_inputs(root, report, [other])

    def test_roles_quote_and_bare_mentions_are_wire_data_not_answer_hints(self):
        from eval.group_chat import cases, requests, review_context
        from tools.acceptance.replay import native_message
        cards = {case["id"]: case for case in cases()}
        outbound = list(requests())
        self.assertEqual(len({r["case_id"] for r in outbound}), sum(len(c["chat"]) for c in cards.values()))
        self.assertEqual(len({r["room"] for r in outbound}), len(cards))
        empty = next(r for r in outbound if not r["body"])
        self.assertTrue(native_message(empty, 1, "offline").data["is_at_self"])
        cited = next(r for r in outbound if r.get("reply_to"))
        message = native_message(cited, 2, "offline")
        self.assertEqual(message.data["quote"]["text"], cited["snapshot"][0]["text"])
        for key, case in cards.items():
            selected = [r for r in outbound if r["case_id"].startswith(key + "-")]
            roles = {}
            for r, (speaker, line) in zip(selected, case["chat"], strict=True):
                self.assertEqual(roles.setdefault(speaker, r["sender"]), r["sender"])
                self.assertEqual(r["body"], line)
                self.assertNotIn("expect", r)
                self.assertNotIn("avoid", r)
            self.assertEqual(len(set(roles.values())), len(roles))
            inserted = [(i, m["sender"], m["text"]) for i, r in enumerate(selected[1:], 2) for m in r["snapshot"]]
            self.assertEqual(len(inserted), len(case["between"]))
            for (i, actor, line), (turn, sender, text) in zip(case["between"], inserted):
                self.assertEqual((turn, roles.setdefault(actor, sender), text), (i, sender, line))
                self.assertIn(f"{actor}（插话）：{line}", review_context(case)["turns"][i-1])
            self.assertTrue(review_context(case)["turns"][0].startswith(case["chat"][0][0] + "："))
        one, two = [g for _, _, g, _ in schedule(outbound, 1)]
        self.assertFalse({r["room"] for r in one} & {r["room"] for r in two})

    def test_field_replay_inserts_only_visible_messages_between_the_right_turns(self):
        from datetime import datetime
        from eval.group_chat import cases, requests, sequence
        rows = list(requests())
        busiest = max(cases(), key=lambda c: len(c["between"]))
        self.assertEqual(len(busiest["between"]), 23)
        crowd = [r for r in rows if r["case_id"].startswith(busiest["id"] + "-")]
        _, (speakers, interleaved) = sequence(crowd)
        self.assertEqual(len(set(speakers + [speaker for _, speaker in interleaved])), 5)
        for case in cases():
            group = [r for r in rows if r["case_id"].startswith(case["id"] + "-")]
            gaps, (_, side) = sequence(group)
            self.assertEqual(gaps, case["gaps"])
            self.assertEqual(len(side), len(case["between"]))
            for a, b in zip(group, group[1:]):
                for row in b["snapshot"]:
                    self.assertLess(datetime.fromisoformat(a["arrived_at"]), datetime.fromisoformat(row["received_at"]))
                    self.assertLess(datetime.fromisoformat(row["received_at"]), datetime.fromisoformat(b["arrived_at"]))
                    self.assertFalse(row["is_self"])
                    self.assertNotIn("expect", row)

    def test_local_comparison_rejects_smoothed_out_style_even_if_totals_match(self):
        from eval.group_chat import check_sources, requests
        from itertools import groupby

        rows = []
        links = []
        for key, group in groupby(requests(), key=lambda q: q["case_id"].rsplit("-", 1)[0]):
            entries = [dict(reply_to=0) | q for q in group]
            links.append({"id": key, "sources": [q["source_id"] for q in entries]})
            rows.append(entries)
        first = rows[0][0]
        second = next(q for g in rows for q in g if not q["body"])
        first["body"], second["body"] = second["body"], first["body"]
        base = Path(self.enterContext(RecyclableTemporaryDirectory()))
        (base / "adaptation.json").write_text(json.dumps(links), encoding="utf8")
        (base / "development.jsonl").write_text("".join(json.dumps(g) + "\n" for g in rows), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "特征与原轮不符"):
            check_sources(base)

    def test_local_profile_keeps_multipart_messages_and_wechat_faces(self):
        from eval.field import profile
        from eval.group_chat import requests

        turns = {q["case_id"]: q["body"] for q in requests()}
        long_message = turns["GRP107-1"]
        self.assertEqual(len(long_message.splitlines()), 5)
        self.assertEqual(profile([long_message])["项目符号"], 5)
        self.assertGreater(len(long_message), 500)
        self.assertNotEqual(profile([long_message]), profile([long_message.replace("\n", " ")]))
        self.assertEqual(profile([turns["GRP48-1"]])["方括号表情"], 8)
        self.assertEqual(profile([turns["GRP105-1"]])["加号"], 18)

    def test_reserved_group_sample_is_separate_and_retains_the_frozen_turn_mix(self):
        from eval.field import profile
        from eval.group_chat import cases, requests, sequence

        cards = list(cases("holdout"))
        messages = list(requests("holdout"))
        development = {c["id"] for c in cases()}
        self.assertEqual(len(cards), 28)
        media = {c["id"] for c in cards if c.get("media")}
        self.assertEqual(media, {"GRPH112", "GRPH115", "GRPH121"})
        self.assertFalse(any(r["case_id"].split("-")[0] in media for r in messages))
        self.assertEqual(sum(len(c["turns"]) for c in cards), 48)
        self.assertEqual(len(development), 124)
        self.assertFalse(development & {c["id"] for c in cards})
        self.assertEqual(len({r["case_id"] for r in messages}), 43)
        self.assertEqual(sum(bool(r.get("reply_to")) for r in messages), 4)
        self.assertEqual(sum(len(c["between"]) for c in cards), 11)
        self.assertEqual(profile([r["body"] for r in messages]), {
            "条数": 43, "空艾特": 2, "不超过八字": 17, "无常用标点": 29, "含英文字母": 7, "重复原句": 1,
            "换行": 0, "方括号表情": 6, "项目符号": 0, "加号": 0})
        for c in cards:
            if c["id"] in media:
                continue
            part = [r for r in messages if r["case_id"].startswith(c["id"] + "-")]
            self.assertEqual(c["split"], "holdout")
            self.assertEqual([r["body"] for r in part], c["turns"])
            gaps, (roles, side) = sequence(part)
            self.assertEqual(gaps, c["gaps"])
            self.assertEqual(len(side), len(c["between"]))
            for row in part:
                self.assertTrue({"expect", "avoid", "issue", "split"}.isdisjoint(row))

    def test_identity_and_group_chat_share_review_without_relaxing_the_scene(self):
        from eval.from_replay import replay_library
        from eval.group_chat import requests

        items = {r["case_id"]: r for r in requests() if r["case_id"].startswith("GRP14-")}
        items["SELF07-1"] = dict(case_id="SELF07-1", body="你谁啊", cohort="synthetic")
        library = replay_library(items)
        self.assertEqual(library["SELF07"]["turns"][0], items["SELF07-1"]["body"])
        self.assertEqual(library["GRP14"]["turns"][1], items["GRP14-2"]["body"])
        items["GRP14-1"]["sender"] = "另一位"
        with self.assertRaisesRegex(ValueError, "群聊前情"):
            replay_library(items)

    def test_roles_cannot_be_swapped_without_invalidating_replay(self):
        from eval.from_replay import convert
        from eval.group_chat import requests
        root = Path(self.enterContext(RecyclableTemporaryDirectory()))
        (root / "report").mkdir()
        (root / "synthetic-1-baseline").mkdir()
        (root / "synthetic-1-baseline/events.jsonl").write_text("")
        item = next(requests())
        item["sender"] = "wxid_test_other"
        manifest = dict(schema=1, cases=[item])
        run = dict(leg="synthetic-1-baseline", live_gateway=True, recorded_response=False,
                   offline_http_fixture=False, commit="base")
        report = dict(route_audit={"valid": True}, pairs=[{"case_id": item["case_id"]}], runs=[run])
        (root / "report/report.json").write_text(json.dumps(report))
        (root / "synthetic-1.json").write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "群聊前情"):
            convert(root, root / "out")
