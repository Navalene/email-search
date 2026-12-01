"""
test_report.py - tests for report.py (Steps 6 to 9).

Uses a made-up benchmark_results.csv in a temporary folder (no real data,
and your real CSV is never touched), so it's safe to commit.
Run from the project root:  python test_report.py
"""

import csv
import subprocess
import sys
import tempfile
from pathlib import Path

import report
from bench import CSV_FIELDS, QUERIES, QUERY_SET


def make_rows(engine, timestamp, docs, load_s, ram, ms, hits=100,
              machine="Apple M1", query_set=QUERY_SET, queries=QUERIES, runs=5):
    """One fake bench.py run: a row per query, every query taking `ms`."""
    rows = []
    for q in queries:
        rows.append({
            "timestamp": timestamp, "engine": engine, "query_set": query_set,
            "docs": docs, "query": q, "hits": hits, "warmup": 1, "runs": runs,
            "median_ms": ms, "p95_ms": ms, "min_ms": ms, "max_ms": ms,
            "load_s": load_s, "peak_ram_mb": ram, "machine": machine,
            "ram_gb": 8, "os": "macOS 26", "python": "3.15.2", "note": "",
        })
    return rows


def as_strings(rows):
    """csv.DictReader gives back strings, so the fakes should be strings too."""
    return [{k: str(v) for k, v in r.items()} for r in rows]


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        w.writerows(rows)


# Numbers shaped like the real Step 3-5 full runs
REAL_LIKE = (
    make_rows("baseline", "2026-11-26T01:00:00", 255499, 2.15, 585, 234.5)
    + make_rows("index", "2026-11-26T04:00:00", 255499, 22.29, 663, 0.3)
    + make_rows("saved", "2026-11-27T02:00:00", 255499, 0.35, 530, 0.3)
)


def test_grouping_and_picking():
    rows = as_strings(
        REAL_LIKE
        # an older baseline run: must be ignored in favour of the newer one
        + make_rows("baseline", "2026-11-25T01:00:00", 255499, 9.9, 999, 999)
        # a 10k run: different size, must not be mixed in
        + make_rows("index", "2026-11-28T01:00:00", 10000, 1.0, 100, 0.1)
        # incomplete run (only 3 queries) and an old query set: both skipped
        + make_rows("saved", "2026-11-29T01:00:00", 255499, 0.1, 1, 0.1, queries=QUERIES[:3])
        + make_rows("saved", "2026-11-29T02:00:00", 255499, 0.1, 1, 0.1, query_set="v0")
    )
    runs = report.group_runs(rows)
    assert len(runs) == 5, len(runs)
    full = report.pick_latest(runs, 255499)
    assert [r["engine"] for r in full] == ["baseline", "index", "saved"]
    assert full[0]["load_s"] == 2.15            # the newer baseline run
    assert full[2]["timestamp"] == "2026-11-27T02:00:00"
    small = report.pick_latest(runs, 10000)
    assert [r["engine"] for r in small] == ["index"]
    assert report.pick_latest(runs, 12345) == []
    print("picking runs: OK")


