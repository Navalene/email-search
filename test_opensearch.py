"""
test_opensearch.py - correctness tests for the OpenSearch engine and the
naive reindexer (Step 8).

Uses tiny made-up emails only (no real data), so it's safe to commit.
Needs BOTH Docker containers running (docker start email-pg email-os),
because the reindexer reads from PostgreSQL and writes to OpenSearch.
Run from the project root:  python test_opensearch.py

Every test loads made-up emails into a temporary Postgres table, reindexes
it into a temporary OpenSearch index, then checks that opensearch finds
exactly what index_search.py finds. Everything temporary is deleted at the
end, so your real emails_10000 / emails_all tables and indexes are never
touched.
"""

import csv
import json
import os
import random
import tempfile
from pathlib import Path

import index_search
import opensearch_db
import postgres_db

TEST_NAMES = ["test_step8_known", "test_step8_random", "test_step8_long"]


def write_jsonl(path, docs):
    with open(path, "w", encoding="utf-8") as f:
        for doc_id, subject, body in docs:
            f.write(json.dumps({"id": doc_id, "subject": subject, "body": body}) + "\n")


def load(path, name):
    """Made-up emails -> Postgres table -> OpenSearch index, like the real thing."""
    postgres_db.load_table(path, None, table=name, quiet=True)
    result = opensearch_db.reindex(path, None, index=name, pg_table=name, quiet=True)
    return result, opensearch_db.open_engine(path, None, index=name)


def check_same(path, engine, queries):
    idx = index_search.build_index(path)
    assert len(engine) == len(idx)
    for q in queries:
        assert engine.search(q) == idx.search(q), f"opensearch vs index differ on {q!r}"


def test_known_cases(folder):
    docs = [
        (1, "Meeting today", "Let's talk natural gas prices. Natural-gas!"),
        (2, "natural", "gas is cheap"),            # phrase must NOT run from subject into body
        (3, "", "meetings meeting MEETING"),
        (5, "Conference call", "conference\ncall at 3pm, the the the"),
        (7, "Re: deal", "mail foo@enron.com or jeff.skilling@ENRON.com"),
        (8, "50%_off", "100% sure, a_b and a\\b"),
        (9, "", ""),
        (11, "Café", "nul\x00char"),
        (12, "İstanbul trip", "it is 300K outside, Kelvin"),   # Turkish İ, Kelvin sign
        (13, "x" * 40_000, "after a giant word"),  # over Lucene's 32,766-byte word limit
    ]
    source = Path(folder) / "known.jsonl"
    write_jsonl(source, docs)
    result, engine = load(source, TEST_NAMES[0])
    assert result["docs"] == len(docs)
    queries = ["meeting", "MEETING", "meetings", "natural gas", "Natural   GAS",
               "gas natural", "conference call", "the the", "the the the",
               "the the the the", "enron", "skilling", "foo enron", "zzyzxqv",
               "", "!!!", "%", "50%_off", "a_b", "a\\b", "café", "caf", "nul", "char",
               "nul char", "nulchar", "i", "stanbul", "i stanbul", "istanbul",
               "300k", "300", "k", "kelvin", "after a giant word"]
    check_same(source, engine, queries)
    assert engine.search("natural gas") == [1]   # not 2: subject "natural" + body "gas"
    assert engine.search("enron") == [7]
    assert engine.search("300k") == [12]
    engine.close()
    print("known cases: OK")


def test_random(folder, seed=0):
    """Random emails from a tiny vocabulary, so words and phrases repeat a lot."""
    rnd = random.Random(seed)
    words = ["gas", "natural", "call", "conference", "the", "a", "meeting", "Deal", "x1"]
    seps = [" ", "  ", "\n", "-", ", ", ". "]

    def text(n):
        return "".join(rnd.choice(words) + rnd.choice(seps) for _ in range(n))

    docs = [(i * 3 + 1, text(rnd.randint(0, 4)), text(rnd.randint(0, 40))) for i in range(400)]
    source = Path(folder) / "random.jsonl"
    write_jsonl(source, docs)
    _, engine = load(source, TEST_NAMES[1])
    queries = words + ["meeting deal", "zzz"]
    for _ in range(150):
        queries.append(" ".join(rnd.choice(words) for _ in range(rnd.randint(2, 4))))
    check_same(source, engine, queries)
    engine.close()
    print("random emails: OK")


def test_long_email_stale_and_incomplete(folder):
    """A ~2.6 MB body: unlike Postgres, OpenSearch finds a phrase at its very
    end. Changing emails.jsonl, or a stopped reindex, makes the index unusable."""
    huge = " ".join(f"w{i}x{i * 7}" for i in range(250_000)) + " last word"
    docs = [(1, "small", "natural gas"), (2, "big", "firstword " + huge)]
    source = Path(folder) / "long.jsonl"
    write_jsonl(source, docs)
    name = TEST_NAMES[2]
    _, engine = load(source, name)
    assert engine.search("firstword") == [2]
    assert engine.search("last word") == [2]          # 250,000 words in: still found
    assert engine.search("w249999x1749993 last") == [2]
    assert engine.search("natural gas") == [1]
    engine.close()

    # A reindex that never finished has no meta document: refused.
    client = opensearch_db.Client()
    client.request("DELETE", f"/{opensearch_db.META_INDEX}/_doc/{name}",
                   params={"refresh": "true"})
    try:
        opensearch_db.open_engine(source, None, index=name)
    except SystemExit as e:
        assert "no complete" in str(e), e
    else:
        raise AssertionError("an incomplete index should be refused")

    # Reindex again (fine), then "edit" emails.jsonl: refused as stale.
    opensearch_db.reindex(source, None, index=name, pg_table=name, quiet=True)
    st = source.stat()
    os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
    try:
        opensearch_db.open_engine(source, None, index=name)
    except SystemExit as e:
        assert "different version" in str(e), e
    else:
        raise AssertionError("a stale index should be refused")
    client.close()
    print("long email + stale/incomplete index: OK")


def test_reindex_csv(folder):
    """Reindex runs are saved to a CSV with the same columns every time."""
    run = {"method": "naive", "docs": 400, "total_s": 2.0, "read_s": 0.1, "send_s": 1.8,
           "finish_s": 0.1, "index_bytes": 3 * 1024**2, "version": "3.10.1", "note": "test"}
    path = Path(folder) / "reindex_runs.csv"
    opensearch_db.save_reindex_run(run, path)
    opensearch_db.save_reindex_run(run, path)
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2, rows
    assert list(rows[0]) == opensearch_db.REINDEX_FIELDS
    assert rows[0]["docs_per_s"] == "200.0" and rows[0]["index_mb"] == "3.0"
    print("reindex results CSV: OK")


def cleanup():
    conn = postgres_db.connect()
    for t in TEST_NAMES:
        for name in (t, f"{t}_loading"):
            conn.execute(postgres_db.q("DROP TABLE IF EXISTS {t}", t=name))
        conn.execute(postgres_db.q("DELETE FROM {meta} WHERE table_name = %s",
                                   meta=postgres_db.META_TABLE), (t,))
    conn.close()
    client = opensearch_db.Client()
    for t in TEST_NAMES:
        client.request("DELETE", f"/{t}", ok=(200, 404))
        client.request("DELETE", f"/{opensearch_db.META_INDEX}/_doc/{t}", ok=(200, 404))
    client.close()


if __name__ == "__main__":
    try:
        with tempfile.TemporaryDirectory() as folder:
            test_known_cases(folder)
            test_random(folder)
            test_long_email_stale_and_incomplete(folder)
            test_reindex_csv(folder)
    finally:
        cleanup()
    print("all tests passed")
