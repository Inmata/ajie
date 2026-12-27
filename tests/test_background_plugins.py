"""隔离实例中验证后台插件的真实线程、授权群、模型与卸载边界。"""
from datetime import datetime, timedelta, timezone
import json
import logging
import threading
import unittest
from unittest.mock import patch

from ajie.runtime import Runtime
from ajie.settings import Settings, public_settings
from tempfile import TemporaryDirectory
from test_framework import MemoryBackend
from support import wait_for
from wxbot_framework.app.bootstrap import DEFAULT_SEED
from wxbot_framework.authorization import LOCAL_EDITOR
from wxbot_framework.integrations.jev import JevClient
from wxbot_framework.integrations.llm import LLMClient
from wxbot_framework.memory.hourly import HourlyScheduler
from wxbot_framework.memory.worker import MemoryWorker
from wxbot_framework.sdk import Message


ROOM, OTHER = "113@chatroom", "227@chatroom"


def background_runtime(case, *rooms, owner=None, model=None, persona_hours=0):
    store = Settings(case.enterContext(TemporaryDirectory()))
    data = store.load()
    data.update(wechat_account="wxid_offline", owner_wxid=owner, groups={room: [] for room in rooms},
                chat_allowlist=list(rooms), history_enabled=True, daily_clear=False)
    data["llm"].update(model or dict(model="offline/main", base_url="http://127.0.0.1:1/v1", api_key="offline",
                                     learning=dict(model="offline/learning", reasoning_effort="low")))
    data["memory"].update(batch_size=1, persona_refresh_hours=persona_hours)
    data["logs"]["trace"] = False
    for options in data["plugins"].values():
        options["enabled"] = False
    store.save(data)
    requests = case.enterContext(patch.object(LLMClient, "_request", side_effect=AssertionError("禁止外发")))
    case.addCleanup(requests.assert_not_called)
    case.addCleanup(logging.getLogger().setLevel, logging.getLogger().level)
    runtime = Runtime(store, backend_factory=MemoryBackend)
    case.addCleanup(runtime.stop)
    return runtime


class HistoryPluginTests(unittest.TestCase):
    def test_optional_seed_file_is_local_and_imported_on_next_start(self):
        runtime = background_runtime(self, ROOM)
        root = runtime.store.path.parent
        saved = runtime.store.load()
        self.assertEqual(public_settings(saved)["memory.seed_file"], "")
        for path in ("../资料.json", str(root / "绝对路径.json")):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "相对路径"):
                runtime.save(saved["revision"], {"memory.seed_file": path})
        runtime.start()
        for choice, name in (("资料/本群.json", "小秋"), ("", "小冬")):
            with self.subTest(choice=choice):
                seed = root / (choice or DEFAULT_SEED)
                seed.parent.mkdir(exist_ok=True)
                seed.write_text(json.dumps({"groups": {ROOM: [{"name": name}]}}), encoding="utf-8")
                saved = runtime.save(saved["revision"], {"memory.seed_file": choice})
                self.assertEqual(public_settings(saved)["memory.seed_file"], choice)
                self.assertEqual("seed_file" in saved["memory"], bool(choice))
                self.assertTrue(runtime.restart_required)
                self.assertIsNone(runtime.app.knowledge.resolve_person(ROOM, name))
                runtime.stop()
                runtime.start()
                self.assertEqual(runtime.app.knowledge.find_person(ROOM, name)["name"], name)

    def test_history_off_blocks_knowledge_from_maintenance_and_restart_without_erasing_items(self):
        owner = "wxid_editor"
        runtime = background_runtime(self, ROOM, owner=owner)
        store = runtime.store

        def send(sender, text, sequence):
            app = runtime.app
            backend = app.backend
            before = len(backend.sent)
            backend.emit(Message(text, ROOM, sender_id=sender, is_group=True,
                                 session_id=backend.session_id, sequence=sequence))
            wait_for(lambda: not app.maintenance_router.queue.unfinished_tasks
                     and not any(record.busy() for record in app.plugins.records.values()))
            return "".join(body for _, body in backend.sent[before:])

        runtime.start()
        knowledge = runtime.app.knowledge
        group = knowledge.group_entity(ROOM)
        knowledge.add_memory(ROOM, group["id"], "队名", "人工确认", "队名叫小黄鸭", LOCAL_EDITOR)
        runtime.stop()
        runtime.save(store.load()["revision"], {"members.history_enabled": False})
        runtime.start()
        wait_for(lambda: runtime.connected)
        for seq, name in enumerate(("knowledge", "memory_recall", "chat_summary"), 1):
            self.assertIn("请先开启聊天记录", send(owner, f"/管理 插件 启用 {name}", seq))
            self.assertFalse(store.load()["plugins"][name]["enabled"])
        self.assertEqual(send("wxid_friend", "/记忆 队名", 4), "")
        runtime.stop()

        # 旧版经维护命令写入的开关，重启时也须遵循当前记录权限。
        old = store.load()
        old["plugins"]["knowledge"]["enabled"] = True
        old["llm"]["api_key"] = ""
        store.save(old)
        runtime.start()
        wait_for(lambda: runtime.connected)
        self.assertFalse(runtime.plugins.is_active("knowledge"))
        self.assertNotIn("/记忆", send("wxid_friend", "/help", 5))
        self.assertEqual(send("wxid_friend", "/记忆 队名", 6), "")
        runtime.stop()
        runtime.save(store.load()["revision"], {"members.history_enabled": True, "llm.api_key": "offline"})
        runtime.start()
        wait_for(lambda: runtime.connected)
        self.assertIn("小黄鸭", send("wxid_friend", "/记忆 队名", 7))