def test_numbers():
    full = report.pick_latest(report.group_runs(as_strings(REAL_LIKE)), 255499)
    base, index, saved = full
    assert report.typical_ms(base) == 234.5
    s = report.speedup(234.5, 0.3)
    assert s is not None and round(s) == 782
    # index: 22.29 + n*0.0003 < 2.15 + n*0.2345 first holds at n = 86
    assert report.break_even(base, index) == 86
    assert report.break_even(base, saved) == 1      # starts faster, queries faster
    slow = dict(saved, load_s=5.0, median_ms={q: 500.0 for q in QUERIES})
    assert report.break_even(base, slow) is None    # slower at everything: never
    assert report.cheaper_until(base, slow) is None
    assert report.beats_baseline(base, slow) == "never"
    assert report.beats_baseline(base, index) == "after 86 queries"
    assert report.beats_baseline(base, saved) == "from the 1st query"
    # Starts faster but is slower per query (like postgres_like on the full run):
    # it wins the 1-query point, then the baseline is cheaper forever.
    fast_start = dict(saved, load_s=0.01, median_ms={q: 1470.0 for q in QUERIES})
    assert report.break_even(base, fast_start) is None
    assert report.cheaper_until(base, fast_start) == 1
    assert report.beats_baseline(base, fast_start) == "only for the 1st query"
    # A smaller per-query gap keeps the lead longer:
    # 0.01 + n*0.300 < 2.15 + n*0.2345 holds up to n = 32
    longer = dict(saved, load_s=0.01, median_ms={q: 300.0 for q in QUERIES})
    assert report.cheaper_until(base, longer) == 32
    assert report.beats_baseline(base, longer) == "only up to 32 queries"
    # Same speed per query but faster startup: ahead forever
    same_q = dict(saved, load_s=1.0, median_ms={q: 234.5 for q in QUERIES})
    assert report.beats_baseline(base, same_q) == "from the 1st query"

    assert report.fmt_ms(234.5) == "234.5 ms"
    assert report.fmt_ms(1234.5) == "1,234.5 ms"
    assert report.fmt_ms(16.14) == "16.1 ms"
    assert report.fmt_ms(0.3) == "0.30 ms"
    assert report.fmt_ms(0.002) == "0.002 ms"
    assert report.fmt_ms(0.0) == "<0.001 ms"
    assert report.fmt_x(782.4) == "782x"
    assert report.fmt_x(2.13) == "2.1x"
    assert report.fmt_x(0.04) == "25x slower"      # slower than the baseline
    assert report.fmt_x(0.5) == "2.0x slower"
    assert report.fmt_speedup(5.0, 0.0) == ">5,000x"
    assert report.fmt_s(22.29) == "22.3 s"
    assert report.fmt_s(0.35) == "0.35 s"
    assert report.fmt_s(2345.0) == "39 min"
    print("numbers and formatting: OK")


def test_warnings():
    rows = as_strings(
        make_rows("baseline", "2026-11-26T01:00:00", 500, 1, 1, 10.0, machine="Apple M1")
        + make_rows("index", "2026-11-26T02:00:00", 500, 1, 1, 0.1, hits=100, machine="Intel")
        + make_rows("saved", "2026-11-26T03:00:00", 500, 1, 1, 0.1, hits=99, machine="Apple M1")
    )
    warnings = report.problems_and_notes(report.pick_latest(report.group_runs(rows), 500))
    assert any("different machines" in w for w in warnings), warnings
    assert any("exactly the same hits" in w for w in warnings), warnings
    ok = report.problems_and_notes(report.pick_latest(report.group_runs(as_strings(REAL_LIKE)), 255499))
    assert ok == [], ok
    print("warnings: OK")


def test_postgres_engines():
    """Step 7: PostgreSQL rows show up, RAM is marked as client only."""
    rows = as_strings(REAL_LIKE
                      + make_rows("postgres_like", "2026-11-30T01:00:00", 255499, 0.01, 40, 2500.0)
                      + make_rows("postgres_fts", "2026-11-30T02:00:00", 255499, 0.01, 40, 5.0)
                      # a faster-starting but slower-per-query postgres_like run, like the real one
                      + make_rows("postgres_like", "2026-11-30T03:00:00", 10000, 0.01, 40, 1470.0)
                      + make_rows("baseline", "2026-11-30T04:00:00", 10000, 2.15, 585, 234.5))
    full = report.pick_latest(report.group_runs(rows), 255499)
    assert [r["engine"] for r in full] == ["baseline", "index", "saved",
                                           "postgres_like", "postgres_fts"]
    assert report.fmt_ram(full[0]) == "585 MB"
    assert report.fmt_ram(full[3]) == "40 MB (client)"
    assert report.problems_and_notes(full) == []
    small = report.pick_latest(report.group_runs(rows), 10000)
    small_md = report.render_markdown(small, report.build_tables(small), [], 10000, "x.csv")
    assert "| `postgres_like` |" in small_md
    assert "only for the 1st query" in small_md
    assert "from the 1st query" not in small_md, "postgres_like must not claim to win for good"
    md = report.render_markdown(full, report.build_tables(full), [], 255499, "x.csv")
    for expected in ["| `postgres_fts` |", "40 MB (client)", "47x", "11x slower",
                     "For PostgreSQL, startup", "server's own memory isn't included"]:
        assert expected in md, f"missing in report: {expected!r}"
    assert "opensearch" not in md
    print("postgres engines: OK")


