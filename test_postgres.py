"""
test_postgres.py - correctness tests for the PostgreSQL engines (Step 7).

Uses tiny made-up emails only (no real data), so it's safe to commit.
Needs the Docker container running (docker start email-pg).
Run from the project root:  python test_postgres.py

Every test loads made-up emails into a temporary table, then checks that
  postgres_like finds exactly what baseline_search.py finds, and
  postgres_fts  finds exactly what index_search.py finds.
The temporary tables are dropped at the end, so your real emails_10000 /
emails_all tables are never touched.
"""

import json
import os
import random
import tempfile
from pathlib import Path

import baseline_search
import index_search
import postgres_db

TEST_TABLES = ["test_step7_known", "test_step7_random", "test_step7_long"]


def write_jsonl(path, docs):
    with open(path, "w", encoding="utf-8") as f:
        for doc_id, subject, body in docs:
            f.write(json.dumps({"id": doc_id, "subject": subject, "body": body}) + "\n")


def load(path, table):
    result = postgres_db.load_table(path, None, table=table, quiet=True)
    like = postgres_db.open_engine("like", path, None, table=table)
    fts = postgres_db.open_engine("fts", path, None, table=table)
    return result, like, fts


def check_same(path, like, fts, queries):
    base = baseline_search.load_engine(path)
    idx = index_search.build_index(path)
    assert len(like) == len(fts) == len(base) == len(idx)
    for q in queries:
        assert like.search(q) == base.search(q), f"ILIKE vs baseline differ on {q!r}"
        assert fts.search(q) == idx.search(q), f"full-text vs index differ on {q!r}"


def test_known_cases(folder):
    docs = [
        (1, "Meeting today", "Let's talk natural gas prices. Natural-gas!"),
        (2, "natural", "gas is cheap"),            # phrase must NOT run from subject into body
        (3, "", "meetings meeting MEETING"),
        (5, "Conference call", "conference\ncall at 3pm, the the the"),
        (7, "Re: deal", "mail foo@enron.com or jeff.skilling@ENRON.com"),
        (8, "50%_off", "100% sure, a_b and a\\b"),  # ILIKE wildcards must be literal
        (9, "", ""),
        (11, "Café", "nul\x00char"),  # NUL can't be stored: becomes a space
    ]
    source = Path(folder) / "known.jsonl"
    write_jsonl(source, docs)
    _, like, fts = load(source, TEST_TABLES[0])
    queries = ["meeting", "MEETING", "meetings", "natural gas", "Natural   GAS",
               "gas natural", "conference call", "the the", "the the the",
               "the the the the", "enron", "skilling", "foo enron", "zzyzxqv",
               "", "!!!", "%", "_", "50%_off", "0%_o", "a_b", "a\\b", "a%b",
               "café", "CAFÉ", "nul", "char", "nulchar"]
    check_same(source, like, fts, queries)
    assert fts.search("natural gas") == [1]   # not 2: subject "natural" + body "gas"
    assert fts.search("enron") == [7]
    assert fts.search("nul char") == index_search.build_index(source).search("nul char") == [11]
    assert like.search("%") == [8] and like.search("a_b") == [8]
    like.close()
    fts.close()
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
    _, like, fts = load(source, TEST_TABLES[1])
    queries = words + ["meeting deal", "zzz"]
    for _ in range(150):
        queries.append(" ".join(rnd.choice(words) for _ in range(rnd.randint(2, 4))))
    check_same(source, like, fts, queries)
    like.close()
    fts.close()
    print("random emails: OK")


def test_long_email_and_stale_table(folder):
    """A ~2.6 MB body is too big for one tsvector: it gets cut, and single
    words still work. Changing emails.jsonl makes the table stale."""
    huge = " ".join(f"w{i}x{i * 7}" for i in range(250_000)) + " lastword"
    docs = [(1, "small", "natural gas"), (2, "big", "firstword " + huge)]
    source = Path(folder) / "long.jsonl"
    write_jsonl(source, docs)
    result, like, fts = load(source, TEST_TABLES[2])
    assert result["docs"] == 2
    assert result["cut_bodies"] == 1, result
    assert fts.search("firstword") == [2]
    assert fts.search("natural gas") == [1]
    assert like.search("lastword") == [2]       # ILIKE always sees the full text
    like.close()
    fts.close()

    st = source.stat()
    os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))   # "edit" the file
    try:
        postgres_db.open_engine("fts", source, None, table=TEST_TABLES[2])
    except SystemExit as e:
        assert "different version" in str(e)
    else:
        raise AssertionError("a stale table should be refused")
    print("long email + stale table: OK")


def drop_test_tables():
    conn = postgres_db.connect()
    for t in TEST_TABLES:
        for name in (t, f"{t}_loading"):
            conn.execute(postgres_db.q("DROP TABLE IF EXISTS {t}", t=name))
        conn.execute(postgres_db.q("DELETE FROM {meta} WHERE table_name = %s",
                                   meta=postgres_db.META_TABLE), (t,))
    conn.close()


if __name__ == "__main__":
    try:
        with tempfile.TemporaryDirectory() as folder:
            test_known_cases(folder)
            test_random(folder)
            test_long_email_and_stale_table(folder)
    finally:
        drop_test_tables()
    print("all tests passed")
