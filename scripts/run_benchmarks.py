"""Batch-pricing benchmark: reference vs optimised, with parity, latency and memory.

Run with ``make bench`` (writes ``benchmarks/results.json``). Standard library
only. All numbers come from this run; nothing is estimated.

Method
------
* Workload: ``tests/performance/workloads.py`` (deterministic, synthetic; bonds
  alternate between a 129-node zero curve and a 10-node discount-factor curve,
  and every 50th item is invalid on purpose so failures are measured too).
* Single-bond latency: the standalone path (``generate_schedule`` then
  ``price_bond``) timed per bond with ``time.perf_counter_ns`` after a warm-up.
  Percentiles use the nearest-rank method on the sorted samples.
* Batches: for each size, one warm-up run, then ``--repeats`` timed runs (at
  most 3 for 10,000 items or more, to bound the run time). Reported: min,
  median and max wall time, median throughput and per-bond time.
* Reference vs optimised: ``price_batch_reference`` does exactly the work of
  ``price_batch`` except that it converts the curve for every item (as a
  standalone ``price_bond`` call does). It runs for sizes up to
  ``--reference-max``. Parity requires the two results to be equal and to have
  identical ``repr`` (same digits), with no tolerance.
* Memory: a separate pass per size with ``tracemalloc`` (which slows the code,
  so it is never timed): peak traced memory during the batch, and the memory
  still held by the result afterwards. Only Python-level allocations are traced.
* Garbage collection stays enabled, as in normal use.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import platform
import statistics
import subprocess
import sys
import time
import tracemalloc
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests" / "performance")]

import workloads  # noqa: E402

from engine.batch import BatchItem, BatchResult, price_batch, price_batch_reference  # noqa: E402
from engine.common.precision import policy_summary  # noqa: E402
from engine.market_data import MarketDataSnapshot  # noqa: E402
from engine.pricing import price_bond  # noqa: E402
from engine.schedules import BusinessCalendar, generate_schedule  # noqa: E402

BatchRunner = Callable[
    [Sequence[BatchItem], MarketDataSnapshot, dict[str, BusinessCalendar]], BatchResult
]
INVALID_EVERY = 50
LARGE_BATCH = 10_000
LARGE_BATCH_REPEATS = 3


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, help="also write the JSON report here")
    parser.add_argument("--sizes", default="1,10,100,1000,10000")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--reference-max", type=int, default=1000)
    parser.add_argument("--latency-samples", type=int, default=1000)
    parser.add_argument("--warmup", type=int, default=50)
    args = parser.parse_args(argv)
    sizes = [int(size) for size in args.sizes.split(",")]

    snapshot = workloads.snapshot()
    report: dict[str, Any] = {
        "environment": environment(),
        "method": {
            "workload": "tests/performance/workloads.py (synthetic, deterministic)",
            "invalid_every": INVALID_EVERY,
            "timer": "time.perf_counter_ns",
            "percentiles": "nearest rank",
            "repeats": args.repeats,
            "repeats_at_or_above_10000_items": min(args.repeats, LARGE_BATCH_REPEATS),
            "warmup_runs_per_batch_size": 1,
            "latency_warmup_calls": args.warmup,
            "memory": "tracemalloc, separate untimed pass",
            "gc": "enabled",
        },
        "single_bond_latency": single_bond_latency(snapshot, args.latency_samples, args.warmup),
        "batches": [],
    }
    for size in sizes:
        print(f"batch size {size} ...", file=sys.stderr, flush=True)
        report["batches"].append(batch_entry(snapshot, size, args.repeats, args.reference_max))

    text = json.dumps(report, indent=2, sort_keys=True)
    print(text)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n")
    parity = [b["parity_with_reference"] for b in report["batches"] if "reference" in b]
    return 0 if all(parity) else 1


def environment() -> dict[str, Any]:
    lock = (ROOT / "uv.lock").read_bytes()
    return {
        "cpu": cpu_name(),
        "machine": platform.machine(),
        "os": platform.platform(),
        "python": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "uv_lock_sha256": hashlib.sha256(lock).hexdigest(),
        "git_commit": git("rev-parse", "HEAD"),
        "git_worktree_clean": git("status", "--porcelain") == "",
        "code_sha256": code_digest(),
        "decimal_policy": policy_summary(),
    }


def code_digest() -> str:
    """SHA-256 over every engine source file and the workload module, by path order.

    It identifies the exact code measured, also when the work is not committed yet.
    """
    digest = hashlib.sha256()
    paths = sorted((ROOT / "src" / "engine").rglob("*.py"))
    paths.append(ROOT / "tests" / "performance" / "workloads.py")
    for path in paths:
        digest.update(path.relative_to(ROOT).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def cpu_name() -> str:
    if platform.system() == "Darwin":
        return git_free("sysctl", "-n", "machdep.cpu.brand_string") or platform.processor()
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        for line in cpuinfo.read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    return platform.processor() or "unknown"


def git(*args: str) -> str:
    return git_free("git", "-C", str(ROOT), *args)


def git_free(*command: str) -> str:
    try:
        run = subprocess.run(command, capture_output=True, text=True, check=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "unavailable"
    return run.stdout.strip()


def single_bond_latency(snapshot: MarketDataSnapshot, samples: int, warmup: int) -> dict[str, Any]:
    items = [workloads.item(i) for i in range(samples)]
    calendar = workloads.CALENDARS["WEEKENDS_ONLY"]

    def once(item: BatchItem) -> None:
        schedule = generate_schedule(item.bond, calendar)
        price_bond(
            item.bond,
            schedule,
            snapshot,
            curve_id=item.curve_id,
            settlement_date=item.settlement_date,
        )

    for item in items[:warmup]:
        once(item)
    nanos = []
    for item in items:
        start = time.perf_counter_ns()
        once(item)
        nanos.append(time.perf_counter_ns() - start)
    ordered = sorted(nanos)
    return {
        "path": "generate_schedule + price_bond (curve converted per call)",
        "samples": samples,
        "ms": {
            "p50": rank(ordered, 50),
            "p95": rank(ordered, 95),
            "p99": rank(ordered, 99),
            "mean": round(statistics.fmean(ordered) / 1e6, 4),
            "min": round(ordered[0] / 1e6, 4),
            "max": round(ordered[-1] / 1e6, 4),
        },
    }


def rank(ordered: list[int], percentile: int) -> float:
    index = max(0, -(-percentile * len(ordered) // 100) - 1)  # nearest rank
    return round(ordered[index] / 1e6, 4)


def batch_entry(
    snapshot: MarketDataSnapshot, size: int, repeats: int, reference_max: int
) -> dict[str, Any]:
    items = workloads.items(size, invalid_every=INVALID_EVERY)
    runs = min(repeats, LARGE_BATCH_REPEATS) if size >= LARGE_BATCH else repeats
    optimised, optimised_result = timed(price_batch, items, snapshot, runs)
    entry: dict[str, Any] = {
        "size": size,
        "succeeded": optimised_result.succeeded,
        "failed": optimised_result.failed,
        "optimised": optimised,
        "memory": memory(items, snapshot),
    }
    if size <= reference_max:
        reference, reference_result = timed(price_batch_reference, items, snapshot, runs)
        entry["reference"] = reference
        entry["speedup_median"] = round(reference["median_s"] / optimised["median_s"], 2)
        entry["parity_with_reference"] = optimised_result == reference_result and repr(
            optimised_result
        ) == repr(reference_result)
    return entry


def timed(
    run: BatchRunner, items: list[BatchItem], snapshot: MarketDataSnapshot, repeats: int
) -> tuple[dict[str, Any], BatchResult]:
    result = run(items, snapshot, workloads.CALENDARS)  # warm-up
    seconds = []
    for _ in range(repeats):
        start = time.perf_counter_ns()
        result = run(items, snapshot, workloads.CALENDARS)
        seconds.append((time.perf_counter_ns() - start) / 1e9)
    median = statistics.median(seconds)
    return (
        {
            "runs": repeats,
            "min_s": round(min(seconds), 4),
            "median_s": round(median, 4),
            "max_s": round(max(seconds), 4),
            "throughput_bonds_per_s": round(len(items) / median, 1),
            "ms_per_bond": round(median * 1000 / len(items), 4),
        },
        result,
    )


def memory(items: list[BatchItem], snapshot: MarketDataSnapshot) -> dict[str, Any]:
    gc.collect()
    tracemalloc.start()
    before, _ = tracemalloc.get_traced_memory()
    result = price_batch(items, snapshot, workloads.CALENDARS)
    retained, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    flows = sum(len(item.price.cash_flows) for item in result.items if item.price is not None)
    return {
        "peak_mib": round((peak - before) / 2**20, 2),
        "retained_by_result_mib": round((retained - before) / 2**20, 2),
        "valued_cash_flows": flows,
    }


if __name__ == "__main__":
    sys.exit(main())
