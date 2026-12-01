"""
test_fast_reindex.py - tests for the fast reindexer (Step 9).

Uses tiny made-up emails only (no real data), so it's safe to commit.
Needs BOTH Docker containers running (docker start email-pg email-os).
Run from the project root:  python test_fast_reindex.py

Checks that the fast reindexer finds exactly the same emails as my index,
that searches keep working (with the old answers) while it runs, that it
resumes after a crash or Ctrl+C, that it can replace a Step 8 index and
the naive reindexer can replace it, and the retry and batching rules.
Everything temporary is deleted at the end, so your real emails_10000 /
emails_all tables and indexes are never touched.
"""

import json
import os
import random
import tempfile
from pathlib import Path

import fast_reindex
import opensearch_db
import postgres_db
from test_opensearch import check_same, write_jsonl

TEST_NAMES = ["test_step9_random", "test_step9_swap"]


def random_docs(seed, n, words):
    rnd = random.Random(seed)
    seps = [" ", "  ", "\n", "-", ", ", ". "]

    def text(k):
        return "".join(rnd.choice(words) + rnd.choice(seps) for _ in range(k))

    return [(i * 3 + 1, text(rnd.randint(0, 4)), text(rnd.randint(0, 40))) for i in range(n)]


def meta(name):
    client = opensearch_db.Client()
    answer = client.request("GET", f"/{opensearch_db.META_INDEX}/_doc/{name}", ok=(200, 404))
    client.close()
    return answer.get("_source") if answer.get("found") else None


def versions(name):
    """The real <name>_v... indexes that exist right now."""
    client = opensearch_db.Client()
    rows = client.request("GET", f"/_cat/indices/{name}_v*", params={"format": "json", "h": "index"})
    client.close()
    return sorted(r["index"] for r in rows)


def test_same_hits(folder):
    """Tiny pages and 3 workers, so pages finish out of order: every email
    must still arrive exactly once, with the same hits as my index."""
    words = ["gas", "natural", "call", "conference", "the", "a", "meeting", "Deal", "x1"]
    source = Path(folder) / "random.jsonl"
    write_jsonl(source, random_docs(0, 400, words)
                + [(5000, "Café İstanbul", "300K foo@enron.com nul\x00char"),
                   (5001, "x" * 40_000, "natural gas")])
    name = TEST_NAMES[0]
    postgres_db.load_table(source, None, table=name, quiet=True)
    r = fast_reindex.reindex(source, None, alias=name, pg_table=name, workers=3,
                             page_size=7, quiet=True)
    assert r["docs"] == 402 and not r["resumed"] and r["method"] == "fast (3 workers)", r
    engine = opensearch_db.open_engine(source, None, index=name)
    rnd = random.Random(1)
    queries = words + ["meeting deal", "zzz", "café", "300k", "enron", "nulchar", "nul char",
                       "i stanbul", "istanbul"]
    queries += [" ".join(rnd.choice(words) for _ in range(rnd.randint(2, 4))) for _ in range(100)]
    check_same(source, engine, queries)
    engine.close()
    saved = meta(name)
    assert saved is not None and saved["method"] == "fast (3 workers)", saved
    print("same hits as my index: OK")


