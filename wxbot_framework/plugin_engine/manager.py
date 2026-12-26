"""插件发现、独立消息队列和生命周期管理。"""
from __future__ import annotations

import copy
import logging
import threading
import types
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from ..config import HISTORY_REQUIRED, blocked_by_history, validate_name
from ..commands import command_catalog
from ..conversation import cold_state
from ..integrations.media_resources import media_paths
from ..sdk import PluginContext
from ..messaging.ordering import MessageWatermarks
from . import packages
from .manifest import CONTRIBUTOR_FALLBACK, option_schema, spec_for, validate_options
from .record import PluginRecord, _Busy
from .source import create_module, release_module

logger = logging.getLogger("Plugins")


class _Missing(ValueError):
    pass


class _Dependency(RuntimeError):
    """尚未满足切换条件，之前的启用状态仍有效。"""


class PluginManager:
    def __init__(self, directory, store, service, capabilities, queue_size=128, *, member_store=None,
                 knowledge_store=None, room_state_store=None, local_directory=None, data_directory=None,
                 dormant=False, on_features_changed=None):
        self.directory = Path(directory).resolve()
        base = store.path.parent if isinstance(getattr(store, "path", None), Path) else self.directory.parent
        self.local_directory = Path(local_directory or base / "local_plugins")
        self.data_directory = Path(data_directory or base / "plugin_data")
        self.dormant = dormant
        self._on_features_changed = on_features_changed
        self.store, self.service = store, service
        self.capabilities = frozenset(capabilities)
        self.queue_size = queue_size
        self._changes = threading.RLock()
        self._lock = threading.RLock()
        self.records = {}
        self._retiring = {}
        self._discovery_errors = {}
        self._failures = {}
        self.config = store.load()
        self.member_store = member_store
        self.knowledge_store = knowledge_store
        self.room_state_store = room_state_store
        self._message_watermarks = MessageWatermarks()

    @property
    def load_errors(self):
        return {**self._failures, **self._discovery_errors}

    def is_active(self, name):
        with self._lock:
            record = self.records.get(name)
            return bool(record and record.accepting)

    def _provider(self, feature, room):
        for record in self.records.values():
            if record.accepting and feature in record.spec.provides and record.context.allows_room(room):
                return record

    def feature_options(self, feature, *, room=None):
        with self._lock:
            record = self._provider(feature, room)
            return copy.deepcopy(dict(record.context.config_for(room))) if record else None

    def has_feature(self, feature, *, room=None):
        with self._lock:
            return self._provider(feature, room) is not None

    @contextmanager
    def borrow_service(self, feature, room_id):
        """在切换锁内选定并占用实例，业务调用期间允许其他插件继续分发和切换。"""
        with self._lock:
            record = self._provider(feature, room_id)
            implementation = record.acquire_service(feature) if record else None
        try:
            yield implementation
        finally:
            if implementation is not None:
                with self._lock:
                    record.release_service()

    def cold_enabled(self, room):
        """只有本群同时提供冷处理和艾特回复时才把消息交给冷处理插件。"""
        with self._lock:
            return self.has_feature("chat.cold", room=room) and self.has_feature("chat.mention", room=room)

    def active_commands(self, room):
        """仅取当前已加载的清单。重载失败时，可用命令仍属于旧实例。"""
        with self._lock:
            rows = (dict(active=True, provides=r.spec.provides, commands=r.spec.commands,
                         admin_commands=r.spec.admin_commands) for r in self.records.values()
                    if r.accepting and r.context.allows_room(room))
            return command_catalog(rows, room)

    def discover(self):
        with self._changes:
            self._discovery_errors.clear()
            specs = {}
            for local, root in ((False, self.directory), (True, self.local_directory)):
                if not root.is_dir():
                    continue
                if local:
                    root = packages.checked_path(root)
                for directory in sorted(root.iterdir()):
                    name = directory.name
                    if name.startswith(("_", ".")) or not directory.is_dir():
                        continue
                    if local and (self.directory / name).exists():
                        logger.warning("忽略与官方目录重名的本地插件：%s", name)
                        continue
                    if not local and not (directory / "__init__.py").is_file():
                        continue
                    try:
                        spec = packages.local_spec(directory) if local else spec_for(directory, root)
                    except (ValueError, OSError) as error:
                        self._discovery_errors[name] = str(error)
                        logger.error("插件 %s 清单无效：%s", name, error)
                        continue
                    specs[spec.name] = spec
            return specs

    def contributions(self):
        rows = []
        for spec in sorted(self.discover().values(), key=lambda item: item.name):
            author = spec.author or CONTRIBUTOR_FALLBACK
            pr_author = spec.pull_request_author or author
            contributors = tuple(spec.contributors) or (author,)
            rows.append({"plugin": spec.name, "author": author, "pull_request_author": pr_author,
                         "contributors": contributors, "description": spec.description})
        return rows

    def contribution_rows(self, names=None):
        """供公告使用；指定插件时严格保持声明顺序。"""
        by_name = {row["plugin"]: row for row in self.contributions()}
        return [by_name.get(name, {"plugin": name}) for name in (names if names is not None else by_name)]

    def _participants(self, specs):
        if self.dormant:
            return {n: spec for n, spec in specs.items() if self._enabled(n, spec)}
        return {n: record.spec for n, record in self.records.items() if record.active}

    def _check_dependencies(self, spec, participants):
        if blocked_by_history(self.config, spec.name):
            raise _Dependency(HISTORY_REQUIRED)
        missing = spec.requires - self.capabilities
        if missing:
            raise _Dependency(f"缺少后端能力：{', '.join(sorted(missing))}")
        graph, pending = {}, [spec]
        while pending:
            current = pending.pop()
            if current.name in graph:
                continue
            graph[current.name] = current.dependencies
            missing = current.dependencies - participants.keys() - {spec.name}
            missing |= {n for n in current.dependencies if n in self.records and self.records[n].draining}
            if missing:
                raise _Dependency(f"依赖插件不可用：{', '.join(sorted(missing))}")
            pending.extend(participants[n] for n in current.dependencies if n not in graph)
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as error:
            raise ValueError("插件存在循环依赖") from error
        for name, provider in participants.items():
            overlap = spec.provides & provider.provides
            if name != spec.name and overlap:
                raise RuntimeError(f"插件 {name} 已提供同名功能：{', '.join(sorted(overlap))}")

    def _prepare(self, spec, options):
        context = PluginContext(spec.name, options, self.service, self.capabilities,
                                llm_config_path=self.store.path.parent / self.config.get("llm_config_file", "llm_config.json"),
                                member_store=self.member_store, knowledge_store=self.knowledge_store,
                                room_state_store=self.room_state_store,
                                display_timezone=self.config.get("display_timezone", "Asia/Shanghai"),
                                active_commands=self.active_commands, borrow_service=self.borrow_service,
                                message_watermarks=self._message_watermarks, data_directory=self.data_directory,
                                feature_options=self.feature_options, managed_features="ajie_version" in self.config,
                                media_paths=(media_paths(self.config, self.store.path.parent)
                                             if "ajie_version" in self.config or "media" in self.config else None))
        module = create_module(spec, self.directory)
        record = None
        try:
            module.__loader__.exec_module(module)
            instance = module.Plugin()
            record = PluginRecord(spec, instance, context, module.__name__, self.queue_size)
            if not record.receives_messages and not (spec.api == "v1" and spec.provides):
                raise TypeError("Plugin 必须实现 on_message 或声明提供的功能")
            if spec.api == "v1" and callable(getattr(instance, "on_load", None)):
                context._registering = spec.provides
                try:
                    instance.on_load(context)
                finally:
                    context._registering = ()
            return record
        except BaseException:
            if record:
                record.unload()
            else:
                release_module(module.__name__)
            raise

    def _enabled(self, name, spec):
        return self.config.get("plugins", {}).get(name, {}).get("enabled", spec.default_enabled if spec else False)

    def _order(self, specs):
        names = set(specs) | self.records.keys() | self._discovery_errors.keys() | self.config.get("plugins", {}).keys()
        stopping = {n for n in names if not self._enabled(n, specs.get(n))}
        graph = {n: self.records[n].spec.dependencies & stopping if n in self.records else ()
                 for n in sorted(stopping)}
        order = list(reversed(tuple(TopologicalSorter(graph).static_order())))
        starting = names - stopping
        graph = {n: specs[n].dependencies & starting if n in specs else () for n in sorted(starting)}
        sorter = TopologicalSorter(graph)
        try:
            sorter.prepare()
        except CycleError:
            pass  # 继续加载与循环无关的插件。
        while sorter.is_active():
            ready = sorted(sorter.get_ready())
            order.extend(ready)
            sorter.done(*ready)
        blocked = starting - set(order)
        return order + sorted(blocked), blocked

    def _require_idle(self, name, *, stopping=False):
        retired = self._retiring.get(name)
        if retired:
            if retired.thread.is_alive():
                raise _Busy(f"插件 {name} 正在释放资源，请稍后重试")
            self._retiring.pop(name)
            if retired.unload_error:
                raise RuntimeError(retired.unload_error)
        previous = self.records.get(name)
        if previous and previous.draining:
            raise _Busy(f"插件 {name} 正在完成已接任务，完成后自动停用")
        if previous and not stopping:
            previous.require_idle()
        return previous

    def _switch(self, name, specs, *, changes=None, enabled=None, remove=False, updating=False):
        """先准备候选，再将配置与分发目标一起切换。任何可失败的准备都保留旧实例。"""
        spec = specs.get(name)
        stopping = enabled is False and changes is not None
        previous = self._require_idle(name, stopping=stopping)
        raw = {**self.config.get("plugins", {}).get(name, {}), **(changes or {})}
        if enabled is None:
            enabled = raw.get("enabled", spec.default_enabled if spec else False)
        if type(enabled) is not bool:
            raise ValueError(f"plugins.{name}.enabled 必须为布尔值")
        if not spec and not (previous and not enabled and changes):
            if name in self._discovery_errors:
                raise ValueError(self._discovery_errors[name])
            raise _Missing(f"未找到插件：{name}")
        participants = self._participants(specs)
        if not enabled and (previous or (self.dormant and name in participants)):
            dependents = sorted(n for n, other in participants.items() if name in other.dependencies)
            if dependents:
                raise _Dependency(f"请先停用依赖此插件的插件：{', '.join(dependents)}")
        # 停用期间也要检验已保存的参数。新版若删掉旧字段，配置界面无法再提交它。
        if enabled or (changes and changes.keys() != {"enabled"}) or (updating and raw.keys() - {"enabled"}):
            options = validate_options(spec, raw)
        candidate = None
        if enabled:
            self._check_dependencies(spec, participants)
            if not self.dormant:
                candidate = self._prepare(spec, options)
        if self.dormant and (enabled or (changes is None and not remove)):
            packages.check_sources(spec.path.parent)
        try:
            if candidate and candidate.receives_messages:
                candidate.thread.start()
            with self._lock:
                # 准备期间仍向原实例分发，提交前再次检查期间送达的消息。
                drain = stopping and previous and previous.busy()
                if previous and not stopping:
                    previous.require_idle()
                if remove:
                    self.config = self.store.remove_plugin(name)
                elif changes is not None:
                    if changes.keys() == {"enabled"}:
                        self.config = self.store.set_enabled(name, changes["enabled"])
                    else:
                        self.config = self.store.set_plugin_options(name, changes)
                if drain:
                    # 已受理的队列仍由原实例消费，新消息、服务借用和新依赖从此处停止。
                    previous.draining = True
                    threading.Thread(target=self._drain, args=(previous,),
                                     name=f"Drain.{name}", daemon=True).start()
                    return None
                if candidate:
                    self.records[name] = candidate
                else:
                    self.records.pop(name, None)
        except BaseException:
            if candidate:
                self._finish(candidate)
            raise
        return previous

    def _drain(self, record):
        name = record.spec.name
        # 自定义插件的异步回调只提供 has_pending_callbacks，不能只等消息队列清空。
        while not record.stop_event.wait(0.1):
            if record.busy():
                continue
            with self._changes:
                if not record.active:
                    return
                with self._lock:
                    del self.records[name]
                try:
                    self._finish(record)
                except (Exception, SystemExit) as error:
                    result = self._result(name, record.spec, error)
                else:
                    result = self._result(name, record.spec)
                self._publish({name: record}, [result])
                return

    def _finish(self, record):
        if not record:
            return
        record.deactivate(force=True)
        if not record.join():
            self._retiring[record.spec.name] = record
            raise _Busy(f"插件 {record.spec.name} 的旧实例仍在释放资源")
        if record.unload_error:
            raise RuntimeError(record.unload_error)

    def _result(self, name, spec, error=None):
        active = self.is_active(name)
        enabled = self._enabled(name, spec)
        if error is None:
            self._failures.pop(name, None)
            state = "active" if active else ("enabled" if enabled else "disabled")
            if name in self.records and self.records[name].draining:
                state = "draining"
        elif isinstance(error, _Busy):
            state = "busy"
        elif isinstance(error, _Missing):
            state = "missing"
        elif isinstance(error, _Dependency) and (self.dormant or active or not enabled):
            state = "failed"
        else:
            state = "failed"
            self._failures[name] = str(error) or type(error).__name__
            logger.error("插件 %s 操作失败：%s", name, error)
        return {"ok": error is None, "name": name, "state": state, "enabled": enabled,
                "active": active, "busy": state in ("busy", "draining"),
                "error": (str(error) or type(error).__name__) if error is not None else ""}

    def _publish(self, original, results):
        if not self._on_features_changed or self.dormant:
            return results
        changed = {}
        for row in results:
            name = row["name"]
            before, after = original.get(name), self.records.get(name)
            if before is not after:
                features = frozenset(f for item in (before, after) if item for f in item.spec.provides)
                if features:
                    changed[name] = features
        if changed:
            try:
                self._on_features_changed(frozenset().union(*changed.values()))
            except (Exception, SystemExit) as error:
                detail = f"插件已切换，后台服务应用失败：{error}"
                logger.exception(detail)
                for row in results:
                    if row["name"] in changed:
                        self._failures[row["name"]] = detail
                        row.update(ok=False, state="failed", error=detail)
        return results

    def _change(self, name, *, changes=None, enabled=None, raise_error=False):
        with self._changes:
            original = self.records.copy()
            spec = None
            try:
                validate_name(name)
                specs = self.discover()
                spec = specs.get(name)
                with self.store._write_lock if changes is not None else nullcontext():
                    self.config = self.store.load()
                    previous = self._switch(name, specs, changes=changes, enabled=enabled)
                self._finish(previous)
            except (Exception, SystemExit) as error:
                result = self._result(name, spec, error)
                if raise_error:
                    self._publish(original, [result])
                    raise
            else:
                result = self._result(name, spec)
            return self._publish(original, [result])[0]

    def load_one(self, name):
        return self._change(name, enabled=True, raise_error=True)

    def enable(self, name):
        return self._change(name, changes={"enabled": True})

    def disable(self, name, *, persist=True):
        return self._change(name, changes={"enabled": False} if persist else None, enabled=False)

    def configure(self, name, changes):
        if not isinstance(changes, dict):
            raise ValueError("插件参数应为对象")
        return self._change(name, changes=changes)

    def reload(self, name=None):
        if name is not None:
            return [self._change(name)]
        with self._changes:
            original = self.records.copy()
            specs = self.discover()
            try:
                self.config = self.store.load()
            except (ValueError, OSError) as error:
                return [self._result(n, specs.get(n), error) for n in self._order(specs)[0]]
            names, blocked = self._order(specs)
            results = []
            for target in names:
                spec = specs.get(target)
                try:
                    if target in blocked:
                        raise ValueError("插件依赖存在循环，无法按顺序加载")
                    self._finish(self._switch(target, specs))
                except (Exception, SystemExit) as error:
                    results.append(self._result(target, spec, error))
                else:
                    results.append(self._result(target, spec))
            return self._publish(original, results)

    def install(self, source, *, trusted=False):
        return self._package("", source, trusted, installing=True)

    def update(self, name, source, *, trusted=False):
        return self._package(name, source, trusted)

    def uninstall(self, name):
        return self._package(name, None, False, remove=True)

    @contextmanager
    def _pause(self, name):
        # 旧实例可能按 __file__ 读取资源。换包期间仅暂停它，新消息留在原队列。
        with self._lock:
            previous = self._require_idle(name)
            if previous:
                previous.ready.clear()
        try:
            yield
        finally:
            if previous:
                previous.ready.set()

    def _package(self, name, source, trusted, *, installing=False, remove=False):
        with self._changes:
            original = self.records.copy()
            spec = None
            try:
                if not remove:
                    supplied, source = packages.read_source(source, trusted)
                    if installing:
                        name = supplied
                    elif supplied != name:
                        raise ValueError("更新包与目标插件名称不一致")
                validate_name(name)
                specs = self.discover()
                spec = specs.get(name)
                target = packages.package_target(self.directory, self.local_directory, name, installing=installing)
                with nullcontext() if remove else packages.staged(target, source) as candidate:
                    with self.store._write_lock, self._pause(name):
                        self.config = self.store.load()
                        with packages.mounted(target, candidate):
                            if not remove:
                                specs[name] = packages.local_spec(target)
                            previous = self._switch(name, specs,
                                                    changes={"enabled": False} if installing else None,
                                                     enabled=False if remove else None, remove=remove,
                                                     updating=not (installing or remove))
                            spec = None if remove else specs[name]
                self._finish(previous)
            except (Exception, SystemExit) as error:
                result = self._result(name, spec, error)
            else:
                result = self._result(name, spec)
            return self._publish(original, [result])[0]

    def capture(self, message):
        return self._message_watermarks.capture(message)

    def dispatch(self, message):
        # 同时支持直接分发（测试/嵌入入口）；正常入口已在落库前 capture。
        message = self.capture(message)
        if message.is_group and self.room_state_store is not None:
            try:
                states = self.room_state_store.snapshot(message.chat_id)
            except Exception:
                logger.warning("读取群功能快照失败，消息继续分发", exc_info=True)
                states = {}
            data = {**message.data, "room_states": states}
            if data.get("cold_at_ingress") or (
                    not message.is_self and cold_state.member_active(states.get(cold_state.FEATURE), message.sender_id)):
                if not isinstance(self.config, dict) or "ajie_version" not in self.config or self.cold_enabled(message.chat_id):
                    data["cold_at_ingress"] = True
                else:
                    data.pop("cold_at_ingress", None)
            message = replace(message, data=types.MappingProxyType(data))
        with self._lock:
            for record in self.records.values():
                if message.data.get("cold_at_ingress") and not getattr(record.instance, "handles_cold_messages", False):
                    continue
                record.enqueue(message)

    def _busy(self, name, record):
        retiring = self._retiring.get(name)
        return bool((retiring and retiring.thread.is_alive()) or (record and record.active and (record.draining or record.busy())))

    def activity(self):
        """仅查看已加载的实例。状态变化时由管理台重新取完整清单，计数不触发扫描。"""
        with self._changes:
            states = {}
            counts = {}
            for name in self.records.keys() | self._retiring.keys():
                record = self.records.get(name)
                try:
                    busy = self._busy(name, record)
                except (Exception, SystemExit) as problem:
                    busy = str(problem)
                states[name] = (busy, bool(record and record.accepting), record.last_error if record else "")
                if record:
                    counts[name] = dict(handled=record.handled, dropped=record.dropped, errors=record.errors)
            return (states, self.load_errors), counts

    def status(self):
        with self._changes:
            specs = self.discover()
            rows = []
            errors = self.load_errors
            participants = self._participants(specs)
            for name in sorted(self._order(specs)[0]):
                record = self.records.get(name)
                spec = specs.get(name)
                enabled = self._enabled(name, spec)
                active = bool(record and record.accepting)
                missing = spec.requires - self.capabilities if spec else ()
                dependencies = spec.dependencies if spec else frozenset()
                missing_dependencies = sorted(dependencies - participants.keys())
                options = copy.deepcopy(self.config.get("plugins", {}).get(name, {}))
                error = errors.get(name, "")
                busy = False
                try:
                    busy = self._busy(name, record)
                    if spec:
                        options = validate_options(spec, options)
                except (Exception, SystemExit) as problem:
                    if enabled:
                        error = error or str(problem)
                if record and record.draining:
                    state = "draining"
                elif busy:
                    state = "busy"
                elif name in self._discovery_errors:
                    state = "failed"
                elif not spec:
                    state, error = "missing", f"未找到插件：{name}"
                elif error:
                    state = "failed"
                else:
                    state = "active" if active else ("enabled" if enabled else "disabled")
                rows.append({
                    "name": name, "active": active, "enabled": enabled, "state": state, "busy": busy,
                    "api": spec.api if spec else "unknown", "source": spec.source if spec else "missing",
                    "version": spec.version if spec else "", "description": spec.description if spec else "",
                    "services": sorted(spec.services) if spec else [],
                    "optional_services": sorted(spec.optional_services) if spec else [],
                    "missing_capabilities": sorted(missing), "dependencies": sorted(dependencies),
                    "requires": sorted(spec.requires) if spec else [],
                    "missing_dependencies": missing_dependencies, "provides": sorted(spec.provides) if spec else [],
                    "commands": spec.commands if spec else {}, "admin_commands": spec.admin_commands if spec else {},
                    "options": options, "schema": option_schema(spec) if spec else {},
                    "handled": record.handled if record else 0, "errors": record.errors if record else 0,
                    "dropped": record.dropped if record else 0,
                    "error": error or (record.last_error if record else ""),
                })
            return rows

    def shutdown(self):
        """有界等待，在途回调和清理超时的实例保留到下次停止确认。"""
        with self._changes:
            with self._lock:
                records = tuple(self.records.values()) + tuple(self._retiring.values())
                for record in records:
                    record.deactivate(force=True)
            pending = []
            for record in records:
                name = record.spec.name
                if record.join():
                    with self._lock:
                        for collection in (self.records, self._retiring):
                            if collection.get(name) is record:
                                collection.pop(name)
                elif name not in pending:
                    pending.append(name)
            return pending
