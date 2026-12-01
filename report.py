"""
report.py - Steps 6 to 9: turn benchmark_results.csv into README-ready tables.

bench.py already measures every engine the same way and appends the
numbers to benchmark_results.csv. This file never measures anything
itself. It only READS that CSV, picks the latest complete run of each
engine on the same number of emails, and writes the comparison:

  1. Summary: startup time, peak RAM, typical query time, and how many
     times faster than the baseline each engine is.
  2. Per-query times (median of the measured runs), with the speedup.
  3. Hit counts per engine (they differ on purpose: the baseline matches
     substrings, the index matches whole words).
  4. "Cold start" cost: startup + N queries, and after how many queries
     building an index pays for itself.
  5. Reindexing PostgreSQL -> OpenSearch (Steps 8-9): the naive reindexer
     vs the fast one, read from results/reindex_runs.csv (which
     opensearch_db.py and fast_reindex.py write).

The tables are printed in the terminal and saved as Markdown in
results/benchmark_report_<emails>.md, ready to paste into the README.
Only counts, times and sizes go in there - never email text - so the
report is safe to commit.

Usage (run from the project root, with the venv active):
  python report.py                  # the biggest data size in the CSV (the full run)
  python report.py --docs 10000     # the --limit 10000 runs instead

Later engines show up in the report automatically once bench.py has saved
a run for them: postgres_like and postgres_fts (Step 7), opensearch (Step 8).
The reindexing table shows up once a reindex of that many emails is saved.
"""

import argparse
import csv
import datetime as dt
import math
import statistics
import sys
from pathlib import Path

from bench import QUERIES, QUERY_SET, RESULTS_CSV

# Short descriptions for the summary table. An engine missing here still
# works; it just gets its name as the description.
DESCRIPTIONS = {
    "baseline": "Linear scan: substring check on every email",
    "index": "Inverted index, built from emails.jsonl at startup",
    "saved": "Inverted index, loaded from a saved file",
    "postgres_like": "PostgreSQL `ILIKE '%word%'`, no index (reads every row)",
    "postgres_fts": "PostgreSQL full-text search (`tsvector` + GIN index)",
    "opensearch": "OpenSearch 3 (Lucene inverted index), phrase filter",
}
# Engines that run in a separate database server. bench.py can only
# measure its own Python process, so their RAM is the client side only.
SERVER_ENGINES = ("postgres_like", "postgres_fts", "opensearch")
POSTGRES_ENGINES = ("postgres_like", "postgres_fts")
BASELINE = "baseline"
COLD_START_QUERIES = [1, 100, 10_000]
RESULTS_DIR = Path("results")
REINDEX_CSV = RESULTS_DIR / "reindex_runs.csv"
# How each reindex method works, what searches see while it runs, and what
# happens after a crash. Keyed by the method's first word ("fast (4 workers)" -> "fast").
REINDEX_METHODS = {
    "naive": ("One request per email, `LIMIT/OFFSET` pages, 1 connection",
              "fail (old index deleted first)", "starts over"),
    "fast": ("Bulk requests, keyset pages, parallel workers",
             "keep working (alias swap)", "resumes from checkpoint"),
}


# ---------- reading the CSV ----------

def read_rows(path):
    path = Path(path)
    if not path.exists():
        sys.exit(f"ERROR: can't find {path}. Run this from the project root, "
                 "after at least one `python bench.py` run.")
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def group_runs(rows):
    """One benchmark run = all rows with the same engine and timestamp.
    Only complete runs of the current query set count."""
    groups = {}
    for row in rows:
        groups.setdefault((row["engine"], row["timestamp"]), []).append(row)

    runs = []
    for (engine, timestamp), group in groups.items():
        by_query = {r["query"]: r for r in group}
        if group[0].get("query_set") != QUERY_SET or set(by_query) != set(QUERIES):
            continue
        first = group[0]
        try:
            docs = int(first["docs"])
        except (TypeError, ValueError):
            continue
        runs.append({
            "engine": engine,
            "timestamp": timestamp,
            "docs": docs,
            "load_s": to_float(first.get("load_s")),
            "peak_ram_mb": to_float(first.get("peak_ram_mb")),
            "runs": first.get("runs", ""),
            "warmup": first.get("warmup", ""),
            "machine": first.get("machine", ""),
            "ram_gb": first.get("ram_gb", ""),
            "os": first.get("os", ""),
            "python": first.get("python", ""),
            "note": first.get("note", ""),
            "median_ms": {q: float(by_query[q]["median_ms"]) for q in QUERIES},
            "p95_ms": {q: float(by_query[q]["p95_ms"]) for q in QUERIES},
            "hits": {q: int(by_query[q]["hits"]) for q in QUERIES},
        })
    return runs


