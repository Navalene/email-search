"""
bench.py - reusable benchmark tool for every search engine in this project.

It always uses the SAME query list, the SAME warm-up/measure procedure,
and writes results to the SAME CSV, so numbers from different engines
(baseline, my index, PostgreSQL, OpenSearch) are directly comparable.

Usage (run from the project root, with the venv active):
  python bench.py --engine baseline --limit 10000
  python bench.py --engine baseline --runs 5

What it does:
  1. Imports <engine>_search.py (e.g. baseline_search.py) and calls its
     load_engine(path, limit). The load/build time is measured.
  2. For each query: runs it --warmup times (thrown away), then --runs
     times (measured).
  3. Prints median, p95, and min time per query plus the hit count.
  4. Appends one row per query (with machine info) to benchmark_results.csv.

Every engine module just needs:
  load_engine(path, limit) -> object with .search(query) -> list of ids
"""

import argparse
import csv
import datetime as dt
import gc
import importlib
import math
import os
import platform
import resource
import statistics
import subprocess
import sys
import time
from pathlib import Path

# Fixed query list - never change this between engines, or the numbers
# stop being comparable. (If it ever must change, bump QUERY_SET.)
QUERY_SET = "v1"
QUERIES = [
    # common words (lots of hits)
    "meeting",
    "enron",
    "please",
    # medium
    "california",
    "contract",
    # rare words (few hits)
    "arbitration",
    "subpoena",
    # two-word phrases
    "conference call",
    "natural gas",
    # a word that should match nothing (measures the cost of a miss)
    "zzyzxqv",
]

RESULTS_CSV = Path("benchmark_results.csv")
CSV_FIELDS = [
    "timestamp", "engine", "query_set", "docs", "query", "hits",
    "warmup", "runs", "median_ms", "p95_ms", "min_ms", "max_ms",
    "load_s", "peak_ram_mb", "machine", "ram_gb", "os", "python", "note",
]


# ---------- machine info ----------

def _sysctl(key):
    try:
        return subprocess.run(
            ["sysctl", "-n", key], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def machine_info():
    """CPU name, total RAM, OS, and Python version for the results CSV."""
    if sys.platform == "darwin":
        cpu = _sysctl("machdep.cpu.brand_string") or platform.machine()
        mem = _sysctl("hw.memsize")
        ram_gb = round(int(mem) / 1024**3) if mem.isdigit() else ""
        os_name = f"macOS {platform.mac_ver()[0]}"
    else:
        cpu = platform.processor() or platform.machine()
        ram_gb = ""
        try:
            with open("/proc/meminfo") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        ram_gb = round(int(line.split()[1]) / 1024**2)
                        break
        except OSError:
            pass
        os_name = f"{platform.system()} {platform.release()}"
    return {
        "machine": cpu,
        "ram_gb": ram_gb,
        "os": os_name,
        "python": platform.python_version(),
    }


def peak_ram_mb():
    """Peak memory this Python process has used so far (resident set size)."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports bytes, Linux reports kilobytes
    if sys.platform == "darwin":
        return peak / 1024**2
    return peak / 1024


# ---------- stats ----------

def percentile(values, pct):
    """Nearest-rank percentile (no interpolation). With only 5 runs,
    p95 is simply the slowest run - that's expected."""
    s = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(s)))
    return s[rank - 1]


# ---------- benchmark ----------

def time_query(engine, query, warmup, runs):
    for _ in range(warmup):
        engine.search(query)
    times_ms = []
    hits = None
    for _ in range(runs):
        gc.collect()  # don't let a garbage-collection pause land inside a run
        t0 = time.perf_counter()
        result = engine.search(query)
        times_ms.append((time.perf_counter() - t0) * 1000)
        hits = len(result)
    return hits, times_ms


