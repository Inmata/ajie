"""Never condition on passing rows. Resample matched *windows*, not individual messages."""
from collections import defaultdict
from math import ceil
from random import Random

from .modes import coverage_failure

DRAWS = 1000
SEED = 20261216
MIN_WINDOWS = 20
MIN_TAIL_ROWS = 3000


def _quantile(ordered, q):
    return ordered[max(0, ceil(q * len(ordered) / 100) - 1)] if ordered else None


def distribution(values):
    ordered = sorted(values)
    return dict(n=len(ordered), p50=_quantile(ordered, 50), p95=_quantile(ordered, 95),
                p99=_quantile(ordered, 99), maximum=ordered[-1] if ordered else None)


def _bounds(blocks, *, higher_is_better=False):
    nonempty = sum(bool(block) for block in blocks)
    if nonempty < 2:
        return None
    # Percentile bootstrap of the B vs A change of the matched quantiles.
    # All rows in a concurrency window move together, including negative outliers.
    rng = Random(SEED)
    tails = {95: [], 99: []}
    for _ in range(DRAWS):
        chosen = rng.choices(blocks, k=len(blocks))
        a = sorted(left for block in chosen for left, _ in block)
        b = sorted(right for block in chosen for _, right in block)
        if not a:
            continue
        for q, values in tails.items():
            delta = _quantile(b, q) - _quantile(a, q)
            values.append(-delta if higher_is_better else delta)
    return {f"p{q}": _quantile(sorted(values), 95) for q, values in tails.items()}


def _table(blocks, *, higher_is_better=False):
    av = [a for batch in blocks for a, _ in batch if a is not None]
    bv = [b for batch in blocks for _, b in batch if b is not None]
    pairs = [[(a, b) for a, b in batch if a is not None and b is not None] for batch in blocks]
    diffs = [(a - b if higher_is_better else b - a) for batch in pairs for a, b in batch]
    table = dict(a=distribution(av), b=distribution(bv), paired=distribution(diffs),
                 missing_pairs=sum(map(len, blocks)) - len(diffs),
                 upper95=_bounds(pairs, higher_is_better=higher_is_better),
                 windows=sum(bool(batch) for batch in pairs))
    table["tail_status"] = ("absent" if not diffs else "insufficient" if (
        len(diffs) < MIN_TAIL_ROWS or table["windows"] < MIN_WINDOWS or table["missing_pairs"]
    ) else "requires_review")
    return table


def _metrics(row):
    if row is None:
        return {}
    offer = row["offered_ns"]

    def ms(end, start=offer):
        return (end-start)/1e6 if end is not None and start is not None else None

    return dict(offered_lag_ms=ms(offer, row["target_ns"]),
                ingress_ms=ms(row["return_ns"]), enqueue_ms=ms(row["accepted_ns"]),
                queue_ms=ms(row["callback_ns"], row["accepted_ns"]),
                progress_ms=ms(row["progress_ns"]), first_ms=ms(row["first_ns"]),
                last_ms=ms(row["last_ns"]), media_submit_ms=ms(row["media_submit_ns"]),
                send_to_first_ms=ms(row.get("send_to_first_ns"), 0),
                unattributed_to_first_ms=ms(row.get("unattributed_to_first_ns"), 0),
                callback_end_ms=ms(row["done_ns"]), depth=row["depth"],
                max_guard_ms=max((ms(end, start) for start, end, _ in row["guards"]), default=None),
                max_lock_wait_ms=max((ms(acquired, req) for req, acquired, _ in row["locks"]), default=None),
                max_lock_hold_ms=max((ms(end, acquired) for _, acquired, end in row["locks"]), default=None))


def _resources(run):
    cpu_ms = run["cpu_ns"]/1e6
    seconds = run["duration_ns"]/1e9
    n = len(run["manifest"])
    completed = sum(r["done_ns"] is not None for r in run["rows"])
    answered = sum(r["first_ns"] is not None for r in run["rows"])
    start, final = run["start_os"], run["final_os"]
    metrics = dict(cpu_ms=cpu_ms, cpu_ms_per_1000=1000*cpu_ms/n,
                   mean_cores=cpu_ms/1000/seconds,
                   drain_ms=run["drain_ns"]/1e6 if run["drain_ns"] is not None else None,
                   queue_peak=max((r["depth"] or 0 for r in run["rows"]), default=None),
                   completed_per_sec=completed/seconds, answered_per_sec=answered/seconds,
                   teardown_ms=run["teardown_ns"]/1e6, business_bytes=run["business_bytes"],
                   diag_bytes_after_close=run["diag_bytes_after_close"])
    if run.get("background") and all(run["background"]):
        early, late = run["background"]
        metrics["other_python_seen"] = max(early["other_python"], late["other_python"])
        busy = late["system_busy_s"]-early["system_busy_s"]
        total = busy+late["system_idle_s"]-early["system_idle_s"]
        metrics["host_busy_fraction"] = busy/total if total > 0 else None
    if run.get("scope"):
        metrics["rss_endpoints_max"] = max(start["rss"], final["rss"]) if start and final else None
    if start and final:
        if run.get("closed_os"):
            metrics.update(total_io_write_bytes=run["closed_os"]["write_bytes"]-start["write_bytes"])
        metrics.update(rss_peak_sample=max(sample["rss"] for sample in [start, *run["samples"], final]),
                       rss_end=final["rss"], rss_change=final["rss"]-start["rss"],
                       write_bytes=final["write_bytes"]-start["write_bytes"],
                       read_bytes=final["read_bytes"]-start["read_bytes"])
    if run.get("scope"):
        metrics.pop("rss_peak_sample", None)
    return metrics