def pick_latest(runs, docs):
    """The newest complete run of each engine on exactly `docs` emails.
    Engines come out baseline first, then in the order they were first run."""
    latest = {}
    for run in sorted(runs, key=lambda r: r["timestamp"]):
        if run["docs"] == docs:
            latest[run["engine"]] = run   # later timestamps overwrite earlier ones
    first_seen = {}
    for run in sorted(runs, key=lambda r: r["timestamp"]):
        first_seen.setdefault(run["engine"], run["timestamp"])
    order = sorted(latest, key=lambda e: (e != BASELINE, first_seen[e], e))
    return [latest[e] for e in order]


def read_reindex_runs(path):
    """Rows of results/reindex_runs.csv, or [] if there's no such file yet."""
    path = Path(path)
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def method_kind(method):
    """'fast (4 workers)' -> 'fast'."""
    return method.split(" ")[0]


def method_workers(method):
    """'fast (4 workers)' -> 4; 'naive' -> 0 (sorts first)."""
    digits = "".join(c for c in method.split("(")[-1].split(" ")[0] if c.isdigit())
    return int(digits) if "(" in method and digits else 0


def pick_reindex_runs(rows, docs):
    """The newest complete reindex of each method on exactly `docs` emails,
    naive first, then fast runs by number of workers. Resumed runs are left
    out: their time only covers the part after the restart."""
    latest = {}
    for row in sorted(rows, key=lambda r: r.get("timestamp", "")):
        method = row.get("method", "")
        if not method or "resumed" in method:
            continue
        try:
            if int(row["docs"]) != docs or float(row["total_s"]) <= 0:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        latest[method] = row
    return [latest[m] for m in sorted(latest, key=lambda m: (method_kind(m) != "naive",
                                                             method_workers(m), m))]


# ---------- numbers ----------

def typical_ms(run):
    """'Typical query time' = median of the 10 per-query medians."""
    return statistics.median(run["median_ms"].values())


def speedup(base_ms, ms):
    if base_ms is None or ms is None:
        return None
    return base_ms / max(ms, 0.001)   # a 0 (rounded) time counts as 0.001 ms


def fmt_speedup(base_ms, ms):
    """'780x', or '>5,000x' when the time was too small to measure exactly."""
    text = fmt_x(speedup(base_ms, ms))
    return ">" + text if ms == 0 and base_ms is not None else text


def break_even(base, other):
    """How many queries until (startup + n x query time) of `other` is
    lower than the baseline's, and stays lower for every bigger n.
    1 = cheaper from the very first query.
    None = never for good (it's slower per query, so the baseline always
    catches up in the end - see cheaper_until for an early lead)."""
    b_load, o_load = base["load_s"], other["load_s"]
    if b_load is None or o_load is None:
        return None
    b_q, o_q = typical_ms(base) / 1000, typical_ms(other) / 1000
    if o_q > b_q:
        return None
    if o_load + o_q < b_load + b_q:
        return 1
    if o_q == b_q:
        return None
    # smallest whole n with o_load + n*o_q < b_load + n*b_q
    return math.floor((o_load - b_load) / (b_q - o_q)) + 1


def cheaper_until(base, other):
    """For an engine that starts faster but is slower per query: the last
    number of queries for which (startup + n x query time) is still lower
    than the baseline's. After that the baseline is cheaper forever.
    None = it never has an early lead."""
    b_load, o_load = base["load_s"], other["load_s"]
    if b_load is None or o_load is None:
        return None
    b_q, o_q = typical_ms(base) / 1000, typical_ms(other) / 1000
    if o_q <= b_q or o_load >= b_load:
        return None
    # largest whole n with o_load + n*o_q < b_load + n*b_q
    last = math.ceil((b_load - o_load) / (o_q - b_q)) - 1
    return last if last >= 1 else None


def beats_baseline(base, other):
    """The text for the 'Beats the baseline' column."""
    n = break_even(base, other)
    if n == 1:
        return "from the 1st query"
    if n is not None:
        return f"after {n:,} queries"
    last = cheaper_until(base, other)
    if last == 1:
        return "only for the 1st query"
    if last is not None:
        return f"only up to {last:,} queries"
    return "never"


