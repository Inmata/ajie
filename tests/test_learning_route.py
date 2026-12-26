import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from test_background_plugins import background_runtime, ROOM, OTHER
from wxbot_framework.integrations.jev import JevClient
from wxbot_framework.integrations.llm import LLMClient

class TestLearningRoute(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)/"llm_config.json"
        self.options = dict(base_url="http://127.0.0.1:3425/v1", api_key="synthetic", model="group/demo",
                            reasoning_effort="minimal", chat_reasoning_effort="medium",
                            learning=dict(model="openai/gpt-6.2-sol", reasoning_effort="low"))
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.options), encoding="utf8")

    def test_entrypoint_and_request(self):
        runtime = background_runtime(self, ROOM, OTHER, model=self.options, persona_hours=24)
        for name in ("memory_learning", "scheduled_chat"):
            row = runtime.plugins.configure(name, {"enabled": True, "include_rooms": [ROOM]})
            self.assertTrue(row["ok"], row)
        jev = object()
        with patch.object(JevClient, "from_file", return_value=jev):
            runtime.start()
        app = runtime.app
        worker = app.memory_worker
        self.assertEqual(worker.enabled_rooms, {ROOM})
        self.assertEqual(app.hourly_scheduler.rooms, {ROOM})
        client = worker.extractor
        self.assertIs(worker.model.client, client)
        self.assertIs(worker.persona.client, client)
        self.assertIs(worker.persona.jev, jev)
        self.assertIs(app.hourly_scheduler.jev, jev)
        base = app.hourly_scheduler.model.client
        self.assertEqual(base.model, LLMClient.from_file(self.path).model)
        self.assertEqual(base.chat_reasoning_effort, "medium")
        with patch.object(LLMClient, "_request", return_value='{"test":1}') as post:
            for sender in (client, base):
                self.assertEqual(sender.complete_json("synthetic", "test"), {"test":1})
        learn, old = (c.args[0] for c in post.call_args_list)
        self.assertEqual((learn["model"],learn["reasoning_effort"]), ("openai/gpt-6.2-sol","low"))
        self.assertNotIn("thinking", learn)
        self.assertEqual((old["model"],old["reasoning_effort"],old["thinking"]), ("group/demo","minimal",{"type":"disabled"}))

    def test_no_override_and_reject_incomplete_or_destination(self):
        for route in ({}, None):
            if route is None: self.options.pop("learning")
            else: self.options["learning"] = route
            self.save()
            client=LLMClient.learning_from_file(self.path)
            self.assertEqual((client.model,client.reasoning_effort), ("group/demo","minimal"))
            self.assertTrue(client._legacy_thinking)
        for route in (None, {"model":"foo"}, {"model":"foo","reasoning_effort":"wrong"},
                      {"model":"foo","reasoning_effort":"low","base_url":"https://wrong.invalid"}):
            self.options["learning"] = route
            self.save()
            with self.assertRaises(ValueError): LLMClient.learning_from_file(self.path)
