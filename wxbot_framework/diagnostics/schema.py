"""Small immutable input contract. Do not accept labels from external text."""
from hashlib import blake2b
from math import isfinite
from re import compile

from .stations import EDGES, PLUGINS, STATIONS, TAGS

_ID = compile("[a-f0-9]{32}").fullmatch
_DOMAIN = {"plugin": PLUGINS, "edge": EDGES}
LABELS = frozenset("""
reason status route plugin medium stage reason_code source action mode role
choice phase state tool edge outcome
""".split())
SCALARS = frozenset("""
msg_type is_self is_group quoted mentions ordinal byte_size duration_ns delay_ms attempt_no
any_id submitted observed matched_count derived session_bound body_checked key_present
attempt count limit bytes duration_ms revision selected position probability gap
threshold margin attached directed competing ready required queued accepted confirmed
has_number automatic fallback available solo matched index total offset returned kept
batch rank actual expected score allowed cached truncated complete mentioned same_target
from_quote chars fixed epoch present rate timeout_ms has_token lock_wait_ns boundary_ns version scene_expected
input_tokens output_tokens cache_read_tokens cache_write_tokens usage_reported start_ns
""".split())
REFS = frozenset("""
target_ref version_ref clip_ref catalog_ref artifact_ref native_ref link_ref
model_ref actual_model_ref response_ref revision_ref
""".split())


def identifier(value):
    return type(value) is str and _ID(value) is not None


def token(key, *parts):
    """Domain-separated, framed, keyed reference. Never hash a body or an artifact."""
    try:
        h = blake2b(key=key, digest_size=16)
        for value in parts:
            if type(value) is int and value.bit_length() <= 64:
                block = b"i" + str(value).encode("ascii")
            elif type(value) is str and 0 < len(value) <= 256:
                block = b"s" + value.encode("utf-8")
            else:
                return None
            h.update(len(block).to_bytes(2, "big"))
            h.update(block)
        return h.hexdigest()
    except Exception:
        return None


def valid(kind, refs, fields):
    if type(kind) is not str or len(kind) > 64 or kind not in STATIONS or len(fields) > 24:
        return False
    if any(v is not None and not identifier(v) for v in refs):
        return False
    for field, value in fields.items():
        if type(field) is not str or len(field) > 32:
            return False
        if field in REFS:
            if value is not None and not identifier(value):
                return False
        elif field in LABELS:
            if value is not None and (type(value) is not str or len(value) > 48
                                      or value not in _DOMAIN.get(field, TAGS)):
                return False
        elif field in SCALARS:
            if value is None or type(value) is bool:
                continue
            if type(value) is int and value.bit_length() <= 63:
                continue
            if type(value) is float and isfinite(value):
                continue
            return False
        else:
            return False
    return True
