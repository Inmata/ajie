"""Record the configured local gateway's actual responses during an isolated replay."""

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite
import subprocess
from time import monotonic_ns
from urllib.parse import urlsplit
from unittest.mock import patch

from tools.acceptance.report import attempt_timings, normalize_usage


@dataclass(frozen=True)
class FixedRoute:
    model: str
    effort: str | None = None
    tier: str | None = None

    def __post_init__(self):
        provider, separator, model = self.model.partition("/")
        if not separator or not provider or not model or provider in {"group", "auto"} or "#" in self.model:
            raise ValueError("固定模型须写成供应商/模型，使用配置好的直连路由")

    def pin(self, request, payload):
        payload["model"] = self.model
        if self.effort is not None:
            payload["reasoning_effort"] = self.effort
        if self.tier is not None:
            payload["service_tier"] = self.tier
        request.data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def serves(self, name):
        return name in (self.model, self.model.split("/", 1)[1])

    def verified(self, event):
        return (event.get("pinned_route") is True and event.get("model") == self.model
                and event.get("provider") == self.model.split("/", 1)[0] and self.serves(event.get("served_model"))
                and (self.effort is None or event.get("reasoning_effort") == self.effort)
                and (self.tier is None or (event.get("tier_sent") == self.tier
                    and (not event.get("tier_served") or event["tier_served"] == self.tier)))
                and event.get("gateway_tries") in ("", "1"))


HELIUM_LOW = FixedRoute("agy-tui/gemini-helium", "low")


def add_route_options(parser):
    route = parser.add_mutually_exclusive_group()
    route.add_argument("--helium-low", action="store_true", help="直连 agy-tui/gemini-helium，low 推理")
    route.add_argument("--fixed-model", help="直连模型，格式为供应商/模型")
    parser.add_argument("--reasoning-effort", help="为 --fixed-model 固定推理档")
    parser.add_argument("--service-tier", help="为 --fixed-model 固定服务档")


def route_from_args(parser, args):
    if (args.reasoning_effort or args.service_tier) and not args.fixed_model:
        parser.error("推理档和服务档须与 --fixed-model 一起传入")
    if (args.helium_low or args.fixed_model) and args.gateway_config is None:
        parser.error("直连模型须与 --gateway-config 一起传入")
    if args.helium_low:
        return HELIUM_LOW
    if args.fixed_model:
        try:
            return FixedRoute(args.fixed_model, args.reasoning_effort, args.service_tier)
        except ValueError as exc:
            parser.error(str(exc))


def configured_ports(path):
    options = json.loads(path.read_text(encoding="utf-8-sig"))
    ports = set()
    for section in (options, options.get("jev", {})):
        parsed = urlsplit(section.get("base_url", options["base_url"]))
        if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("回放只允许现用配置中的本机模型网关")
        ports.add(parsed.port or (443 if parsed.scheme == "https" else 80))
    return ports


class ObservedResponse:
    def __init__(self, response, data):
        self.response = response
        self.data = data

    def __getattr__(self, name):
        return getattr(self.response, name)

    def read(self, *args, **kwargs):
        chunk = self.response.read(*args, **kwargs)
        self.data.extend(chunk)
        return chunk

    def read1(self, *args, **kwargs):
        chunk = getattr(self.response, "read1", self.response.read)(*args, **kwargs)
        self.data.extend(chunk)
        return chunk


def offline_judge(client, payload, *, timeout=None):
    """合成普通对话的判断器固定为无附加动作。均匀投票会让历史四类的合计过线。"""
    answers = {}
    for key, item in payload["questions"].items():
        if item["type"] == "noul":
            answers[key] = {"noul": 0.0}
        else:
            labels = item["criteria"]
            neutral = next((name for name in ("none", "no", "other", "skip") if name in labels), None)
            answers[key] = {"probabilities": {label: float(label == neutral) if neutral else 1 / len(labels)
                                              for label in labels}}
    return answers