# ---------- formatting ----------

def fmt_ms(ms):
    if ms is None:
        return "n/a"
    if ms == 0:
        return "<0.001 ms"   # bench.py rounds to 3 decimals, so 0 means under 0.0005 ms
    if ms < 0.1:
        return f"{ms:.3f} ms"
    if ms < 1:
        return f"{ms:.2f} ms"
    return f"{ms:,.1f} ms"


def fmt_s(s):
    if s is None:
        return "n/a"
    if s < 10:
        return f"{s:.2f} s"
    if s < 600:
        return f"{s:,.1f} s"
    return f"{s / 60:,.0f} min"


def fmt_x(x):
    if x is None:
        return "n/a"
    if x < 0.95:   # slower than the baseline: "25x slower" reads better than "0.04x"
        return f"{fmt_x(1 / x)} slower"
    if x >= 10:
        return f"{x:,.0f}x"
    return f"{x:.1f}x"


def fmt_mb(mb):
    return "n/a" if mb is None else f"{mb:,.0f} MB"


def fmt_ram(run):
    """Peak RAM, marked "(client)" for engines whose real work happens in a
    database server that bench.py can't measure."""
    text = fmt_mb(run["peak_ram_mb"])
    return f"{text} (client)" if run["engine"] in SERVER_ENGINES and text != "n/a" else text


def md_table(header, rows, align):
    """align: one of 'l' or 'r' per column."""
    sep = ["---:" if a == "r" else "---" for a in align]
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(sep) + " |"]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def text_table(header, rows, align):
    """The same table, lined up with spaces for the terminal."""
    cols = list(zip(header, *rows))
    widths = [max(len(str(c)) for c in col) for col in cols]

    def line(cells):
        return "  ".join(str(c).rjust(w) if a == "r" else str(c).ljust(w)
                         for c, w, a in zip(cells, widths, align))

    out = [line(header), "  ".join("-" * w for w in widths)]
    out += [line(r) for r in rows]
    return "\n".join(out)


# ---------- building the report ----------

def build_reindex_table(runs):
    """Table 5: naive vs fast reindexing, or None if there are no runs."""
    if not runs:
        return None
    naive = next((r for r in runs if method_kind(r["method"]) == "naive"), None)
    rows = []
    for r in runs:
        total = float(r["total_s"])
        how, during, crash = REINDEX_METHODS.get(method_kind(r["method"]), (r["method"], "?", "?"))
        if method_kind(r["method"]) == "fast":
            workers = method_workers(r["method"])
            how = how.replace("parallel workers", "1 worker (no parallelism)" if workers == 1
                              else f"{workers} parallel workers")
        rows.append([
            r["method"],
            how,
            fmt_s(total),
            f"{float(r['docs']) / total:,.0f}",
            fmt_s(to_float(r.get("read_s"))),
            "(reference)" if r is naive else
            fmt_x(float(naive["total_s"]) / total) if naive else "n/a",
            fmt_mb(to_float(r.get("index_mb"))),
            during,
            crash,
        ])
    return (
        "Reindexing: PostgreSQL to OpenSearch",
        ["Method", "How it works", "Total time", "Emails/s", "Reading Postgres",
         "Faster than naive", "Index size", "Searches during it", "After a crash"],
        rows, "llrrrrrll",
        "Copying every email from PostgreSQL (the source of truth) into a fresh OpenSearch "
        "index, as you must after changing how text is split into words. Total time includes "
        "the final refresh and count check. The naive reindexer reads a page, then sends it, "
        "so its time is reading + sending. The fast one reads the next page while its workers "
        "send, so reading Postgres is hidden inside its total. It also turns OpenSearch's "
        "1-second refresh off while loading and fills a new index behind an alias, swapping "
        "it in only when complete. Both build the same index: `opensearch_db.py --compare` "
        "shows 0 differences after each.",
    )

