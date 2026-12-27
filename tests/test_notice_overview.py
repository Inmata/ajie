"""合成实例、实际公告队列和只在内存收集文字的离线接收端。"""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
import unittest

from ajie.notices import overview
from ajie.settings import Settings
from wxbot_framework.app.announcements import AnnouncementQueue
from wxbot_framework.app.bootstrap import open_knowledge, startup_services
from wxbot_framework.app.runtime import BotApplication
from wxbot_framework.messaging.text_receipts import PendingText


BOT, OTHER = "wxid_notice_bot", "wxid_another"
ROOM, NEXT, OFF = "80001@chatroom", "80002@chatroom", "80003@chatroom"


class NoticeOverviewTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.store = Settings(self.root)
        self.data = self.store.apply(self.store.load()["revision"], {"wechat.account": BOT},
                                     groups=[{"id": room, "enabled": room != OFF} for room in (ROOM, NEXT, OFF)])

    def configure(self, *notices):
        self.data = self.store.apply(self.data["revision"], {"maintenance.announcements": list(notices)})

    def archive(self, options):
        directory = self.root / "resources"
        directory.mkdir(exist_ok=True)
        (directory / "archived_notices.json").write_text(json.dumps(options), "utf8")

    def test_pending_queue_preserves_order_without_creating_a_database(self):
        self.configure({"id": "two", "room": NEXT, "text": "  第一行\n第二行  "},
                       {"id": "one", "room": ROOM, "text": "另一群"})
        before = self.store.path.read_bytes()
        result = overview(self.store, self.data)
        self.assertEqual([row["id"] for row in result["items"]], ["two", "one"])
        self.assertEqual(result["items"][0], dict(id="two", room=NEXT, text="第一行\n第二行\n", status="pending",
                                                  updated_at=None, attempts=0, queued=True, source="configured"))
        self.assertEqual(result["archived"], 0)
        self.assertFalse(self.store.database.exists())
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_queue_can_be_removed_before_binding_an_account_without_showing_archives(self):
        store = Settings(self.root / "new")
        data = store.apply(store.load()["revision"], {"maintenance.announcements": [
            {"room": ROOM, "id": "later", "text": "先存到待发"}]}, groups=[{"id": ROOM, "enabled": True}])
        self.assertEqual([n["id"] for n in overview(store, data)["items"]], ["later"])
        data = store.apply(data["revision"], {"maintenance.announcements": []})
        self.assertFalse(overview(store, data)["items"])

    def test_preview_matches_the_queue_with_and_without_plugin_credits(self):
        self.configure({"id": "plain", "room": ROOM, "text": "  正文  "},
                       {"id": "signed", "room": NEXT, "text": "更新", "plugins": ["idiom_chain"]})
        captured = []

        def capture(room, text, *, expected_session):
            captured.append((room, text))
            return True

        app = BotApplication(Path(__file__).resolve().parents[1], self.store)
        self.addCleanup(app.members.close)
        app.service = SimpleNamespace(session_id="offline", send_text=capture)
        startup_services(app)
        preview = overview(self.store, self.data)["items"]
        self.assertFalse(captured)
        self.assertTrue(app.startup_notice.send())
        self.assertEqual(captured, [(item["room"], item["text"]) for item in preview])
        self.assertEqual(captured[0], (ROOM, "正文\n"))
        self.assertIn("idiom_chain：作者", captured[1][1])
        self.assertIn("Acetab", captured[1][1])
        rows = overview(self.store, self.data)["items"]
        self.assertEqual([(r["status"], r["attempts"]) for r in rows], [("sent", 1), ("sent", 1)])
        self.assertTrue(all(row["updated_at"] for row in rows))
        self.assertEqual(len(captured), 2)

    def test_history_and_archives_are_isolated_by_account_room_and_id(self):
        self.configure({"id": "current", "room": ROOM, "text": "下一条"})
        self.archive({"announcements": [
            {"id": "a", "room": ROOM, "text": "历史原文", "plugins": ["idiom_chain"]},
            {"id": "b", "room": NEXT, "text": "仅归档"},
            {"id": "a", "room": OFF, "text": "停用群正文"},
            {"id": "c", "room": ROOM, "text": "其他账号正文", "account": OTHER},
            {"id": "d", "room": ROOM, "text": "其他账号正文", "wechat_account": OTHER},
        ]})
        members, _ = open_knowledge(self.data, self.root, seed=False)
        with closing(members), members.connection() as db:
            db.executemany("INSERT INTO startup_notices VALUES(?,?,?,?,?)", [
                (BOT, ROOM, "a", "sent", "2026-01-03T12:00:00Z"),
                (BOT, NEXT, "a", "unknown", "2026-01-02T12:00:00Z"),
                (BOT, OFF, "off", "sent", "2026-01-03T12:00:00Z"),
                (OTHER, ROOM, "current", "sent", "2026-01-05T12:00:00Z"),
                (OTHER, ROOM, "foreign", "sent", "2026-01-06T12:00:00Z"),
            ])
            db.executemany("""INSERT INTO startup_notice_attempts
                (account,room,notice_id,run_id,status,attempted_at,updated_at) VALUES(?,?,'a','run','sent','t','t')""",
                           [(BOT, ROOM), (OTHER, ROOM), (BOT, OFF)])
        result = overview(self.store, self.data)
        self.assertEqual(result["archived"], 2)
        self.assertEqual([(r["room"], r["id"], r["source"], r["status"], r["attempts"], r["text"])
                          for r in result["items"]], [
            (ROOM, "current", "configured", "pending", 0, "下一条\n"),
            (ROOM, "a", "archived", "sent", 1, "历史原文"),
            (NEXT, "a", "history", "unknown", 0, ""),
            (NEXT, "b", "archived", "archived", 0, "仅归档"),
        ])
        self.assertEqual([r["queued"] for r in result["items"]], [True, False, False, False])

    def test_current_queue_and_archive_share_one_row_without_inventing_a_receipt(self):
        self.configure({"id": "same", "room": ROOM, "text": "当前正文"})
        self.archive({"announcements": [{"id": "same", "room": ROOM, "text": "原归档"}]})
        result = overview(self.store, self.data)
        row, = result["items"]
        self.assertEqual((result["archived"], row["source"], row["status"], row["text"]),
                         (1, "configured", "pending", "当前正文\n"))

    def test_late_confirmation_does_not_promote_an_unconfirmed_newer_attempt(self):
        notice = {"id": "late", "room": ROOM, "text": "核对回执"}
        self.configure(notice)
        members, knowledge = open_knowledge(self.data, self.root, seed=False)
        self.addCleanup(members.close)
        tickets = [PendingText(ROOM, "核对回执\n", (), monotonic()) for _ in range(2)]
        results = iter(tickets)
        service = SimpleNamespace(session_id="offline", send_text=lambda *args, **kw: next(results))
        queue = AnnouncementQueue(knowledge, service, [notice])
        self.assertFalse(queue.send())
        self.assertFalse(queue.resend("late"))
        for ticket, expected in zip(tickets, ("unknown", "sent")):
            ticket.confirm()
            row, = overview(self.store, self.data)["items"]
            self.assertEqual((row["status"], row["attempts"]), (expected, 2))

    def test_unbound_or_foreign_archive_does_not_disclose_text(self):
        self.archive({"wechat_account": OTHER, "announcement": {"id": "past", "room": ROOM, "text": "其他账号"}})
        self.assertEqual(overview(self.store, self.data), {"items": [], "archived": 0})
        self.archive({"announcement": {"id": "past", "room": ROOM, "text": "归档正文"}})
        self.assertEqual(overview(self.store, self.data)["items"][0]["text"], "归档正文")
        self.assertEqual(overview(self.store, self.store.apply(self.data["revision"], {"wechat.account": ""})),
                         {"items": [], "archived": 0})

    def test_unreadable_history_cannot_look_like_an_unattempted_queue(self):
        self.configure({"id": "one", "room": ROOM, "text": "状态未知"})
        self.store.database.parent.mkdir()
        self.store.database.write_bytes(b"broken database")
        with self.assertRaisesRegex(ValueError, "读取公告记录"):
            overview(self.store, self.data)