def test_alias_swap_and_resume(folder):
    words = ["gas", "natural", "call", "conference", "the", "meeting"]
    source = Path(folder) / "swap.jsonl"
    write_jsonl(source, random_docs(2, 300, words))
    name = TEST_NAMES[1]
    postgres_db.load_table(source, None, table=name, quiet=True)

    # Step 8 state: a plain index made by the naive reindexer.
    opensearch_db.reindex(source, None, index=name, pg_table=name, quiet=True)
    old = opensearch_db.open_engine(source, None, index=name)
    before = {w: old.search(w) for w in words}

    # A fast reindex that "crashes" partway: searches keep working the
    # whole time, with the old index's answers.
    seen = []

    def search_during(done):
        seen.append(done)
        for w in words:
            assert old.search(w) == before[w], "search changed or failed during the reindex"

    try:
        fast_reindex.reindex(source, None, alias=name, pg_table=name, workers=2, page_size=10,
                             stop_after=100, quiet=True, on_page=search_during)
    except fast_reindex.Stopped:
        pass
    else:
        raise AssertionError("--stop-after should stop the run")
    assert seen and max(seen) >= 100
    client = opensearch_db.Client()
    cp = client.request("GET", f"/{opensearch_db.META_INDEX}/_doc/{fast_reindex.checkpoint_id(name)}")
    assert cp["found"] and cp["_source"]["done"] == 100, cp   # exactly the pages sent
    assert opensearch_db.alias_targets(client, name) == []    # still the plain Step 8 index
    reopened = opensearch_db.open_engine(source, None, index=name)   # benchmark still accepts it
    assert reopened.search("gas") == before["gas"]
    reopened.close()

    # Run again: it resumes instead of starting over, then swaps.
    r = fast_reindex.reindex(source, None, alias=name, pg_table=name, workers=2, page_size=10,
                             quiet=True, on_page=search_during)
    assert r["resumed"] and r["docs"] == 300 - cp["_source"]["done"], r
    assert r["method"] == "fast (2 workers), resumed"
    assert r["replaced"] == [name]
    assert opensearch_db.alias_targets(client, name) == [r["index"]] == versions(name)
    assert meta(fast_reindex.checkpoint_id(name)) is None     # checkpoint cleared
    new = opensearch_db.open_engine(source, None, index=name)
    check_same(source, new, words + ["natural gas", "conference call", "the the"])
    assert old.search("gas") == before["gas"]     # the same name now reaches the new index

    # Ctrl+C in the middle, then --restart: the half-built index is thrown away.
    def ctrl_c(done):
        if done >= 50:
            raise KeyboardInterrupt

    try:
        fast_reindex.reindex(source, None, alias=name, pg_table=name, page_size=10,
                             quiet=True, on_page=ctrl_c)
    except KeyboardInterrupt:
        pass
    assert len(versions(name)) == 2                # live index + half-built one
    assert new.search("gas") == before["gas"]
    r2 = fast_reindex.reindex(source, None, alias=name, pg_table=name, restart=True, quiet=True)
    assert not r2["resumed"] and r2["docs"] == 300 and r2["replaced"] == [r["index"]]
    assert versions(name) == [r2["index"]]         # old live + half-built both deleted
    check_same(source, new, words)

    # A checkpoint from different data is ignored (starts over).
    try:
        fast_reindex.reindex(source, None, alias=name, pg_table=name, page_size=10,
                             stop_after=20, quiet=True)
    except fast_reindex.Stopped:
        pass
    st = source.stat()
    os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
    postgres_db.load_table(source, None, table=name, quiet=True)   # "reload Postgres"
    r3 = fast_reindex.reindex(source, None, alias=name, pg_table=name, quiet=True)
    assert not r3["resumed"] and r3["docs"] == 300
    assert versions(name) == [r3["index"]]

    # The naive reindexer still works after a fast one (it replaces the alias).
    opensearch_db.reindex(source, None, index=name, pg_table=name, quiet=True)
    assert opensearch_db.alias_targets(client, name) == [] and versions(name) == []
    naive = opensearch_db.open_engine(source, None, index=name)
    check_same(source, naive, words)
    for e in (old, new, naive):
        e.close()
    client.close()
    print("alias swap, search during reindex, resume: OK")