def build_tables(selected):
    base = next((r for r in selected if r["engine"] == BASELINE), None)
    base_typ = typical_ms(base) if base else None
    engines = [r["engine"] for r in selected]
    tables = []

    # 1. Summary
    rows = []
    for r in selected:
        typ = typical_ms(r)
        rows.append([
            f"`{r['engine']}`",
            DESCRIPTIONS.get(r["engine"], r["engine"]),
            fmt_s(r["load_s"]),
            fmt_ram(r),
            fmt_ms(typ),
            "(reference)" if r is base else fmt_speedup(base_typ, typ) if base else "n/a",
        ])
    note = ("Startup = loading the emails (baseline), building the index (`index`) or "
            "reading the saved index file (`saved`). Typical query = median of the "
            f"{len(QUERIES)} per-query medians below.")
    servers = [name for name, group in (("PostgreSQL", POSTGRES_ENGINES),
                                         ("OpenSearch", ("opensearch",)))
               if any(e in group for e in engines)]
    if servers:
        who = " and ".join(servers)
        note += (f" For {who}, startup is only connecting to a server that was loaded "
                 "beforehand (a one-time cost, like saving the index file), and peak RAM is "
                 "only the Python client: the server's own memory isn't included. Query "
                 "times include the round trip to the server in Docker.")
    tables.append((
        "Summary",
        ["Engine", "How it works", "Startup", "Peak RAM", "Typical query", "Faster than baseline"],
        rows, "llrrrr", note,
    ))

    # 2. Per-query times
    rows = []
    for q in QUERIES:
        cells = [f'"{q}"' if " " in q else q]
        b = base["median_ms"][q] if base else None
        for r in selected:
            ms = r["median_ms"][q]
            if r is base or b is None:
                cells.append(fmt_ms(ms))
            else:
                cells.append(f"{fmt_ms(ms)} ({fmt_speedup(b, ms)})")
        rows.append(cells)
    tables.append((
        "Time per query (median)",
        ["Query"] + [f"`{e}`" for e in engines],
        rows, "l" + "r" * len(engines),
        "In brackets: how many times faster than the baseline on that query.",
    ))

    # 3. Hit counts
    rows = [[f'"{q}"' if " " in q else q] + [f"{r['hits'][q]:,}" for r in selected]
            for q in QUERIES]
    note = ("The baseline is a substring match (\"meeting\" also finds \"meetings\"), "
            "the index matches whole words, so the baseline finds more hits for common "
            "words. For phrases the index can find a few more, because it also matches "
            "\"natural-gas\" or a line break between the two words.")
    if any(e in POSTGRES_ENGINES for e in engines):
        note += (" `postgres_like` uses the baseline's rules and `postgres_fts` uses the "
                 "index's word rules, so each should match its partner. `postgres_fts` can "
                 "miss a phrase deep inside a very long email, because Postgres stops "
                 "counting word positions after 16,383.")
    if "opensearch" in engines:
        note += (" `opensearch` uses the index's word rules (a custom analyzer) and has no "
                 "position limit, so it should match `index` exactly.")
    tables.append((
        "Hit counts",
        ["Query"] + [f"`{e}`" for e in engines],
        rows, "l" + "r" * len(engines), note,
    ))

    # 4. Cold start: startup + N queries
    rows = []
    for r in selected:
        cells = [f"`{r['engine']}`"]
        for n in COLD_START_QUERIES:
            if r["load_s"] is None:
                cells.append("n/a")
            else:
                cells.append(fmt_s(r["load_s"] + n * typical_ms(r) / 1000))
        if base is None or r is base:
            cells.append("-")
        else:
            cells.append(beats_baseline(base, r))
        rows.append(cells)
    tables.append((
        "Cold start: startup + N typical queries",
        ["Engine"] + [f"{n:,} {'query' if n == 1 else 'queries'}" for n in COLD_START_QUERIES]
        + ["Beats the baseline"],
        rows, "l" + "r" * (len(COLD_START_QUERIES) + 1),
        "Estimated as startup + N x typical query time. Building the index costs "
        "time up front; this shows how quickly it pays for itself. \"Only for the "
        "1st query\" / \"only up to N queries\" means the engine starts faster but "
        "is slower per query, so the baseline overtakes it after that.",
    ))
    return tables


def problems_and_notes(selected):
    """Things that would make the comparison unfair or wrong."""
    warnings = []
    machines = {(r["machine"], r["ram_gb"], r["os"], r["python"]) for r in selected}
    if len(machines) > 1:
        warnings.append("These runs come from different machines or Python versions, "
                        "so they're not directly comparable.")
    if "index" in {r["engine"] for r in selected} and "saved" in {r["engine"] for r in selected}:
        idx = next(r for r in selected if r["engine"] == "index")
        sav = next(r for r in selected if r["engine"] == "saved")
        diff = [q for q in QUERIES if idx["hits"][q] != sav["hits"][q]]
        if diff:
            warnings.append("`index` and `saved` should find exactly the same hits, "
                            f"but differ on: {', '.join(diff)}. Re-run "
                            "`python saved_search.py --save` and benchmark again.")
    for r in selected:
        if r["load_s"] is None or r["peak_ram_mb"] is None:
            warnings.append(f"The `{r['engine']}` run is missing its startup time or RAM.")
    return warnings