def test_opensearch_engine():
    """Step 8: OpenSearch shows up next to the others, RAM marked as client only."""
    rows = as_strings(REAL_LIKE
                      + make_rows("postgres_like", "2026-11-30T01:00:00", 255499, 0.01, 40, 1479.0)
                      + make_rows("postgres_fts", "2026-11-30T02:00:00", 255499, 0.01, 40, 50.0)
                      + make_rows("opensearch", "2026-12-01T01:00:00", 255499, 0.01, 41, 25.0))
    full = report.pick_latest(report.group_runs(rows), 255499)
    assert [r["engine"] for r in full][-1] == "opensearch"
    assert report.fmt_ram(full[-1]) == "41 MB (client)"
    assert report.beats_baseline(full[0], full[-1]) == "from the 1st query"
    md = report.render_markdown(full, report.build_tables(full), [], 255499, "x.csv")
    for expected in ["| `opensearch` |", "OpenSearch 3 (Lucene", "41 MB (client)",
                     "For PostgreSQL and OpenSearch, startup", "25.0 ms (9.4x)",
                     "should match `index` exactly"]:
        assert expected in md, f"missing in report: {expected!r}"
    only_os = [r for r in full if r["engine"] in ("baseline", "opensearch")]
    md = report.render_markdown(only_os, report.build_tables(only_os), [], 255499, "x.csv")
    assert "For OpenSearch, startup" in md and "postgres_like" not in md
    print("opensearch engine: OK")


def reindex_row(method, timestamp, docs, total_s, read_s=1.0, index_mb=400.0):
    """One fake results/reindex_runs.csv row (as strings, like DictReader)."""
    return {"timestamp": timestamp, "method": method, "docs": str(docs),
            "total_s": str(total_s), "read_s": str(read_s), "send_s": str(total_s - read_s),
            "finish_s": "0.5", "docs_per_s": str(round(docs / total_s, 1)),
            "index_mb": str(index_mb), "opensearch": "3.10.1", "machine": "Apple M1",
            "ram_gb": "8", "os": "macOS 26", "python": "3.15.2", "note": ""}


# Shaped like the real Step 8 naive runs plus Step 9 fast runs
REINDEX_ROWS = [
    reindex_row("naive", "2026-11-30T10:00:00", 255499, 400.0),          # older: ignored
    reindex_row("naive", "2026-11-30T11:00:00", 255499, 286.9, 23.1, 393.0),
    reindex_row("naive", "2026-11-30T11:30:00", 10000, 14.9, 0.2, 15.0),
    reindex_row("fast (4 workers)", "2026-12-01T10:00:00", 255499, 30.0, 9.0, 380.0),
    reindex_row("fast (1 worker)", "2026-12-01T09:00:00", 255499, 60.0, 9.5, 381.0),
    reindex_row("fast (4 workers), resumed", "2026-12-01T11:00:00", 255499, 5.0),  # left out
    reindex_row("fast (4 workers)", "2026-12-01T08:00:00", 10000, 1.6, 0.1, 15.0),
]