class BackgroundPluginTests(unittest.TestCase):
    def setUp(self):
        self.runtime = background_runtime(self, ROOM, OTHER)
        self.store = self.runtime.store
        self.runtime.start()
        self.app = self.runtime.app
        self.plugins = self.app.plugins
        self.release = threading.Event()
        self.addCleanup(self.release.set)

    def activate(self, name, room=ROOM):
        row = self.plugins.configure(name, {"enabled": True, "include_rooms": [room]})
        self.assertTrue(row["ok"], row)
        return self.plugins.records[name].instance.worker

    def test_learning_protects_running_batch_and_changes_rooms_without_old_thread(self):
        for n, room in enumerate((ROOM, OTHER), 1):
            self.app.members.record(Message(f"合成事件{n}", room, sender_id="wxid_user",
                                            is_group=True, session_id="offline", sequence=n))
        calls = []
        started = threading.Event()

        def learn(model, system, payload, **kwargs):
            calls.append((model.model, json.loads(payload)["messages"][0]["text"]))
            started.set()
            self.release.wait(3)
            return {"entities": [], "memories": []}

        with patch.object(LLMClient, "complete_json", learn):
            first = self.activate("memory_learning")
            previous = self.plugins.records["memory_learning"].instance
            self.assertIs(self.app.memory_worker, first)
            self.assertTrue(started.wait(2))
            self.assertTrue(self.app.maintenance.control.request_learning_now())
            self.app.maintenance.control.update_feature("memory", {"enabled": False})
            self.assertFalse(self.store.load()["memory"]["enabled"])
            self.assertTrue(self.plugins.records["memory_learning"].draining)
            self.assertIs(self.app.memory_worker, first)
            self.assertFalse(self.plugins.has_feature("memory.learning", room=ROOM))
            self.assertFalse(self.app.maintenance.control.request_learning_now())
            self.assertEqual(self.plugins.reload("memory_learning")[0]["state"], "busy")
            self.assertEqual(self.plugins.configure("memory_learning", {"include_rooms": [OTHER]})["state"], "busy")
            self.assertEqual(self.store.load()["plugins"]["memory_learning"]["include_rooms"], [ROOM])
            self.assertTrue(first.thread.is_alive())
            self.release.set()
            wait_for(lambda: self.app.memory_worker is None)
            self.assertTrue(self.app.knowledge.cursor(ROOM))
            self.assertFalse(first.thread.is_alive())
            self.assertEqual(self.app.knowledge.cursor(OTHER), 0)
            second = self.activate("memory_learning", OTHER)
            self.assertFalse(first.thread.is_alive())
            self.assertEqual(second.enabled_rooms, {OTHER})
            previous.run_task(lambda: self.fail("旧实例继续执行了任务"))
            wait_for(lambda: self.app.knowledge.cursor(OTHER) and not self.plugins.records["memory_learning"].busy())
            self.assertEqual(calls, [("offline/learning", "合成事件1"), ("offline/learning", "合成事件2")])
            self.assertTrue(self.plugins.configure("memory_learning", {"exclude_rooms": [OTHER]})["ok"])
            self.assertIsNone(self.app.memory_worker)
            self.assertFalse(second.thread.is_alive())

    def test_scheduled_chat_obeys_live_recall_permissions_without_restarting(self):
        scheduler = self.activate("scheduled_chat")
        kb = scheduler.knowledge
        self.app.members.register("小林", ROOM, "wxid_user1")
        entity = kb.entity(ROOM, "弹吉他", pinned=True)
        with kb.lock, kb.connection():
            kb.put(ROOM, entity["id"], "练习", "群内玩笑", "琴谱总在明天练", tags=["吉他"])
        now = datetime(2026, 12, 24, 4, tzinfo=timezone.utc)
        with patch.object(self.app.members, "_clock", return_value=now):
            for index, text in enumerate(("吉他又落灰了", "今天试试新曲子"), 1):
                self.app.members.record(Message(text, ROOM, sender_id=f"wxid_user{index}",
                                                is_group=True, session_id="offline", sequence=index))
        scheduler.now = lambda: now
        scheduler.quiet_minutes = 0
        with (patch.object(scheduler.model.client, "complete_json",
                           return_value={"speak": False, "topic": "", "text": ""}) as model,
              patch.object(self.app.members, "_clock", return_value=now),
              patch.object(JevClient, "noul", return_value=[1]) as judge):
            for minute, rooms, expected in ((1, None, False), (2, [OTHER], False), (3, [ROOM], True),
                                            (4, None, False)):
                with self.subTest(rooms=rooms, minute=minute):
                    if rooms is not None:
                        change = self.plugins.configure("memory_recall", {"enabled": True, "include_rooms": rooms})
                        self.assertTrue(change["ok"], change)
                    elif minute > 1:
                        self.assertTrue(self.plugins.disable("memory_recall")["ok"])
                    self.assertIs(self.app.hourly_scheduler, scheduler)
                    judge.reset_mock()
                    with patch.object(kb, "search", wraps=kb.search) as lookup:
                        scheduler.run_candidate(ROOM, now=now + timedelta(minutes=minute))
                    self.assertEqual(model.call_count, minute)
                    self.assertEqual(lookup.called, expected)
                    self.assertEqual(judge.called, expected)
                    data, _ = json.JSONDecoder().raw_decode(model.call_args.args[1])
                    self.assertEqual(bool(data["knowledge"]), expected)
                    self.assertTrue(data["recent"])
                    if expected:
                        self.assertIn("琴谱总在明天练", data["knowledge"][0]["content"])
                        self.assertEqual(data["相关成员原话"][0]["text"], "吉他又落灰了")
                    else:
                        self.assertEqual(data["相关成员原话"], [])

    def test_scheduled_judge_is_independent_of_persona_interval_after_changes_and_restart(self):
        timer = self.activate("scheduled_chat")
        self.activate("memory_learning")
        for hours in (1, 0):
            wait_for(lambda: not self.plugins.records["memory_learning"].busy())
            self.runtime.save(self.store.load()["revision"], {"memory.persona_refresh_hours": hours})
            self.assertEqual(self.app.memory_worker.persona is not None, bool(hours))
            self.assertIs(self.app.hourly_scheduler, timer)
            self.assertIsInstance(timer.jev, JevClient)
        self.runtime.stop()
        self.runtime.start()
        self.assertIsNone(self.runtime.app.memory_worker.persona)
        self.assertIsInstance(self.runtime.app.hourly_scheduler.jev, JevClient)

    def test_hourly_protects_only_active_scheduler_and_does_not_run_on_failed_switch(self):
        first = self.activate("scheduled_chat")
        self.assertIs(self.app.hourly_scheduler, first)
        self.assertEqual(first.rooms, {ROOM})
        self.assertEqual(first.model.client.model, "offline/main")
        with self.assertLogs("Plugins", "ERROR"), \
                patch.object(self.store, "set_plugin_options", side_effect=ValueError("未提交")), \
                patch.object(HourlyScheduler, "_start_run") as prepare:
            failed = self.plugins.configure("scheduled_chat", {"include_rooms": [OTHER]})
            self.assertFalse(failed["ok"])
            prepare.assert_not_called()
        self.assertIs(self.app.hourly_scheduler, first)
        self.assertTrue(first.thread.is_alive())
        now = datetime(2026, 12, 24, 4, tzinfo=timezone.utc)
        called = []
        started = threading.Event()

        def candidate(room, **kwargs):
            called.append(room)
            started.set()
            self.release.wait(3)

        first.now = lambda: now
        first.ready = lambda: True
        first.run_candidate = candidate
        first.next_candidate[ROOM] = now
        self.assertTrue(started.wait(2))
        self.assertEqual(self.plugins.reload("scheduled_chat")[0]["state"], "busy")
        learner = self.activate("memory_learning")
        self.assertTrue(learner.thread.is_alive())
        wait_for(lambda: not self.plugins.records["memory_learning"].busy())
        before = self.store.load()
        with self.assertRaisesRegex(ValueError, "scheduled_chat"):
            self.runtime.save(before["revision"], {"llm.model": "offline/new"})
        self.assertEqual(self.store.load()["revision"], before["revision"])
        self.assertIs(self.app.memory_worker, learner)
        self.assertIs(self.app.hourly_scheduler, first)
        self.assertEqual(self.plugins.disable("scheduled_chat")["state"], "draining")
        self.assertIs(self.app.hourly_scheduler, first)
        self.release.set()
        wait_for(lambda: self.app.hourly_scheduler is None)
        second = self.activate("scheduled_chat", OTHER)
        self.assertEqual(called, [ROOM])
        self.assertEqual(second.rooms, {OTHER})
        self.assertFalse(first.thread.is_alive())
        self.assertTrue(self.plugins.disable("scheduled_chat")["ok"])
        self.assertIsNone(self.app.hourly_scheduler)
        self.assertFalse(second.thread.is_alive())

    def test_model_and_settings_changes_restart_only_subscribed_workers_once(self):
        original = self.activate("memory_learning")
        timer = self.activate("scheduled_chat")
        wait_for(lambda: not self.plugins.records["memory_learning"].busy())
        with patch.object(MemoryWorker, "start", autospec=True, side_effect=MemoryWorker.start) as starts, \
                patch.object(HourlyScheduler, "start", autospec=True, side_effect=HourlyScheduler.start) as timers:
            saved = self.runtime.save(self.store.load()["revision"], {
                "llm.model": "offline/new", "llm.learning.model": "offline/new-learning",
                "memory.batch_size": 2, "hourly_chat.cooldown_minutes": 46,
            })
            self.assertEqual((starts.call_count, timers.call_count), (1, 1))
            self.assertFalse(original.thread.is_alive())
            self.assertFalse(timer.thread.is_alive())
            learner, scheduler = self.app.memory_worker, self.app.hourly_scheduler
            self.assertEqual((learner.batch_size, scheduler.cooldown_minutes), (2, 46))
            self.assertEqual(learner.extractor.model, "offline/new-learning")
            self.assertEqual(scheduler.model.client.model, "offline/new")
            wait_for(lambda: not self.plugins.records["memory_learning"].busy())
            saved = self.runtime.save(saved["revision"], {"memory.batch_size": 5})
            self.assertEqual((starts.call_count, timers.call_count), (2, 1))
            self.assertIs(self.app.hourly_scheduler, scheduler)
            self.assertEqual(self.app.memory_worker.batch_size, 5)
            self.runtime.save(saved["revision"], {"hourly_chat.cooldown_minutes": 52})
            self.assertEqual((starts.call_count, timers.call_count), (2, 2))
            self.assertFalse(scheduler.thread.is_alive())
            self.assertEqual(self.app.hourly_scheduler.cooldown_minutes, 52)
        learner, scheduler = self.app.memory_worker, self.app.hourly_scheduler
        self.runtime.stop()
        self.assertFalse(learner.thread.is_alive())
        self.assertFalse(scheduler.thread.is_alive())

    def test_persona_start_failure_cleans_started_learner_and_allows_retry(self):
        data = self.store.load()
        data["memory"]["persona_refresh_hours"] = 1
        self.store.save(data)
        original = threading.Thread.start
        learners = []

        def fail_persona(thread):
            if thread.name == "PersonaDeriver":
                raise RuntimeError("合成线程启动失败")
            if thread.name == "MemoryLearner":
                learners.append(thread)
            return original(thread)

        with self.assertLogs("Plugins", "ERROR"), patch.object(threading.Thread, "start", fail_persona):
            failed = self.plugins.enable("memory_learning")
        self.assertFalse(failed["ok"])
        self.assertIn("合成线程启动失败", failed["error"])
        self.assertIsNone(self.app.memory_worker)
        learner, = learners
        self.assertFalse(learner.is_alive())
        worker = self.activate("memory_learning")
        self.assertTrue(worker.persona_thread.is_alive())
        self.assertTrue(worker.thread.is_alive())
        wait_for(lambda: not self.plugins.records["memory_learning"].busy())
        self.assertTrue(self.plugins.disable("memory_learning")["ok"])
        self.assertFalse(worker.thread.is_alive())
        self.assertFalse(worker.persona_thread.is_alive())

    def test_transient_task_failure_releases_lease_and_worker_recovers(self):
        retried = threading.Event()
        ticks = []
        original = MemoryWorker.tick

        def fail_once(worker):
            ticks.append(worker)
            if len(ticks) == 1:
                raise RuntimeError("暂时不可读")
            original(worker)
            retried.set()

        with self.assertLogs("Memory", "WARNING"), patch.object(MemoryWorker, "tick", fail_once):
            worker = self.activate("memory_learning")
            self.assertTrue(retried.wait(2))
            wait_for(lambda: not self.plugins.records["memory_learning"].busy())
            self.assertEqual(ticks[:2], [worker, worker])
            self.assertTrue(self.plugins.disable("memory_learning")["ok"])
            self.assertFalse(worker.thread.is_alive())
