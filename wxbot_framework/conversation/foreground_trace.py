"""Local decision evidence for authorized foreground work.

Anonymous event fields never include message contents. Only the separate,
opt-in encrypted scene can carry selected text. Source row identifiers are opaque
within a run and may be compared only inside the same scope.
"""
from contextlib import nullcontext
from contextvars import ContextVar
from itertools import islice

from .. import diagnostics as diag

# Scoped to a synchronous tool call or a specific reply draft.
ACTION = ContextVar("foreground_action", default=None)

_ROUTES = {"近期点评": "recent", "人物详析": "profile", "定向查找": "fact",
           "群内取材": "research", "按需": "on_demand", "未判定": "unknown"}
_TOOLS = frozenset({
    "history_stats", "search_messages", "read_profile", "summarize_person",
    "read_corrections", "search_public", "read_memory", "find_people", "read_context",
})
_PHASES = frozenset({
    "next", "authority", "source", "quote_audience", "ref", "handoff",
    "amend", "scope", "history", "public", "correction", "available_source",
    "continue_history", "picture_relation", "image_detail", "image_resume",
})
_CHOICES = frozenset({
    "silent", "text", "delivery_status", "song", "song_any", "song_list", "create", "edit",
    "ask_song", "ask_asset", "ask_region", "ask_spec", "legacy", "clarify",
    "paused", "image_input", "text_input", "field_input", "safe_text",
    "ambient", "bot", "yes", "no", "none", "use", "independent", "same",
    "recent", "profile", "fact", "research", "other", "topic", "person",
    "material", "given", "lookup", "prior_quote", "present", "asset",
    "image_picture", "image_words", "image_provide", "image_delegate",
    "image_revise_sources", "image_status", "image_cancel", "image_new",
    "image_replace", "delegate", "provide", "confirm",
})


def enabled():
    return diag.active() and diag.current_root() is not None and diag.current_scope() is not None


def message_scope(message):
    root = getattr(message, "trace_ref", None)
    scope = getattr(message, "trace_scope", None)
    if not diag.active():
        return nullcontext()
    # Don't attach an unobservable or expired input to an enclosing request.
    return diag.bound(root if scope else None, scope=scope if root else None)


def row_ref(value):
    if type(value) is int and 0 < value and value.bit_length() <= 63:
        return diag.ref(f"row:{diag.current_scope()}:{value}")
    return None


def native_ref(value):
    from .outbound import native_key
    if type(value) not in (int, str) or type(value) is str and len(value) > 128:
        return None
    number = native_key(value)
    return diag.ref(f"native:{diag.current_scope()}:{number}") if number else None


def source_ref(value):
    if type(value) is str and len(value) <= 24 and value.startswith("E") and value[1:].isascii() and value[1:].isdigit():
        return diag.ref(f"source:{diag.current_scope()}:{diag.current_root()}:{value}")
    return None


def public_ref(value):
    # Only a bounded authorized egress projection; no raw candidate or quoted body.
    if type(value) is str and 0 < len(value) <= 200:
        return diag.ref(f"public:{diag.current_scope()}:{value}")
    return None


def route(value):
    return _ROUTES.get(value, "unknown") if type(value) is str else "unknown"


def tool(value):
    return value if type(value) is str and value in _TOOLS else "unknown"


def choice(value):
    return value if type(value) is str and value in _CHOICES else "other_option"


# The normal evidence budget is 100 items plus up to 20 plan actions. Never
# let a larger catalog or repeated references turn into unbounded producer work.
_DETAIL_LIMIT = 128
_PHASE_BY_SOURCE = {"history.row": "rows", "history.chosen": "chosen", "public.chosen": "public",
                    "writer.message": "messages", "writer.source": "sources"}


def _coverage(parent, phase, total, kept, limit=_DETAIL_LIMIT, *, position=None):
    # 'kept' counts producer admissions only, NOT committed rows. Reader gaps,
    # watermarks and page limits must still be checked after this boundary.
    diag.emit("front.coverage", parent=parent, phase=phase, position=position, total=total, kept=kept,
              limit=limit, truncated=total > limit, complete=kept == total,
              state="queued" if kept == total else "limited")


def votes(kind, decision, questions, scores):
    """Use the local question catalog as the domain, never log model keys."""
    if not enabled():
        return
    remaining = _DETAIL_LIMIT
    # Jev accepts at most 64 questions. Preserve the real size if a later
    # protocol or an offline substitute presents more.
    schedule = islice(questions.items(), 64)
    completed = 0
    for position, (key, spec) in enumerate(schedule):
        phase = key if key in _PHASES else "extra"
        values = scores.get(key) if isinstance(scores, dict) else None
        options = spec[1]
        admitted = 0
        available = remaining
        for index, option in enumerate(islice(options, available)):
            remaining -= 1
            score = values.get(option) if isinstance(values, dict) else None
            target = (row_ref(int(option)) if phase in ("ref", "handoff")
                      and isinstance(option, str) and option.isascii() and option.isdigit()
                      and len(option) <= 19 else None)
            event = diag.emit(kind, parent=decision, phase=phase, position=position, index=index,
                              choice="row" if target else choice(option), target_ref=target,
                              score=score if type(score) in (int, float) else None, total=len(options))
            admitted += event is not None
        if admitted != len(options):
            _coverage(decision, "votes", len(options), admitted, available, position=position)
        else:
            completed += 1
    _coverage(decision, "questions", len(questions), completed, 64)


def sources(kind, parent, rows):
    """Input order and version, without copying or hashing any text."""
    if not enabled() or not isinstance(rows, (tuple, list)):
        return
    total = len(rows)
    phase = _PHASE_BY_SOURCE[kind]
    if total > _DETAIL_LIMIT:
        diag.emit("front.provenance", parent=parent, phase=phase, total=total, limit=_DETAIL_LIMIT, truncated=True)
    kept = 0
    for i, row in enumerate(islice(rows, _DETAIL_LIMIT)):
        if isinstance(row, dict):
            event = diag.emit(kind, parent=parent, index=i, total=total,
                              target_ref=row_ref(row.get("消息编号", row.get("id"))),
                              version_ref=source_ref(row.get("来源编号")), offset=row.get("起点", 0))
            kept += event is not None
    _coverage(parent, phase, total, kept)


def citations(parent, references):
    kept = 0
    for i, name in enumerate(islice(references, _DETAIL_LIMIT)):
        event = diag.emit("writer.citation", parent=parent, index=i, total=len(references), version_ref=source_ref(name))
        kept += event is not None
    _coverage(parent, "citations", len(references), kept)