def main():
    parser = argparse.ArgumentParser(description="Benchmark a search engine on the fixed query list.")
    parser.add_argument("--engine", default="baseline",
                        help="engine name; loads <engine>_search.py (default: baseline)")
    parser.add_argument("--data", default=str(Path("data") / "emails.jsonl"),
                        help="path to emails.jsonl")
    parser.add_argument("--limit", type=int, default=None,
                        help="only use the first N emails (default: all)")
    parser.add_argument("--warmup", type=int, default=1,
                        help="warm-up runs per query, thrown away (default: 1)")
    parser.add_argument("--runs", type=int, default=5,
                        help="measured runs per query (default: 5)")
    parser.add_argument("--note", default="",
                        help="free-text note saved with the results")
    parser.add_argument("--no-save", action="store_true",
                        help="don't write to benchmark_results.csv")
    args = parser.parse_args()

    if args.runs < 1:
        sys.exit("ERROR: --runs must be at least 1")

    try:
        module = importlib.import_module(f"{args.engine}_search")
    except ModuleNotFoundError:
        sys.exit(f"ERROR: can't find {args.engine}_search.py - run this from the project root.")

    info = machine_info()
    print(f"Engine:  {args.engine}")
    print(f"Machine: {info['machine']}, {info['ram_gb']} GB RAM, {info['os']}, Python {info['python']}")
    print(f"Data:    {args.data}" + (f" (first {args.limit:,} emails)" if args.limit else " (all emails)"))
    print(f"Plan:    {len(QUERIES)} queries x ({args.warmup} warm-up + {args.runs} measured runs)")
    print()

    print("Loading...", flush=True)
    t0 = time.perf_counter()
    engine = module.load_engine(args.data, args.limit)
    load_s = time.perf_counter() - t0
    docs = len(engine)
    print(f"Loaded {docs:,} emails in {load_s:.2f} s  (peak RAM so far: {peak_ram_mb():,.0f} MB)")
    print()

    header = f"{'query':<18}{'hits':>9}{'median ms':>12}{'p95 ms':>10}{'min ms':>10}"
    print(header)
    print("-" * len(header))

    timestamp = dt.datetime.now().isoformat(timespec="seconds")
    rows = []
    bench_start = time.perf_counter()
    for query in QUERIES:
        hits, times_ms = time_query(engine, query, args.warmup, args.runs)
        median = statistics.median(times_ms)
        p95 = percentile(times_ms, 95)
        print(f"{query:<18}{hits:>9,}{median:>12.1f}{p95:>10.1f}{min(times_ms):>10.1f}", flush=True)
        rows.append({
            "timestamp": timestamp,
            "engine": args.engine,
            "query_set": QUERY_SET,
            "docs": docs,
            "query": query,
            "hits": hits,
            "warmup": args.warmup,
            "runs": args.runs,
            "median_ms": round(median, 3),
            "p95_ms": round(p95, 3),
            "min_ms": round(min(times_ms), 3),
            "max_ms": round(max(times_ms), 3),
            "load_s": round(load_s, 3),
            "peak_ram_mb": "",  # filled in below, after all queries ran
            "note": args.note,
            **info,
        })
    bench_s = time.perf_counter() - bench_start

    ram = round(peak_ram_mb(), 1)
    for row in rows:
        row["peak_ram_mb"] = ram

    all_medians = [r["median_ms"] for r in rows]
    print("-" * len(header))
    print(f"Median of per-query medians: {statistics.median(all_medians):.1f} ms")
    print(f"Peak RAM: {ram:,.0f} MB   Benchmark time: {bench_s:.1f} s   Load time: {load_s:.2f} s")

    if args.no_save:
        print("\n(--no-save: results not written)")
        return

    new_file = not RESULTS_CSV.exists()
    with RESULTS_CSV.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if new_file:
            writer.writeheader()
        writer.writerows(rows)
    print(f"\nSaved {len(rows)} rows to {RESULTS_CSV}" + (" (new file)" if new_file else ""))


if __name__ == "__main__":
    main()
