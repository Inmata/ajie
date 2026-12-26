"""群聊引用语音或转发卡时只使用真实材料。"""
import unittest
from xml.sax.saxutils import escape

import test_members as member_tests
from wxbot_framework.messaging.mentions import parse_quote


class QuoteProperties(unittest.TestCase):
    def test_two_bot_voice_quotes_return_their_own_words_in_either_order(self):
        from wxbot_framework.conversation.dialogue import resolve_reply_quote

        spoken = (
            ("12345678901234567890", "12345678-abcd-4123-8abc-123456789abc", "今晚十点南门集合。"),
            ("16234678901234567890", "87654321-dcba-4123-8abc-123456789abc", "我先去吃饭。"),
        )
        for order in ((0, 1), (1, 0)):
            with self.subTest(order=order):
                scene = member_tests.MemberTests()
                scene.setUp()
                self.addCleanup(scene.tearDown)
                room = member_tests.ROOM
                for _, client_id, text in spoken:
                    scene.store.record_bot_reply(room, text, voice_id=client_id)
                for sequence, index in enumerate(order, 1):
                    server_id, client_id, text = spoken[index]
                    content = escape(f'<msg><voicemsg clientmsgid="{"a" * 32}{client_id}"/></msg>')
                    quote_data = parse_quote(f"<appmsg><refermsg><type>34</type><svrid>{server_id}</svrid>"
                                             f"<chatusr>{member_tests.ROBOT}</chatusr>"
                                             f"<content>{content}</content></refermsg></appmsg>")
                    scene.store.record(scene.message("刚才说了什么？", sequence=sequence, data={"quote": quote_data}))
                    quote, missing = resolve_reply_quote(quote_data, lambda number: scene.store.context_text(room, number))
                    self.assertEqual(missing, "")
                    self.assertEqual(quote["text"], "[语音] " + text)
