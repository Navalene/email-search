"""
test_saved.py - correctness tests for saved_search.py (Step 5).

Uses tiny made-up emails only (no real data), so it's safe to commit.
Run from the project root:  python test_saved.py

Every test builds an index, saves it to a temporary folder, loads it back,
and checks the loaded index gives exactly the same answers. The temporary
folder is deleted afterwards, so nothing is left behind.
"""

import json
import os
import random
import tempfile
from pathlib import Path

from index_search import InvertedIndex, build_index
from saved_search import load_index, save_index
from test_index import reference_search


def save_and_load(index, folder, source):
    out = Path(folder) / "test.idx"
    save_index(index, out, source, limit=None)
    return load_index(out, source_path=source)


def write_jsonl(path, docs):
    with open(path, "w", encoding="utf-8") as f:
        for doc_id, subject, body in docs:
            f.write(json.dumps({"id": doc_id, "subject": subject, "body": body}) + "\n")


def test_known_cases(folder):
    docs = [
        (1, "Meeting today", "Let's talk natural gas prices. Natural-gas!"),
        (2, "natural", "gas is cheap"),
        (3, "", "meetings meeting MEETING"),
        (5, "Conference call", "conference\ncall at 3pm, the the the"),
        (9, "", ""),
    ]
    source = Path(folder) / "emails.jsonl"
    write_jsonl(source, docs)
    built = build_index(source)
    loaded = save_and_load(built, folder, source)

    assert len(loaded) == 5
    queries = ["meeting", "MEETING", "meetings", "natural gas", "Natural   GAS",
               "gas natural", "conference call", "the the", "the the the",
               "the the the the", "zzyzxqv", "", "!!!"]
    for q in queries:
        assert loaded.search(q) == built.search(q), q
    assert loaded.search("natural gas") == [1]
    a, b = loaded.stats(), built.stats()
    for key in ("docs", "tokens", "unique_words", "postings", "positions"):
        assert a[key] == b[key], key
    print("known cases: OK")


def test_empty_index(folder):
    source = Path(folder) / "empty.jsonl"
    write_jsonl(source, [])
    loaded = save_and_load(build_index(source), folder, source)
    assert len(loaded) == 0
    assert loaded.search("anything") == []
    print("empty index: OK")


def test_random(folder, trials=200, seed=2):
    rng = random.Random(seed)
    words = "a b c d e f g".split()
    source = Path(folder) / "random.jsonl"
    source.write_text("")
    checked = 0
    for _ in range(trials):
        index = InvertedIndex()
        docs = []
        for doc_id in range(1, rng.randint(2, 40)):
            subject = " ".join(rng.choices(words, k=rng.randint(0, 4)))
            body = " ".join(rng.choices(words, k=rng.randint(0, 30)))
            docs.append((doc_id, subject, body))
            index.add(doc_id, subject, body)
        loaded = save_and_load(index, folder, source)
        for _ in range(20):
            query = " ".join(rng.choices(words + ["zz"], k=rng.randint(1, 5)))
            assert loaded.search(query) == reference_search(docs, query), query
            checked += 1
    print(f"random tests: OK ({checked:,} searches on loaded indexes matched the reference)")


def expect_exit(func, text):
    """func() must stop the program with an error message containing `text`."""
    try:
        func()
    except SystemExit as e:
        assert text in str(e), str(e)
        return
    raise AssertionError(f"expected an error mentioning {text!r}")


def test_safety_checks(folder):
    source = Path(folder) / "emails.jsonl"
    write_jsonl(source, [(1, "hello", "world")])
    out = Path(folder) / "safety.idx"
    save_index(build_index(source), out, source, limit=None)

    # 1. emails.jsonl changed after saving -> refuse to load a stale index
    st = os.stat(source)
    os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    expect_exit(lambda: load_index(out, source_path=source), "has changed")
    load_index(out)  # still loads fine when we don't ask for the check

    # 2. a cut-off file (e.g. the disk filled up) -> clear error, no crash
    data = out.read_bytes()
    cut = Path(folder) / "cut.idx"
    cut.write_bytes(data[:-3])
    expect_exit(lambda: load_index(cut), "cut off")

    # 3. some other file -> refuse
    other = Path(folder) / "other.idx"
    other.write_bytes(b"not an index at all")
    expect_exit(lambda: load_index(other), "not a saved email index")

    # 4. no temporary file left behind after a normal save
    assert not out.with_suffix(".tmp").exists()
    print("safety checks: OK")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        test_known_cases(folder)
        test_empty_index(folder)
        test_random(folder)
        test_safety_checks(folder)
    print("all tests passed")
