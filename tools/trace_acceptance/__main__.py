"""Run the pre-registered synthetic calibration; store only local measurement artifacts."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
from time import get_clock_info

from .modes import MODES
from .probe import measure, workload
from .report import DRAWS, MIN_TAIL_ROWS, MIN_WINDOWS, SEED, compare


ROOT = Path(__file__).resolve().parents[2]


def stable(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")


def put(path, value):
    with path.open("xb") as output:
        output.write(stable(value))
    return sha256(path.read_bytes()).hexdigest()


def version():
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT):
        raise RuntimeError("record a clean candidate commit before measurement")
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()


def now():
    return datetime.now(timezone.utc).isoformat()


def run(args):
    build = version()
    if args.route == "mention":
        from .mention import cases as mention_cases
        cases = mention_cases()
    else:
        cases = workload(args.rounds)
    out = ROOT / ".runtime" / "trace-acceptance" / (datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-" + args.compare)
    out.mkdir(parents=True)
    plan = dict(schema=1, started_utc=now(), build=build, system=platform.system(),
                processor=platform.machine(), cpus=os.cpu_count(), python=sys.version,
                clock=vars(get_clock_info("monotonic")), route=args.route,
                gap_ms=args.gap_ms if args.route == "shared" else None,
                media_bytes=args.media_bytes if args.route == "shared" else None,
                design="adjacent paired windows; AB BA alternating; fresh processes; "
                       + ("cold serial 3-turn @ series" if args.route == "mention" else "warmup per window"),
                order=["ab" if i % 2 == 0 else "ba" for i in range(args.windows)],
                modes=dict(a="off", b={"aa":"off", "ab":"active"}.get(args.compare, args.compare)),
                cases=cases, manifest_sha256=sha256(stable(cases)).hexdigest(),
                bootstrap=dict(draws=DRAWS, seed=SEED, resample="paired windows", upper_percent=95,
                               min_rows=MIN_TAIL_ROWS, min_windows=MIN_WINDOWS),
                limits=dict(unexpected_effect_differences=0, timing=None, resources=None,
                            owner_approval=False, allowed_to_release=False))
    digest = put(out / "plan.json", plan)
    print(out, "plan_sha256="+digest, flush=True)
    pairs, results = [], {}
    for i, order in enumerate(plan["order"]):
        window = {}
        for side in order:
            if version() != build:
                raise RuntimeError("candidate changed during measurement")
            path = out / f"{i:03}-{side}"
            path.mkdir()
            mode = plan["modes"][side]
            subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "tools.trace_acceptance",
                            "--worker", str(path), mode, digest], cwd=ROOT, check=True, timeout=90)
            raw = (path / "observed.json").read_bytes()
            window[side] = json.loads(raw)
            results[path.name] = sha256(raw).hexdigest()
            if window[side]["manifest"] != [[c["case_id"], c["cohort"]] for c in plan["cases"]]:
                raise RuntimeError("offered manifest does not match the independent plan")
            if window[side]["mode"] != mode:
                raise RuntimeError("run mode does not match registration")
        pairs.append((window["a"], window["b"]))
    if version() != build or sha256((out / "plan.json").read_bytes()).hexdigest() != digest:
        raise RuntimeError("registration or candidate changed")
    result = compare(pairs)
    result.update(ended_utc=now(), build=build, plan_sha256=digest, results=results)
    proof = put(out / "report.json", result)
    print("report_sha256="+proof, "gate="+result["gate"], "differences=", len(result["differences"]))
    print(result["a"], result["b"])
    print("evidence_issues=", result["evidence_issues"])
    return 2 if result["gate"] == "blocked" else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--route", choices=("shared", "mention"), default="shared")
    parser.add_argument("--compare", choices=("aa", "ab", *MODES[1:]), default="aa")
    parser.add_argument("--windows", type=int, default=4)
    parser.add_argument("--rounds", type=int, default=16)
    parser.add_argument("--gap-ms", type=int, default=5)
    parser.add_argument("--media-bytes", type=int, default=4096)
    parser.add_argument("--worker", nargs=3, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        folder, mode, digest = args.worker
        path = Path(folder).resolve()
        if (path.parents[1] != (ROOT / ".runtime" / "trace-acceptance").resolve()
                or not path.is_dir() or any(path.iterdir())):
            parser.error("worker requires its own new calibration directory")
        raw = (path.parent / "plan.json").read_bytes()
        if sha256(raw).hexdigest() != digest:
            parser.error("plan has changed")
        params = json.loads(raw)
        if params["route"] == "mention":
            from .mention import measure_mentions
            observed = measure_mentions(path, mode, params["build"])
        else:
            observed = measure(path, params["cases"], mode, params["build"],
                               gap_ms=params["gap_ms"], media_bytes=params["media_bytes"])
        put(path / "observed.json", observed)
        return 0
    if (args.windows < 2 or args.windows % 2 or args.rounds < 1 or args.gap_ms < 0
            or not 1 <= args.media_bytes <= 16 * 1024 * 1024):
        parser.error("need an even window count >=2, positive rounds, nonnegative gap and 1..16 MiB files")
    if args.route == "mention" and (args.compare not in ("aa", "ab") or
            (args.rounds, args.gap_ms, args.media_bytes) != (16, 5, 4096)):
        parser.error("mention has fixed serial inputs and is available only for aa or ab")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