def monitor_gateway(stack, events, current_case, anchors, *, route=None):
    from wxbot_framework.integrations import jev, llm
    from wxbot_framework.integrations.deadline_http import build_deadline_opener
    from wxbot_framework.integrations.reply_budget import CURRENT

    pending = ContextVar("acceptance_http")

    def checked(original):
        @contextmanager
        def measure(*args, **kwargs):
            # HTTP 成功之后客户端还要核实正文、长度与过滤状态。
            data = {}
            token = pending.set(data)
            try:
                with original(*args, **kwargs) as measurement:
                    yield measurement
            except BaseException as exc:
                data.update(status="failed", error=type(exc).__name__)
                raise
            finally:
                pending.reset(token)
                if "key" in data:
                    events.emit(data.pop("key"), "model", **data)
        return measure

    def observed(original, kind):
        @contextmanager
        def open_request(request, *args, **kwargs):
            budget = CURRENT.get()
            key = current_case.get() or anchors.get(budget.source_id if budget is not None else None)
            if key is None:
                raise OSError("隔离模型请求缺少案例锚点")
            payload = json.loads(request.data)
            pinned = route is not None and kind == "回复模型"
            if pinned:
                route.pin(request, payload)
            model = payload["model"]
            start = monotonic_ns()
            data = bytearray()
            http_status = None
            result = {}
            route_mismatch = False
            try:
                with original(request, *args, **kwargs) as response:
                    http_status = response.status
                    yield ObservedResponse(response, data)
                try:
                    decoded = json.loads(data)
                except ValueError:
                    decoded = None
                if isinstance(decoded, dict):
                    result = decoded
                if pinned and not route.serves(result.get("model")):
                    route_mismatch = True
                    events.block(key, "固定模型请求的响应模型不匹配")
                    raise OSError("固定模型请求的响应模型不匹配")
            except OSError as exc:
                http_status = getattr(exc, "code", http_status)
                raise
            finally:
                counts = normalize_usage(result)
                usage = dict(prompt_tokens=counts["input_tokens"], completion_tokens=counts["output_tokens"],
                             prompt_tokens_details={"cached_tokens": counts["cache_read_tokens"]},
                             cache_write_tokens=counts["cache_write_tokens"])
                evidence = {}
                if events.capture_http:
                    session_headers = {"x-magpie-session", "x-magpie-conversation"}
                    evidence.update(http_request=json.loads(request.data), http_response=result or None,
                                    http_session_headers={key.lower(): value for key, value in request.header_items()
                                                          if key.lower() in session_headers})
                session = next((value for name, value in request.header_items()
                                if name.lower() in ("x-magpie-session", "x-magpie-conversation")), None)
                pending.get().update(key=key, start_ns=start, provider=events.gateway_name, model=model,
                            _request_session=session,
                            served_model=result.get("model"), response_id=result.get("id"),
                            purpose=(budget.stage if budget is not None else None) or kind,
                            usage=usage, usage_source=events.gateway_usage, fixture=events.capture_http and events.gateway_usage == "fixture",
                            pinned_route=pinned, route_mismatch=route_mismatch, request_sha256=sha256(request.data).hexdigest(),
                            requested_tier=route.tier if pinned else None,
                            status="ok", error=None, http_status=http_status, **evidence)
        return open_request

    if route is not None:
        stack.enter_context(patch.object(jev.JevClient, "_post", offline_judge))
    for module, kind in ((llm, "回复模型"), (jev, "意图判断")):
        stack.enter_context(patch.object(module, "model_call", checked(module.model_call)))
        stack.enter_context(patch.object(module, "_opener", build_deadline_opener(proxies={})))
        stack.enter_context(patch.object(module, "urlopen", observed(module.urlopen, kind)))


def retry_evidence(row):
    route_id, tries = row.get("route_id"), row.get("tries")
    if not (route_id and route_id.isdecimal() and tries and tries.isdecimal() and int(tries) > 1):
        return None
    try:
        raw = subprocess.run(["magpie", "route", route_id, "--json"], check=True, capture_output=True,
                             timeout=15, encoding="utf-8")
        route = json.loads(raw.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if (not isinstance(route, dict) or str(route.get("id")) != route_id or route.get("asked") != row["requested_model"]
            or not route.get("done") or route.get("status") != 200):
        return None
    attempts = route.get("tries")
    timings = attempt_timings(attempts, tries)
    if timings and all(attempt.get("done") for attempt in attempts):
        return timings
    return None


def reconcile_billing(events, gateway_rows):
    response_occurrences = Counter(row.get("response_id") for row in events if row["kind"] == "model")
    charges = {}
    gateway_occurrences = Counter(row.get("response_id") for row in gateway_rows if row.get("response_id"))
    for row in gateway_rows:
        key = row.get("response_id")
        if key and row.get("status") == "200" and gateway_occurrences[key] == response_occurrences[key] == 1:
            charges[key] = row
    for event in events:
        row = charges.get(event.get("response_id")) if event["kind"] == "model" else None
        if not row or row.get("requested_model") != event.get("model"):
            yield event
            continue
        try:
            cost = float(row.get("cost_usd"))
        except (ValueError, TypeError):
            cost = None
        if cost is not None and (not isfinite(cost) or cost < 0):
            cost = None
        yield dict(event, cost_usd=cost, cost_source="Magpie 账单响应编号" if cost is not None else None,
                   provider=row.get("provider") or event.get("provider"),
                   served_model=row.get("served_model") or event.get("served_model"),
                   reasoning_effort=row.get("effort"), tier_sent=row.get("tier_sent"),
                   tier_served=row.get("tier_served"), gateway_tries=row.get("tries"),
                   gateway_attempts=retry_evidence(row),
                   provider_account_key=row.get("provider_key_id") or row.get("provider_account"))