def test_reindex_table():
    """Step 9: naive vs fast reindexing, from results/reindex_runs.csv."""
    full = report.pick_reindex_runs(REINDEX_ROWS, 255499)
    assert [r["method"] for r in full] == ["naive", "fast (1 worker)", "fast (4 workers)"]
    assert full[0]["total_s"] == "286.9"                 # the newer naive run
    assert report.method_workers("fast (4 workers)") == 4
    assert report.method_workers("fast (1 worker), resumed") == 1
    assert report.method_workers("naive") == 0
    title, header, rows, align, note = report.build_reindex_table(full) or ("", [], [], "", "")
    assert title.startswith("Reindexing") and len(header) == len(align) == len(rows[0])
    assert rows[0][:6] == ["naive", report.REINDEX_METHODS["naive"][0], "286.9 s", "891", "23.1 s",
                           "(reference)"]
    assert rows[1][1].endswith("1 worker (no parallelism)") and rows[1][5] == "4.8x"
    assert rows[2][1].endswith("4 parallel workers") and rows[2][2:6] == [
        "30.0 s", "8,517", "9.00 s", "9.6x"]
    assert rows[2][7] == "keep working (alias swap)" and rows[0][7].startswith("fail")
    small = report.pick_reindex_runs(REINDEX_ROWS, 10000)
    table = report.build_reindex_table(small)
    assert table is not None and table[2][1][5] == "9.3x"
    assert report.pick_reindex_runs(REINDEX_ROWS, 777) == []
    assert report.build_reindex_table([]) is None
    # Only fast runs (no naive at that size): no speedup, no crash
    only_fast = report.build_reindex_table(report.pick_reindex_runs(REINDEX_ROWS[3:4], 255499))
    assert only_fast is not None and only_fast[2][0][5] == "n/a"
    print("reindex table: OK")


def test_end_to_end():
    with tempfile.TemporaryDirectory() as folder:
        csv_path = Path(folder) / "benchmark_results.csv"
        out = Path(folder) / "report.md"
        no_reindex = Path(folder) / "missing.csv"   # not created: no reindex table
        write_csv(csv_path, REAL_LIKE + make_rows("index", "2026-11-26T03:00:00", 10000, 1, 1, 0.1))
        result = subprocess.run(
            [sys.executable, "report.py", "--csv", str(csv_path), "--out", str(out),
             "--reindex-csv", str(no_reindex)],
            capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stderr
        assert "Report for 255,499 emails" in result.stdout   # biggest size by default
        md = out.read_text(encoding="utf-8")
        for expected in ["# Benchmark results", "| `baseline` |", "782x",
                         "after 86 queries", "from the 1st query", "(reference)",
                         "0.30 ms (782x)", "Apple M1, 8 GB RAM"]:
            assert expected in md, f"missing in report: {expected!r}"
        assert "Warning" not in md
        assert "Reindexing" not in md

        # with reindex runs: the before/after table is added
        reindex_csv = Path(folder) / "reindex_runs.csv"
        with reindex_csv.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(REINDEX_ROWS[0]))
            w.writeheader()
            w.writerows(REINDEX_ROWS)
        result = subprocess.run(
            [sys.executable, "report.py", "--csv", str(csv_path), "--out", str(out),
             "--reindex-csv", str(reindex_csv)],
            capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stderr
        assert "Reindex runs used" in result.stdout and "fast (4 workers)" in result.stdout
        md = out.read_text(encoding="utf-8")
        for expected in ["## Reindexing: PostgreSQL to OpenSearch", "| naive |",
                         "| fast (4 workers) |", "| 9.6x |", "keep working (alias swap)",
                         "resumes from checkpoint"]:
            assert expected in md, f"missing in report: {expected!r}"
        assert "resumed |" not in md

        # asking for a size that isn't there gives a clear error, not a crash
        result = subprocess.run(
            [sys.executable, "report.py", "--csv", str(csv_path), "--docs", "777",
             "--out", str(out)],
            capture_output=True, text=True,
        )
        assert result.returncode != 0 and "no runs on 777 emails" in result.stderr
    print("full report: OK")


if __name__ == "__main__":
    test_grouping_and_picking()
    test_numbers()
    test_warnings()
    test_postgres_engines()
    test_opensearch_engine()
    test_reindex_table()
    test_end_to_end()
    print("all tests passed")
