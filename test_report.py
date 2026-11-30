"""
test_report.py - tests for report.py (Steps 6 to 8).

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


def test_end_to_end():
    with tempfile.TemporaryDirectory() as folder:
        csv_path = Path(folder) / "benchmark_results.csv"
        out = Path(folder) / "report.md"
        write_csv(csv_path, REAL_LIKE + make_rows("index", "2026-11-26T03:00:00", 10000, 1, 1, 0.1))
        result = subprocess.run(
            [sys.executable, "report.py", "--csv", str(csv_path), "--out", str(out)],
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
    test_end_to_end()
    print("all tests passed")