def render_markdown(selected, tables, warnings, docs, csv_path):
    m = selected[0]
    lines = [
        "# Benchmark results",
        "",
        f"- **Data:** {docs:,} emails from the Enron dataset (deduplicated)",
        f"- **Machine:** {m['machine']}, {m['ram_gb']} GB RAM, {m['os']}, Python {m['python']}",
        f"- **Queries:** the same {len(QUERIES)} queries for every engine (query set {QUERY_SET})",
        f"- **Generated:** {dt.date.today().isoformat()} by `report.py` from `{csv_path}`",
        "",
    ]
    for w in warnings:
        lines += [f"> **Warning:** {w}", ""]
    for title, header, rows, align, note in tables:
        lines += [f"## {title}", "", md_table(header, rows, align), "", note, ""]

    lines += ["## How it was measured", ""]
    lines += [
        "- `bench.py` runs each query as a warm-up first (thrown away), then times "
        "each measured run with `time.perf_counter()`, after a `gc.collect()` so a "
        "garbage-collection pause never lands inside a run.",
        "- Each query's time is the median of its measured runs. The fast engines get "
        "more measured runs, because sub-millisecond times are noisier.",
        "- Each engine is a separate `python bench.py` run on the same machine and the "
        "same data, one after another, with other heavy apps closed.",
        "",
        md_table(["Engine", "Run at", "Warm-up runs", "Measured runs", "Note"],
                 [[f"`{r['engine']}`", r["timestamp"].replace("T", " "),
                   r["warmup"], r["runs"], r["note"]] for r in selected],
                 "llrrl"),
        "",
    ]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Make README tables from benchmark_results.csv.")
    parser.add_argument("--docs", type=int, default=None,
                        help="which data size to report, e.g. 10000 (default: the biggest in the CSV)")
    parser.add_argument("--csv", default=str(RESULTS_CSV), help="path to benchmark_results.csv")
    parser.add_argument("--reindex-csv", default=str(REINDEX_CSV),
                        help="path to reindex_runs.csv (Steps 8-9)")
    parser.add_argument("--out", default=None,
                        help="Markdown file to write (default: results/benchmark_report_<docs>.md)")
    args = parser.parse_args()

    runs = group_runs(read_rows(args.csv))
    if not runs:
        sys.exit(f"ERROR: no complete benchmark runs in {args.csv}. Run bench.py first.")

    sizes = sorted({r["docs"] for r in runs})
    docs = args.docs if args.docs is not None else sizes[-1]
    selected = pick_latest(runs, docs)
    if not selected:
        sys.exit(f"ERROR: no runs on {docs:,} emails in {args.csv}. "
                 f"Sizes found: {', '.join(f'{s:,}' for s in sizes)}")

    tables = build_tables(selected)
    reindex_runs = pick_reindex_runs(read_reindex_runs(args.reindex_csv), docs)
    reindex_table = build_reindex_table(reindex_runs)
    if reindex_table:
        tables.append(reindex_table)
    warnings = problems_and_notes(selected)

    m = selected[0]
    print(f"Report for {docs:,} emails on {m['machine']}, {m['ram_gb']} GB RAM, Python {m['python']}")
    print("Runs used (the latest complete run of each engine):")
    for r in selected:
        print(f"  {r['engine']:<14} {r['timestamp'].replace('T', ' ')}   "
              f"{r['runs']} measured runs per query")
    if reindex_runs:
        print("Reindex runs used (the latest of each method):")
        for r in reindex_runs:
            print(f"  {r['method']:<18} {r['timestamp'].replace('T', ' ')}")
    if not any(r["engine"] == BASELINE for r in selected):
        print("\nNOTE: no baseline run at this size, so there are no speedups.")
    for w in warnings:
        print(f"\nWARNING: {w.replace('`', '')}")
    for title, header, rows, align, _ in tables:
        clean = lambda cells: [str(c).replace("`", "") for c in cells]
        print(f"\n{title}\n")
        print(text_table(clean(header), [clean(r) for r in rows], align))

    out = Path(args.out) if args.out else RESULTS_DIR / f"benchmark_report_{docs}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_markdown(selected, tables, warnings, docs, args.csv), encoding="utf-8")
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