def _effect(row):
    if row is None:
        return None
    deliveries = [{k: v for k, v in event.items() if not k.endswith("_ns")} for event in row["deliveries"]]
    return (row["cohort"], row["accepted_ns"] is not None, row["callback_ns"] is not None,
            row["done_ns"] is not None, row["failure"], row["calls"],
            [ok for _, _, ok in row["guards"]], deliveries, row["first_ns"] is not None)


def _counts():
    return dict(offered=0, accepted=0, completed=0, answered=0, unanswered=0, missing=0,
                progress_only=0, errors=0, dropped=0, window_timeout=0)


def _observe(counts, row):
    counts["offered"] += 1
    if row is None:
        counts["missing"] += 1
        return
    counts["accepted"] += int(row["accepted_ns"] is not None)
    counts["completed"] += int(row["done_ns"] is not None)
    counts["answered"] += int(row["first_ns"] is not None)
    counts["unanswered"] += int(row["first_ns"] is None)
    counts["progress_only"] += int(row["first_ns"] is None and row["progress_ns"] is not None)


def _fixture_matches(cohort, row):
    expected = dict(text=["text", "text", "text"], image=["image"], voice=["voice"], no_answer=["text"])
    if cohort.startswith("mention_"):
        expected[cohort] = ["text"]
    return (row is not None and row["cohort"] == cohort and row["accepted_ns"] is not None
            and row["done_ns"] is not None and row["failure"] is None
            and [item["kind"] for item in row["deliveries"]] == expected[cohort]
            and (row["first_ns"] is None) == (cohort == "no_answer")
            and (row["progress_ns"] is not None) == (cohort in ("text", "no_answer")))


def compare(windows):
    if not windows:
        raise ValueError("need matched windows")
    result = dict(a=_counts(), b=_counts(), windows=len(windows), differences=[], evidence_issues=[], chains={})
    changes = result["differences"]
    grouped = defaultdict(lambda: defaultdict(lambda: [[] for _ in windows]))
    utilization = defaultdict(lambda: [[] for _ in windows])
    for index, (left, right) in enumerate(windows):
        manifest = windows[0][0]["manifest"]
        if not manifest or len(dict(manifest)) != len(manifest):
            raise ValueError("need a non-empty, unique externally offered manifest")
        observed = []
        for side, run in (("a", left), ("b", right)):
            failure = coverage_failure(run)
            if failure:
                result["evidence_issues"].append([index, side, failure])
            rows = {r["case_id"]: r for r in run["rows"]}
            observed.append(rows)
            if run["manifest"] != manifest or list(rows) != list(dict(manifest)) or len(rows) != len(run["rows"]):
                changes.append([index, side, "manifest_or_order"])
            for metric in ("errors", "dropped", "timeout"):
                result[side]["window_timeout" if metric == "timeout" else metric] += int(run[metric])
                if run[metric]:
                    changes.append([index, side, metric])
        for field in ("receipts", "attempts"):
            if left[field] != right[field]:
                changes.append([index, "business", field])
        for key, cohort in manifest:
            a, b = [rows.get(key) for rows in observed]
            _observe(result["a"], a)
            _observe(result["b"], b)
            if not (_fixture_matches(cohort, a) and _fixture_matches(cohort, b)) or _effect(a) != _effect(b):
                changes.append([index, cohort, key])
            ma, mb = _metrics(a), _metrics(b)
            for metric in ma.keys() | mb.keys():
                grouped[cohort][metric][index].append((ma.get(metric), mb.get(metric)))
        ra, rb = _resources(left), _resources(right)
        for metric in ra.keys() | rb.keys():
            utilization[metric][index].append((ra.get(metric), rb.get(metric)))
    for cohort, metrics in grouped.items():
        result["chains"][cohort] = {metric: _table(blocks) for metric, blocks in metrics.items()}
    result["resources"] = {
        name: _table(blocks, higher_is_better=name.endswith("_per_sec")) for name, blocks in utilization.items()
    }
    # No numeric limits approved by the owner. Never issue a positive release decision.
    result["gate"] = "blocked" if changes or result["evidence_issues"] else "insufficient"
    return result
