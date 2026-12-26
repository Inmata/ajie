import json
import unittest
from unittest.mock import patch


class PublicEvidenceProperties(unittest.TestCase):
    def test_recent_public_fact_does_not_accept_only_old_results(self):
        import test_answer_material as fixtures
        from wxbot_framework.conversation.answer_material import MaterialIntent
        from wxbot_framework.conversation.mention_tools import MentionTools, ToolResult, read_tool_options

        for age in (True, False):
            with self.subTest(old_source=age):
                evidence = fixtures.ChatEvidenceTests()
                evidence.setUp()
                try:
                    evidence.plugin.tools = read_tool_options({})
                    message = evidence.fixture.message("公开公司的 CEO 最近换人了么？")
                    result = ("2020年的旧资料说他仍任职。" if age else
                              "公司本周官网公告说他已离职，任命了临时负责人。")
                    draft = "他仍在原岗位。" if age else "本周官网公告确认他离职。"

                    class Model:
                        def complete_json(self, system, user, **options):
                            trace = json.loads(user)["取材记录"]
                            if not trace:
                                return fixtures.images_test.lookup("search_public", query="公开公司 CEO 任免公告")
                            return {"依据": [trace[0][0]["结果"]["资料"]["来源编号"]]}

                        def complete_text(self, system, user, **options):
                            return draft

                    class Judge:
                        def noul(self, state, questions, **options):
                            if "本轮公开资料" in state:
                                text = state["本轮公开资料"]
                                recent_support = "本周官网公告" in text and "确认他离职" in state["拟回答"]
                                return [0.96 if recent_support else 0.02] * len(questions)
                            return [0.02] * len(questions)

                    evidence.ctx._llm = Model()
                    evidence.ctx._jev = Judge()
                    with (patch("plugins.mention_chat.reply_sources.material_needs", return_value=MaterialIntent(True, "按需")),
                          patch.object(MentionTools, "search", return_value=ToolResult("search", True, result)) as search):
                        evidence._reply(message, message.text)
                    search.assert_called_once()
                    if age:
                        self.assertEqual(evidence.fixture.backend.texts, [])
                    else:
                        self.assertEqual(len(evidence.fixture.backend.texts), 1)
                        self.assertIn(draft, evidence.fixture.backend.texts[0][1])
                finally:
                    evidence.doCleanups()
                    evidence.tearDown()
