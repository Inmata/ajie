"""为本地验收保留同一请求的时间、交付状态与模型用量。"""

from contextlib import contextmanager
from contextvars import ContextVar
import json
import logging
from time import monotonic_ns, time_ns
from uuid import uuid4

from .. import diagnostics as diag


_log = logging.getLogger(__name__)
DELIVERY_PURPOSE = ContextVar("reply_delivery_purpose", default="answer")
_TOKEN_FIELDS = (
    "prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens",
    "prompt_cache_hit_tokens", "prompt_cache_miss_tokens", "cache_read_input_tokens",
    "cache_creation_input_tokens", "cached_tokens", "cache_creation_tokens", "cache_read_tokens", "cache_write_tokens",
    "reasoning_tokens", "promptTokenCount", "candidatesTokenCount", "cachedContentTokenCount", "thoughtsTokenCount",
)
_TOKEN_DETAILS = ("prompt_tokens_details", "input_tokens_details", "completion_tokens_details", "output_tokens_details")


def emit(kind, *, source_id=None, **fields):
    from .reply_budget import CURRENT

    if not _log.isEnabledFor(logging.INFO):
        return
    budget = CURRENT.get()
    if source_id is None and budget is not None:
        source_id = budget.source_id
    record = dict(kind=kind, mono_ns=monotonic_ns(), utc_ns=time_ns(), source_id=source_id, **fields)
    _log.info("回复性能 %s", json.dumps(record, ensure_ascii=False, separators=(",", ":")))


def usage_metadata(payload):
    """只取供应商读数和响应标识，避免记录正文、输入及响应扩展字段。"""
    if not isinstance(payload, dict):
        return {}
    record = {name: payload[key] for key, name in (("id", "response_id"), ("model", "response_model"))
              if isinstance(payload.get(key), str)}
    for key in ("usage", "usageMetadata"):
        values = payload.get(key)
        if not isinstance(values, dict):
            continue
        safe = {field: values[field] for field in _TOKEN_FIELDS if type(values.get(field)) is int}
        for field in _TOKEN_DETAILS:
            details = values.get(field)
            if isinstance(details, dict):
                safe[field] = {name: details[name] for name in _TOKEN_FIELDS if type(details.get(name)) is int}
        record[key] = safe
    return record


def _reference(namespace, value):
    return diag.ref(f"{namespace}:{value}") if type(value) is str and 0 < len(value) <= 192 else None


def _usage(result):
    """只保留供应商主动返回的非负读数。缓存是否包含在输入里随上游口径而异。"""
    sources = [result[k] for k in ("usage", "usageMetadata") if type(result.get(k)) is dict]
    details = [u[k] for u in sources for k in ("prompt_tokens_details", "input_tokens_details")
               if type(u.get(k)) is dict]

    def count(records, *keys):
        return next((r[k] for r in records for k in keys
                     if type(r.get(k)) is int and 0 <= r[k] < 2**63), None)

    return dict(input_tokens=count(sources, "input_tokens", "prompt_tokens", "promptTokenCount"),
                output_tokens=count(sources, "output_tokens", "completion_tokens", "candidatesTokenCount"),
                cache_read_tokens=count(details + sources, "cached_tokens", "cache_read_tokens",
                                        "prompt_cache_hit_tokens", "cache_read_input_tokens", "cachedContentTokenCount"),
                cache_write_tokens=count(details + sources, "cache_write_tokens", "cache_creation_tokens",
                                         "cache_creation_input_tokens"), usage_reported=any(sources))


_ERRORS = {"LLMTimeoutError": "timeout", "TimeoutError": "timeout", "LLMConnectionError": "connection",
           "LLMFormatError": "format", "JevFormatError": "format", "LLMContentBlocked": "blocked",
           "LLMAuthError": "authorization", "JevAuthError": "authorization", "ReplyExpired": "deadline",
           "SnapshotExpired": "snapshot_expired"}


def model_error_reason(error):
    if not error:
        return None
    return _ERRORS.get(error, "model_error") if isinstance(error, str) else "model_error"


class _Measurement(dict):
    # 只有字典中的用量字段会进入性能日志。
    output = None


def _inputs(request):
    if not request or not diag.capturing():
        return None
    if "questions" in request:
        return (("判断输入", diag.scene_text(request["state"])), ("判据", diag.scene_text(request["questions"])))
    labels = {"system": "系统提示词", "assistant": "历史答复", "user": "历史发言"}
    messages = request["messages"]
    return [("本轮输入" if i == len(messages) - 1 else labels.get(m["role"], "上下文"), m["content"])
            for i, m in enumerate(messages)]


def _outputs(request, result):
    if not request or not diag.capturing():
        return None
    output = result.output
    if "questions" in request:
        scores = {}
        for key, q in request["questions"].items():
            answer = (output or {}).get(key)
            if type(answer) is not dict:
                continue
            votes = answer.get("probabilities")
            if type(votes) is dict:
                scores[key] = {choice: votes[choice] for choice in q["criteria"]
                               if type(votes.get(choice)) in (float, int)}
            elif type(answer.get("noul")) in (float, int):
                scores[key] = answer["noul"]
        output = diag.scene_text(scores) if scores else None
    return (("请求模型", request.get("model")), ("返回模型", result.get("response_model")),
            ("推理档", request.get("reasoning_effort")), ("判断分数" if "questions" in request else "模型返回", output))


@contextmanager
def model_call(provider, model, *, request=None, **fields):
    from .reply_budget import CURRENT

    budget = CURRENT.get()
    start_ns = monotonic_ns()
    call_id = uuid4().hex
    details = dict(provider=provider, model=model, call_id=call_id, start_ns=start_ns,
                   purpose=budget.stage if budget is not None else None, **fields)
    result = _Measurement()
    error = None
    emit("model_start", **details)
    root = diag.current_root() if diag.active() else None
    scope = diag.current_scope() if root else None
    if scope:
        from ..conversation.foreground_trace import ACTION
        parent = ACTION.get()
        attempt = diag.ref(f"model-call:{call_id}")
        configured = _reference("requested-model", model)
        stage = ({"理解问题":"intent", "写回复":"write", "点名后的文字答复":"write", "查群聊资料":"local_history",
                  "确认取材范围":"history_scope", "看图":"vision", "查公开资料":"public_search"}
                 .get(details["purpose"], "other"))
        mode = "judge" if fields.get("format") == "jev" else "generation"
        diag.emit("model.attempt", root=root, scope=scope, parent=parent, subject=attempt, stage=stage, mode=mode,
                  status="started", model_ref=configured, start_ns=start_ns, timeout_ms=fields.get("timeout_ms"),
                  scene=_inputs(request))
    try:
        yield result
    except BaseException as exc:
        error = type(exc).__name__
        raise
    finally:
        emit("model", **details, **result, error=error)
        if scope:
            actual = result.get("response_model") or result.get("model")
            observed_model = _reference("observed-model", actual)
            response = result.get("response_id") or result.get("id")
            response_ref = _reference("provider-response", response)
            diag.emit("model.attempt", root=root, scope=scope, parent=parent, subject=attempt, stage=stage, mode=mode,
                      status="failed" if error else "returned", model_ref=configured,
                      actual_model_ref=observed_model, response_ref=response_ref,
                      reason=model_error_reason(error),
                      start_ns=start_ns, duration_ns=monotonic_ns()-start_ns, scene=_outputs(request, result),
                      **_usage(result))
