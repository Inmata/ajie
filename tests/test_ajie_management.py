"""从本机 HTTP 入口到机器人运行、模拟微信、磁盘与恢复。"""
from __future__ import annotations

import base64
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image

from ajie.management import Management
from ajie.server import serve
from ajie.settings import Conflict
from wxbot_framework import diagnostics
from wxbot_framework.authorization import LOCAL_EDITOR
from wxbot_framework.messaging.message import Message
from wxbot_framework.settings_file import model_settings

ROOM, OFF = "123000@chatroom", "222000@chatroom"
BOT, OWNER, FRIEND = "wxid_example_bot", "wxid_demo_owner", "wxid_friend"
SECRET = "synthetic-secret-for-http-check"
PRIVATE = "这句话只能出现在这一次模拟输入中"
GROUPS = [{"id": ROOM, "enabled": True, "name": "小剧场"}, {"id": OFF, "enabled": False, "name": "已关闭"}]


class Model(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        content = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.inputs.append(content)
        result = {"choices": [{"message": {"role": "assistant", "content": "一共六个。"}, "finish_reason": "stop"}],
                  "usage": {"prompt_tokens": 77, "completion_tokens": 5}, "model": content.get("model")}
        if "questions" in content and hasattr(self.server, "picks"):
            result = {"model": content["model"], "answers": {
                key: {"probabilities": {k: float(k == self.server.picks.get(key, next(iter(q["criteria"])))) for k in q["criteria"]}}
                for key, q in content["questions"].items()}}
        body = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Receiver:
    pid = 999
    session_id = "local-check"
    last_error = None

    def __init__(self):
        self.connected, self.sent = threading.Event(), threading.Event()
        self.messages = []
        self.starts = 0

    def start(self, emit):
        self.starts += 1
        self.emit = emit
        self.connected.set()

    def stop(self):
        self.connected.clear()

    def send_at_text(self, room, content, targets):
        return self.send_text(room, content)

    def send_text(self, room, content):
        self.messages.append((room, content))
        self.sent.set()
        return True

    def receive(self, text, *, room=ROOM, sender=FRIEND, sequence=1):
        self.sent.clear()
        self.emit(Message(text, room, sender_id=sender, is_group=True, sequence=sequence, session_id=self.session_id,
                          data={"is_at_self": True, "at_members": (BOT,), "self_wxid": BOT,
                                "native_message_id": str(10000 + sequence)}))


class ManagementTest(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.receiver = Receiver()
        self.m = Management(self.temp / "instance", backend_factory=lambda: self.receiver)
        self.api = self.m.action
        self.addCleanup(self.m.close)

    def test_guide_keeps_step_without_starting_and_never_probes_wechat_offline(self):
        self.assertEqual(self.m.state()["guide"], "welcome")
        self.api({"action": "guide", "step": "wechat"})
        self.save({"llm.api_key": "offline-guide"})
        self.assertEqual(self.api({"action": "inspect_accounts"})["accounts"], [])
        self.assertFalse(self.m.state()["account"])
        with self.assertRaisesRegex(ValueError, "引导"):
            self.api({"action": "guide", "step": "start"})
        self.assertFalse(self.m.state()["running"])
        self.m.close()
        reopened = Management(self.m.directory, backend_factory=Receiver)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.state()["guide"], "wechat")
        reopened.action({"action": "guide", "step": "home"})
        self.assertEqual(reopened.state()["guide"], "home")
        self.assertFalse(reopened.state()["running"])

    def configure(self, history=False):
        target = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        target.inputs = []
        self.target = target
        self.enterContext(patch("urllib.request.proxy_bypass", return_value=True))
        threading.Thread(target=target.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(target.server_close)
        self.addCleanup(target.shutdown)
        self.save({"wechat.account": BOT, "wechat.owner": OWNER, "llm.api_key": SECRET, "llm.model": "agy-tui/gemini-helium",
                   "llm.base_url": f"http://127.0.0.1:{target.server_port}/v1", "members.history_enabled": history,
                   "text_send_delay.enabled": False, "memory.persona_refresh_hours": 0}, groups=GROUPS)

    def save(self, changes, **extra):
        return self.api(dict(action="save", changes=changes, revision=self.m.store.load()["revision"], **extra))

    def start(self):
        self.api({"action":"start"})
        self.assertTrue(self.receiver.connected.wait(3))

    def start_traced(self):
        from support import wait_for
        self.start()
        wait_for(lambda: diagnostics.scope_ref(BOT, ROOM), seconds=5)

    def test_stopped_thread_keeps_a_visible_retry_until_cleanup_succeeds(self):
        self.configure(history=True)
        self.start()
        app = self.m.runtime.app
        with patch.object(app, "_disconnect", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "重试停止"):
                self.api({"action": "stop"})
        state = self.m.state()
        self.assertFalse(state["running"])
        self.assertTrue(state["cleanup_pending"])
        self.assertFalse(app.members.database.closed)
        self.api({"action": "stop"})
        state = self.m.state()
        self.assertFalse(state["cleanup_pending"])
        self.assertFalse(state["error"])
        self.assertTrue(app.members.database.closed)
        self.start()

    def test_theme_survives_restart_without_invalidating_unsaved_edits(self):
        state = self.m.state()
        self.assertEqual(state["theme"], "system")
        self.api({"action": "theme", "theme": "dark"})
        with self.assertRaisesRegex(ValueError, "浅色"):
            self.api({"action": "theme", "theme": "other"})
        reopened = Management(self.m.directory)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.state()["theme"], "dark")
        self.api({"action": "save", "revision": state["revision"], "changes": {"persona.name": "小汐"}})
        self.assertEqual(self.m.state()["config"]["persona.name"], "小汐")

    def test_empty_profile_stays_offline_and_never_allows_all_rooms(self):
        state = self.m.state()
        self.assertFalse(state["running"])
        self.assertEqual([(p["name"], p["state"]) for p in state["plugins"] if p["enabled"]], [("mention_chat","ready")])
        with self.assertRaisesRegex(ValueError, "微信 ID"):
            self.api({"action":"start"})
        self.save({"wechat.account":BOT})
        with self.assertRaisesRegex(ValueError, "至少启用"):
            self.api({"action":"start"})
        with self.assertRaises(Conflict):
            self.api(dict(action="save",revision=state["revision"],changes={}))
        self.assertEqual(0, self.receiver.starts)

    def test_browsing_empty_group_allows_account_correction_until_first_binding(self):
        self.save({"wechat.account": "wxid_typo", "persona.name": "小汐", "persona.voice": "七海"}, groups=GROUPS)
        for action in ("people", "memories", "room_voice", "room_persona"):
            with self.assertRaisesRegex(ValueError, "未启用"):
                self.api({"action": action, "room": OFF})
        self.assertEqual(self.api({"action": "people", "room": ROOM})["items"], [])
        self.assertEqual(self.api({"action": "memories", "room": ROOM})["items"], [])
        with self.assertRaisesRegex(ValueError, "记忆"):
            self.api({"action": "memory_detail", "room": ROOM, "id": 1})
        voice = self.api({"action": "room_voice", "room": ROOM})
        self.assertEqual((voice["voice"], voice["default_voice"], voice["override"]), ("七海", "七海", None))
        persona = self.api({"action": "room_persona", "room": ROOM})
        self.assertEqual((persona["spoken_name"], persona["voice"], persona["versions"]), ("小汐", "七海", []))
        self.save({"members.history_enabled": True})
        with self.assertRaisesRegex(ValueError, "没有.*发言"):
            self.api({"action": "preview_room_persona", "room": ROOM, "revision": persona["revision"]})
        self.assertFalse(self.m.store.database.exists())

        self.save({"wechat.account": BOT})
        self.api({"action": "person", "room": ROOM, "op": "bind", "wxid": FRIEND, "name": "松子"})
        with self.assertRaisesRegex(ValueError, "已有该账号的数据"):
            self.save({"wechat.account": "wxid_other"})
        self.assertEqual(self.m.store.load()["wechat_account"], BOT)
        self.assertEqual(self.api({"action": "people", "room": ROOM})["items"][0]["name"], "松子")

    def test_group_voice_override_follows_global_again_after_clear(self):
        groups = [{**group, "enabled": True} for group in GROUPS]
        directory = self.temp / "fixture-voices"
        self.save({"wechat.account": BOT, "media.voice": str(directory)}, groups=groups)

        def voice(room=ROOM, **fields):
            action = "change_room_voice" if fields else "room_voice"
            return self.api({"action": action, "room": room, **fields})

        with patch("ajie.community.LocalVoice.available_voices", return_value=("星瞳", "炫神")) as catalog:
            self.assertEqual(voice(), {"voice": "星瞳", "override": None, "default_voice": "星瞳",
                                       "choices": ("星瞳", "炫神")})
            catalog.assert_called_once_with(directory)
            with self.assertRaisesRegex(ValueError, "已安装"):
                voice(voice="缺少的音色")
            with self.assertRaisesRegex(ValueError, "未启用"):
                voice("300000@chatroom", voice="炫神")
            self.assertEqual(voice(voice="炫神")["override"], "炫神")
            self.assertIsNone(voice(OFF)["override"])
            self.save({"persona.voice": "七海"})
            self.assertEqual((voice()["voice"], voice(OFF)["voice"]), ("炫神", "七海"))
            self.assertEqual(voice(voice=None), {"voice": "七海", "override": None, "default_voice": "七海",
                                                 "choices": ("星瞳", "炫神")})
            with self.m.runtime.knowledge(ROOM) as knowledge:
                self.assertIsNone(knowledge.members.room_state.get(ROOM, "voice_tone"))
                self.assertEqual(knowledge.members.personality(ROOM).voice, "七海")
            self.save({"persona.voice": "星瞳"})
            self.assertEqual(voice()["voice"], "星瞳")

    def test_loopback_http_auth_and_persona_round_trip(self):
        self.configure()
        dist = self.temp / "web"
        dist.mkdir()
        (dist / "index.html").write_text("本机管理台", "utf8")
        with serve(self.m, assets=dist) as server:
            def request(path, *, action=None, token=True, headers=None):
                with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=4)) as c:
                    h = {"Content-Type": "application/json", **(headers or {})}
                    if token:
                        h["X-Ajie-Token"] = server.token
                    c.request("POST" if action else "GET", path, json.dumps(action).encode() if action else None, h)
                    response = c.getresponse()
                    return response.status, response.read().decode()
            self.assertEqual(request("/", token=False),(200,"本机管理台"))
            self.assertEqual(request("/api/state", token=False)[0],401)
            self.assertEqual(request("/api/state", headers={"Origin":"http://outside.invalid"})[0],403)
            self.assertEqual(request("/api/state", headers={"Host":"unrelated.invalid"})[0],403)
            self.assertEqual(request("/assets/../../instance/ajie.json")[0],404)
            status, data = request("/api/state")
            self.assertEqual(status,200)
            self.assertNotIn(SECRET,data)
            revision = json.loads(data)["revision"]
            status, data = request("/api/action",action={"action":"persona_import", "revision":revision,
                                   "persona":{"name":"豆子","prompt":"从眼前的问题说起。","voice":"星瞳"}})
            self.assertEqual(status,200,data)
            status, data = request("/api/action",action={"action":"chat","text":"合计多少？","history":[]})
            self.assertEqual(status,200,data)
            self.assertEqual(json.loads(data)["reply"],"一共六个。")
            self.assertIn("豆子", self.target.inputs[-1]["messages"][0]["content"])
            self.assertNotIn("你是群里的 A 姐",self.target.inputs[-1]["messages"][0]["content"])
            self.assertFalse(self.receiver.messages)
            self.assertFalse(self.m.store.database.exists())

    def test_current_only_retry_reuses_just_the_same_message_and_one_deadline(self):
        from wxbot_framework.integrations.reply_budget import CURRENT

        self.configure(history=False)
        self.start()
        delay = []
        requests = []
        from wxbot_framework.integrations import llm
        original = llm.urlopen

        def timed_out_once(request, timeout):
            delay.append(timeout)
            requests.append(request.data)
            if len(delay) == 1:
                budget = CURRENT.get()
                clock = budget._clock
                budget._clock = lambda: clock() + timeout
                raise TimeoutError
            return original(request, timeout)

        with patch.object(llm, "urlopen", timed_out_once):
            self.receiver.receive("@A姐\u2005" + PRIVATE, sequence=8)
            self.assertTrue(self.receiver.sent.wait(5))
        self.assertEqual(len(delay), 2)
        self.assertEqual(delay[0], 75)
        self.assertTrue(11 < delay[1] <= 15)
        first, next_try = (json.loads(data)["messages"] for data in requests)
        self.assertEqual(first[0], next_try[0])
        self.assertIn(PRIVATE, next_try[1]["content"])
        self.assertNotIn("【历史聊天记录】", next_try[1]["content"])
        self.assertEqual(len(self.receiver.messages), 1)
        self.assertIn("六个", self.receiver.messages[0][1])

    def test_current_only_mode_keeps_a_foreign_quote_after_local_withdrawal(self):
        self.configure()
        self.start()
        self.m.runtime.app.members.turns.invalidate_dialogues(ROOM, revoked_number="77")
        self.receiver.emit(Message("@A姐\u2005她说几点", ROOM, sender_id=FRIEND, is_group=True, sequence=1,
                                   session_id=self.receiver.session_id,
                                   data={"is_at_self": True, "at_members": (BOT,), "self_wxid": BOT,
                                         "native_message_id": "10001", "quote": {"ref_type": "1", "svrid": "77",
                                         "fromusr": "334455@chatroom", "text": "下午两点"}}))
        self.assertTrue(self.receiver.sent.wait(5))
        self.assertIn("下午两点", json.dumps(self.target.inputs, ensure_ascii=False))
        self.assertIn("六个", self.receiver.messages[0][1])

    def test_current_only_text_from_real_plugin_loop_and_restart(self):
        self.configure()
        self.start()
        self.receiver.receive("@A姐\u2005" + PRIVATE, room=OFF)
        self.receiver.receive("@A姐\u2005" + PRIVATE, sequence=2)
        self.assertTrue(self.receiver.sent.wait(5), self.m.runtime.app.plugins.load_errors)
        self.assertEqual([ROOM], [r for r,t in self.receiver.messages])
        self.assertIn("六个", self.receiver.messages[0][1])
        self.assertEqual(1,len(self.target.inputs))
        # 收件端记录发生在发送回调内部。热更新须等这一轮从插件队列和回调退出。
        record = self.m.runtime.app.plugins.records["mention_chat"]
        deadline = time.monotonic() + 5
        while record.busy():
            self.assertLess(time.monotonic(), deadline, "首答已发出，艾特任务未收尾")
            time.sleep(.005)
        counters = next(item for item in self.m.state()["plugins"] if item["name"] == "mention_chat")
        self.assertEqual((counters["messages_pending"], counters["borrowed"]), (0, 0))
        self.assertEqual(counters["model_requests"], len(self.target.inputs))
        self.assertGreaterEqual(counters["last_callback_ms"], 0)
        self.assertTrue(counters["last_callback_at"])
        self.save({"persona.name":"兔子","llm.chat_max_tokens":617})
        self.assertEqual(self.m.runtime.app.plugins.records["mention_chat"].counts()["model_requests"], 0)
        self.assertTrue(self.m.runtime.connected)
        self.assertEqual(1,self.receiver.starts)
        self.receiver.receive("@A姐\u2005还有几个", sequence=3)
        self.assertTrue(self.receiver.sent.wait(5))
        self.assertNotIn(PRIVATE,json.dumps(self.target.inputs[1],ensure_ascii=False))
        self.assertIn("兔子", self.target.inputs[-1]["messages"][0]["content"])
        self.assertEqual(617,self.target.inputs[-1]["max_tokens"])
        self.api({"action":"stop"})
        raw = self.m.store.database.read_bytes()
        self.assertNotIn(PRIVATE.encode(),raw)
        self.assertNotIn(SECRET,self.m.store.path.read_text("utf8"))
        self.assertFalse(self.m.state()["tasks"])
        self.start()
        self.assertEqual(2,self.receiver.starts)

    def test_elevated_access_can_be_revoked_and_secrets_are_not_forwarded(self):
        self.configure()
        old = self.m.store.load()
        with self.assertRaisesRegex(ValueError,"密钥"):
            self.save({"llm.base_url":"https://example.org"})
        self.assertEqual(self.m.store.load(),old)
        self.save({"wechat.owner":"","llm.api_key":""})
        self.assertEqual(model_settings(self.m.store.path)["api_key"], SECRET)
        self.assertFalse(self.m.store.load().get("owner_wxid"))
        self.save({"llm.api_key": None})
        self.assertFalse(self.m.state()["config"]["llm.api_key"])
        with self.assertRaises(ValueError):
            self.api(dict(action="test_model"))

    def test_group_members_memory_and_stop_only_restore(self):
        self.configure(history=True)
        def call(action, **body):
            return self.api({"action":action, "room":ROOM, **body})
        aid = call("person",op="bind",wxid=FRIEND,name="松子")["id"]
        call("person",op="alias",id=aid,alias="+大松")
        call("person",op="creator",id=aid)
        row, = call("people")["items"]
        self.assertEqual(row["relation"],"创造者")
        self.assertIn("大松", row["aliases"])
        with self.assertRaises(ValueError):
            self.api({"action":"people","room":OFF})
        with self.m.runtime.knowledge(ROOM) as kb:
            kb.add_memory(ROOM,aid,"日常","人工确认","常去海边散步",LOCAL_EDITOR)
        item, = call("memories",query="海边")["items"]
        call("edit_memory",id=item["id"],content="更爱爬山")
        backup = self.api({"action":"backup"})
        call("forget_memory",id=item["id"])
        self.assertFalse(call("memories")["items"])
        self.start()
        with self.assertRaises(ValueError):
            self.api({"action":"restore","id":backup["id"]})
        self.api({"action":"stop"})
        rollback = self.api({"action":"restore","id":backup["id"]})
        self.assertEqual(call("memories")["items"][0]["content"],"更爱爬山")
        self.api({"action":"restore","id":rollback["rollback"]})
        self.assertFalse(call("memories")["items"])

    def test_unconfigured_backup_is_editable_after_a_saved_scene(self):
        empty = self.api({"action": "backup"})
        self.configure(history=True)
        self.save({"logs.capture_scene": True})
        self.start_traced()
        self.receiver.receive(PRIVATE, sequence=51)
        self.assertTrue(self.receiver.sent.wait(5))
        self.api({"action": "stop"})
        self.api({"action": "restore", "id": empty["id"]})
        self.save({"members.history_enabled": True})
        self.save({"wechat.account": BOT})
        self.assertEqual(self.m.store.load()["wechat_account"], BOT)
        self.save({}, groups=GROUPS)
        self.save({}, groups=[dict(group, enabled=False) for group in GROUPS])
        self.assertEqual(self.m.store.load()["groups"], {})
        self.assertFalse(self.m.store.database.exists())

    def test_restore_and_rollback_keep_people_keys_and_history_separate(self):
        self.configure(history=True)
        with self.m.runtime.knowledge(ROOM) as kb:
            kb.link(ROOM, FRIEND, "测试人物", LOCAL_EDITOR, create_if_missing=True)
        saved = self.api({"action": "backup"})
        self.save({"system.plugin_queue_size": 137, "llm.api_key": "new-local-key"})
        with self.m.runtime.knowledge(ROOM) as kb:
            kb.link(ROOM, "wxid_second", "新人物", LOCAL_EDITOR, create_if_missing=True)
        result = self.api({"action": "restore", "id": saved["id"]})
        self.assertEqual(len(self.api({"action": "people", "room": ROOM})["items"]), 1)
        self.assertEqual(model_settings(self.m.store.path)["api_key"], SECRET)
        self.assertIn({"key": "system.plugin_queue_size", "before": 137, "after": 128},
                      self.m.log.settings_history()[0]["items"])
        self.api({"action": "restore", "id": result["rollback"]})
        self.assertEqual(len(self.api({"action": "people", "room": ROOM})["items"]), 2)
        self.assertEqual(model_settings(self.m.store.path)["api_key"], "new-local-key")
        self.assertEqual(self.m.store.load()["plugin_queue_size"], 137)
        history = self.api({"action": "settings_history"})
        self.assertNotIn(SECRET, str(history))
        self.assertNotIn("new-local-key", str(history))
        self.assertFalse(self.receiver.messages)

    def test_retired_import_action_cannot_preview_or_replace_an_instance(self):
        before = self.m.store.load()
        for preview in (True, False):
            with self.subTest(preview=preview), self.assertRaisesRegex(ValueError, "此操作不可用"):
                self.api({"action": "migrate", "path": str(self.temp), "preview": preview})
        self.assertEqual(self.m.store.load(), before)
        self.assertFalse((self.m.directory / "backups").exists())

    def test_avatar_and_export_leave_personal_content_in_profile(self):
        self.configure()
        stream = BytesIO()
        Image.new("RGB",(50,50),"#f94632").save(stream,format="PNG")
        data = "data:image/png;base64,"+base64.b64encode(stream.getvalue()).decode()
        self.api(dict(action="avatar",data=data))
        self.assertTrue(self.m.state()["avatar"].startswith("data:image/png"))
        self.api(dict(action="avatar",data=""))
        self.assertFalse(self.m.state()["avatar"])
        file = Path(self.api({"action":"export_diagnostics"})["path"])
        with zipfile.ZipFile(file) as backup:
            raw = b"".join(backup.read(x) for x in backup.namelist())
            for marker in (SECRET, OWNER, BOT, ROOM, "小剧场", self.temp.name):
                self.assertNotIn(marker.encode(), raw)

    def test_learning_progress_keeps_failed_batch_and_clears_on_success(self):
        self.configure(history=True)
        with self.m.runtime.knowledge(ROOM) as kb:
            kb.members.record(Message("一次",ROOM,sender_id=FRIEND,is_group=True,session_id="test",sequence=1))
            kb.learning.record_error(ROOM,"LLMTimeoutError")
            kb.learning.record_error(ROOM,"LLMTimeoutError")
            batch = kb.learning.snapshot(ROOM)
            rows = kb.learning.batch(ROOM)
            state = self.m.state()["learning"]
            self.assertEqual((state["pending"],state["failures"]),(1,2))
            self.assertTrue(kb.learning.commit(batch, cursor=rows[0]["id"]))
            self.assertFalse(kb.learning.batch(ROOM))
            state = self.m.state()["learning"]
            self.assertEqual((state["pending"],state["failures"]),(0,0))
            self.assertTrue(state["last_success"])

    def test_background_feature_reload_honors_empty_filtered_rooms(self):
        from support import wait_for

        self.configure(history=True)
        self.start()
        def plugin(name,op,**args):
            return self.api(dict(action="plugin",name=name,op=op,**args))
        app = self.m.runtime.app
        self.save({"memory.enabled":True})
        first = app.memory_worker
        self.assertTrue(first.thread.is_alive())
        wait_for(lambda: not app.plugins.records["memory_learning"].busy())
        plugin("memory_learning", "save", exclude_rooms=[ROOM])
        self.assertIsNone(app.memory_worker)
        self.assertFalse(first.thread.is_alive())
        plugin("memory_learning", "save", exclude_rooms=[])
        worker = app.memory_worker
        self.assertEqual(worker.enabled_rooms, {ROOM})
        with app.plugins.borrow_service("memory.learning", ROOM) as service:
            self.assertIs(service.worker, worker)
            result = plugin("memory_learning", "disable")
            self.assertEqual(result["plugin"]["state"], "draining")
            self.assertFalse(app.plugins.has_feature("memory.learning", room=ROOM))
            self.assertFalse(self.m.store.load()["memory"]["enabled"])
            self.assertTrue(worker.thread.is_alive())
        wait_for(lambda: app.memory_worker is None)
        self.assertFalse(worker.thread.is_alive())

        plugin("scheduled_chat", "enable")
        scheduler = app.hourly_scheduler
        self.assertTrue(scheduler.thread.is_alive())
        self.save({"hourly_chat.enabled": False})
        self.assertFalse(app.plugins.has_feature("timers.hourly", room=ROOM))
        wait_for(lambda: app.hourly_scheduler is None)
        self.assertFalse(scheduler.thread.is_alive())
        self.assertTrue(self.receiver.connected.is_set())
        self.assertEqual(self.target.inputs,[])

    def test_export_keeps_task_identifier_and_strips_room_identifier(self):
        self.save({"wechat.account": BOT}, groups=GROUPS)
        state = self.m.state()
        task = dict(id="a" * 32, room=ROOM, summary=GROUPS[0]["name"], time=state["logs"][0]["time"],
                    events=[], status="pending")
        path = self.m.log.export(state, [task])["path"]
        with zipfile.ZipFile(path) as archive:
            exported, = json.loads(archive.read("tasks.json"))
            self.assertEqual(exported["id"], task["id"])
            self.assertNotIn("room", exported)
            for name in archive.namelist():
                text = archive.read(name).decode()
                self.assertNotIn(ROOM, text)
                self.assertNotIn(GROUPS[0]["name"], text)

    def test_tasks_report_backend_confirmation_and_export_no_messages(self):
        self.configure(history=True)
        self.start_traced()
        self.receiver.receive("@A姐\u2005/人格", sequence=1)
        self.assertTrue(self.receiver.sent.wait(3))
        self.assertEqual(self.receiver.messages[0][1], "A 姐")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            state = self.m.state()
            if state["metrics"]["paired"]:
                break
            time.sleep(0.05)
        self.assertEqual(state["metrics"]["paired"], 1, (state["tasks"],state["metrics"]["notice"]))
        self.assertIsNotNone(state["metrics"]["p50_ms"])
        task = self.api(dict(action="task", id=state["tasks"][0]["id"]))
        self.assertTrue(any("后台已提交" in e["message"] for e in task["events"]))
        self.assertNotIn(OWNER,json.dumps(task))
        self.assertEqual(self.target.inputs,[])
