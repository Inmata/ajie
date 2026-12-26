"""Local read-only evidence query. Run with python -B -m tools.trace_query.

For protected stores pass the active --policy-file and a permitted --scope, or
use --request-stdin with JSON {account, room, native_number? or phrase?}. Never place raw
account, room, message numbers or content on a command line.
"""
import argparse
import json
import sys

from wxbot_framework.diagnostics.reader import query


def _invoke(options):
    request = options.pop("request_stdin")
    native = options.pop("native_stdin")
    if request or native:
        data = sys.stdin.buffer.read(2049)
        if len(data) > 2048:
            raise ValueError
        if request:
            identity = json.loads(data.decode("utf-8"))
            if (type(identity) is not dict or not {"account", "room"} <= identity.keys()
                    or identity.keys() - {"account", "room", "native_number", "phrase"}
                    or any(type(value) is not str for value in identity.values())):
                raise ValueError
            options.update(identity)
        else:
            options["native_number"] = data.decode("ascii").strip()
    return query(**options, require_policy=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", help="dedicated local diagnostic directory")
    parser.add_argument("view", choices=("find", "trace", "impact", "health"))
    parser.add_argument("--policy-file", help="active bot configuration; not an LLM configuration")
    parser.add_argument("--management", action="store_true",
                        help="only metadata from authorized private maintenance commands (with --policy-file)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--native-stdin", action="store_true", help="one native number via stdin")
    mode.add_argument("--request-stdin", action="store_true", help="bounded scoped request via stdin")
    for field in ("root", "scope", "subject", "parent"):
        parser.add_argument("--" + field, help="opaque 32-hex diagnostic reference")
    parser.add_argument("--start-ns", type=int, help="UTC inclusive lower bound")
    parser.add_argument("--end-ns", type=int, help="UTC exclusive upper bound")
    parser.add_argument("--cursor", help="signed next_cursor, valid 60s; repeat filters and stdin; "
                        "fixed append cutoff, expiry and permissions rechecked on each page")
    parser.add_argument("--after", type=int, default=0, help="legacy position only, no snapshot guarantee")
    parser.add_argument("--limit", type=int, default=50)
    try:
        result = _invoke(vars(parser.parse_args(argv)))
    except (OSError, ValueError, RecursionError):
        result = {"status": "invalid", "rows": []}
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    return 0 if result["status"] in ("ok", "not_observed", "partial", "pending_write", "origin_only") else 1


if __name__ == "__main__":
    raise SystemExit(main())
