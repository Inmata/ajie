"""从命令行创建、检查和调试临时插件，全部消息在本次子进程内收发。"""
import json
from pathlib import Path
import subprocess
import sys
from unittest import TestCase

from support.recyclable_tempdir import RecyclableTemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]


class PluginSdkTests(TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(RecyclableTemporaryDirectory()))

    def cli(self, *args, status=0):
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "tools.plugin_sdk", *args],
                                cwd=ROOT, capture_output=True, text=True, encoding="utf8", timeout=20)
        self.assertEqual(result.returncode, status, result.stderr + result.stdout)
        return result.stderr if status == 2 else json.loads(result.stdout)

    def package(self, name, body, *, version="1", **fields):
        path = self.temp / version / name
        path.mkdir(parents=True)
        (path / "plugin.json").write_text(json.dumps(dict(name=name, version=version, **fields)), "utf8")
        (path / "__init__.py").write_text(body, "utf8")
        return path

    def options(self, **values):
        path = self.temp / "options.json"
        path.write_text(json.dumps(values), "utf8")
        return path

    def test_new_refuses_overwrite_and_debug_uses_real_options_and_room_filters(self):
        self.assertIn("官方", self.cli("new", self.temp / "mention_chat", status=2))
        path = self.temp / "hello"
        self.assertEqual(self.cli("new", path)["name"], "hello")
        source = (path / "__init__.py").read_bytes()
        self.cli("new", path, status=2)
        self.assertEqual((path / "__init__.py").read_bytes(), source)
        self.assertEqual(self.cli("check", path)["commands"], {"/hello": "打个招呼"})
        wrong = self.options(greeting=123)
        self.assertIn("greeting", self.cli("check", path, "--options", wrong, status=2))
        options = self.options(greeting="调试问候", include_rooms=["123@chatroom"])
        result = self.cli("debug", path, "--trusted", "--options", options,
                          "--message", "路过", "--message", "/hello")
        self.assertEqual(result["installed"], "disabled")
        self.assertTrue(result["uninstalled"])
        turn, = result["rounds"]
        self.assertEqual(turn["callbacks"]["hello"], dict(handled=2, errors=0, dropped=0))
        self.assertEqual(turn["replies"], [dict(room="123@chatroom", text="调试问候", mentions=[])])
        blocked = self.cli("debug", path, "--trusted", "--options", options, "--room", "456@chatroom")
        self.assertEqual(blocked["rounds"][0]["callbacks"]["hello"]["handled"], 0)
        self.assertFalse(blocked["rounds"][0]["replies"])
        self.assertEqual({item.name for item in path.iterdir()}, {"__init__.py", "plugin.json"})

    def test_check_compiles_helpers_without_import_and_debug_requires_explicit_trust(self):
        trap = self.temp / "imported"
        path = self.package("quiet", f"from pathlib import Path\nPath({str(trap)!r}).touch()\nclass Plugin: pass\n",
                            requires=[], provides=["demo.quiet"])
        self.assertEqual(self.cli("check", path)["provides"], ["demo.quiet"])
        self.assertIn("--trusted", self.cli("debug", path, status=2))
        self.assertFalse(trap.exists())
        (path / "helper.py").write_text("def broken(:\n", "utf8")
        self.assertIn("helper.py", self.cli("check", path, status=2))
        self.assertFalse(trap.exists())

    def test_hot_updates_preserve_state_and_bad_candidate_keeps_previous_version_live(self):
        code = """from .value import label
class Plugin:
    def on_load(self, ctx):
        self.state = ctx.data_dir / 'count'
    def on_message(self, message, ctx):
        count = 1 + (int(self.state.read_text()) if self.state.exists() else 0)
        self.state.write_text(str(count))
        ctx.reply(message, f'{label} {count}')
"""
        original, good, fixed = [self.package("greet", code, version=v) for v in ("1", "2", "4")]
        for path in (original, good, fixed):
            (path / "value.py").write_text(f"label = 'v{path.parent.name}'\n", "utf8")
        bad = self.package("greet", "class Plugin:\n    def on_message(self, m, c): pass\n"
                           "    def on_load(self, ctx): raise ValueError('候选启动失败')\n", version="3")
        result = self.cli("debug", original, "--trusted", "--update", good, "--update", bad,
                          "--update", fixed, status=1)
        turns = result["rounds"]
        self.assertEqual([r["version"] for r in turns], ["1", "2", "2", "4"])
        self.assertEqual([r["replies"][0]["text"] for r in turns], ["v1 1", "v2 2", "v2 3", "v4 4"])
        self.assertEqual([r["update"]["ok"] for r in turns[1:]], [True, False, True])
        self.assertIn("候选启动失败", turns[2]["update"]["error"])
        self.assertTrue(turns[2]["update"]["active"])
        self.assertTrue(result["uninstalled"])

    def test_example_apis_handle_the_same_synthetic_text_transport(self):
        for name, message, answer in (("echo", "echo 来试试", "来试试"), ("id_responder", "test", "789@chatroom")):
            with self.subTest(name=name):
                result = self.cli("debug", ROOT / "examples/plugins" / name, "--trusted",
                                  "--message", message, "--room", "789@chatroom")
                turn, = result["rounds"]
                self.assertEqual(turn["replies"], [dict(room="789@chatroom", text=answer, mentions=[])])

    def test_service_consumer_uses_current_room_override_and_requires_provider(self):
        provider = self.package("styler", """class Plugin:
    def on_load(self, ctx):
        ctx.provide('demo.repeat', lambda text, times: text * times)
""", provides=["demo.repeat"], requires=[])
        consumer = self.package("formatter", """class Plugin:
    def on_message(self, message, ctx):
        with ctx.service('demo.repeat', message.chat_id) as repeat:
            count = ctx.config_for(message.chat_id)['times']
            ctx.reply_at(message, repeat(message.text, count), display_name='调试员')
""", dependencies=["styler"], options={"times": dict(type="integer", default=1, per_room=True)})
        self.assertIn("styler", self.cli("debug", consumer, "--trusted", status=2))
        path = self.options(room_overrides={"123@chatroom": {"times": 3}})
        result = self.cli("debug", consumer, "--trusted", "--provider", provider, "--options", path, "--message", "好")
        turn, = result["rounds"]
        self.assertEqual(turn["callbacks"]["styler"]["handled"], 0)
        reply, = turn["replies"]
        self.assertEqual(reply["mentions"], ["wxid_sdk_user"])
        self.assertTrue(reply["text"].endswith("\n好好好"))

    def test_callback_error_fails_debug_even_when_next_message_is_answered(self):
        source = self.package("caught", """class Plugin:
    def on_message(self, message, ctx):
        print("插件自己的调试输出")
        if message.text == '坏消息':
            raise RuntimeError('处理失败')
        ctx.reply(message, message.text)
""")
        result = self.cli("debug", source, "--trusted", "--message", "坏消息", "--message", "好消息", status=1)
        turn, = result["rounds"]
        self.assertEqual(turn["callbacks"]["caught"], dict(handled=1, errors=1, dropped=0, error="处理失败"))
        self.assertEqual(turn["replies"][0]["text"], "好消息")