class FakeClient:
    """Answers bulk requests from a list, to test retries without a server."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0

    def bulk(self, ndjson, params=None):
        self.calls += 1
        return self.answers.pop(0)


def test_batches_and_retries():
    rows = [(i, "s", "b" * 3000) for i in range(1, 101)]
    one = fast_reindex.bulk_bodies("ix", rows)
    assert len(one) == 1
    lines = one[0].decode("utf-8").splitlines()
    assert len(lines) == 200
    assert json.loads(lines[0]) == {"index": {"_index": "ix", "_id": "1"}}
    assert json.loads(lines[199])["id"] == 100

    saved = fast_reindex.MAX_BULK_BYTES
    fast_reindex.MAX_BULK_BYTES = 31_000      # about 10 emails per request
    try:
        many = fast_reindex.bulk_bodies("ix", rows)
    finally:
        fast_reindex.MAX_BULK_BYTES = saved
    assert len(many) == 10 and b"".join(many) == one[0]
    assert all(len(b) <= 31_000 for b in many)

    ok = (200, {"errors": False})
    busy_item = {"index": {"status": 429, "error": {"type": "rejected_execution_exception"}}}
    bad_item = {"index": {"status": 400, "error": {"type": "mapper_parsing_exception",
                                                   "reason": "bad"}}}
    waits = []
    client = FakeClient([(429, {"error": "busy"}), (200, {"errors": True, "items": [busy_item]}), ok])
    assert fast_reindex.send_bulk(client, b"x", sleep=waits.append) == 2
    assert client.calls == 3 and waits == [0.5, 1.0]

    client = FakeClient([(200, {"errors": True, "items": [busy_item, bad_item]})])
    try:
        fast_reindex.send_bulk(client, b"x", sleep=waits.append)
    except opensearch_db.OpenSearchError as e:
        assert "mapper_parsing_exception" in str(e), e
    else:
        raise AssertionError("a real error must stop the run")

    client = FakeClient([(429, {})] * (fast_reindex.MAX_RETRIES + 1))
    try:
        fast_reindex.send_bulk(client, b"x", sleep=lambda s: None)
    except opensearch_db.OpenSearchError:
        assert client.calls == fast_reindex.MAX_RETRIES + 1
    else:
        raise AssertionError("should give up after MAX_RETRIES")
    # Ordinary requests (like saving the checkpoint) also wait and retry on 429.
    busy = BusyClient([429, 429, 200])
    assert busy.request("PUT", "/x", {"a": 1}) == {"ok": True} and busy.calls == 3
    assert busy.waits == [0.5, 1.0]
    busy = BusyClient([429] * 6)
    try:
        busy.request("PUT", "/x", {"a": 1})
    except opensearch_db.OpenSearchError as e:
        assert "HTTP 429" in str(e) and busy.calls == 6
    else:
        raise AssertionError("should give up after 6 tries")
    print("batches and retries: OK")


class BusyClient(opensearch_db.Client):
    """A client whose server answers with the given HTTP statuses, in order."""

    def __init__(self, statuses):
        super().__init__()
        self.statuses = list(statuses)
        self.calls = 0
        self.waits = []
        self.sleep = self.waits.append

    def _send(self, method, path, data=None, headers=None):
        self.calls += 1
        return self.statuses.pop(0), b'{"ok": true}'



def test_csv_method():
    """Fast runs go in the same CSV as the naive ones."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "reindex_runs.csv"
        run = {"method": "fast (4 workers)", "docs": 1000, "total_s": 0.5, "read_s": 0.1,
               "send_s": 0.4, "finish_s": 0.1, "index_bytes": 1024**2, "version": "3.10.1",
               "note": "test"}
        opensearch_db.save_reindex_run(run, path)
        text = path.read_text(encoding="utf-8")
        assert '"fast (4 workers)"' not in text and "fast (4 workers),1000" in text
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
        opensearch_db.delete_index_or_alias(client, t)
        for v in versions(t):
            client.request("DELETE", f"/{v}", ok=(200, 404))
        for doc in (t, fast_reindex.checkpoint_id(t)):
            client.request("DELETE", f"/{opensearch_db.META_INDEX}/_doc/{doc}", ok=(200, 404))
    client.close()


if __name__ == "__main__":
    try:
        with tempfile.TemporaryDirectory() as folder:
            test_same_hits(folder)
            test_alias_swap_and_resume(folder)
            test_batches_and_retries()
            test_csv_method()
    finally:
        cleanup()
    print("all tests passed")
