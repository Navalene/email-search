"""
baseline_search.py - Step 3: the slow "before" search engine.

How it works (on purpose, the dumbest thing that works):
  1. Load data/emails.jsonl into memory once.
     For each email we keep only (id, lowercased "subject + body").
  2. To search, lowercase the query and check EVERY email with
     Python's `in` operator (a substring match). No index at all.

So every search costs a full scan of all emails. That's the number
the inverted index in Step 4 has to beat.

Notes on fairness:
  - Lowercasing happens once at load time, not on every search.
    (Re-lowercasing 255k emails per query would make the baseline
    look even worse than it really is.)
  - Substring matching means "meeting" also matches "meetings".
    The Step 4 index will match whole words, so hit counts may
    differ a bit later. That's expected; bench.py prints both.

Use it two ways:
  - Through the benchmark:  python bench.py --engine baseline --limit 10000
  - Quick manual search:    python baseline_search.py meeting --limit 10000
    (prints only a hit count, a time, and a few ids - never email text)
"""

import argparse
import json
import sys
import time
from pathlib import Path

DEFAULT_DATA = Path("data") / "emails.jsonl"


class BaselineSearch:
    """Linear-scan search over an in-memory list of emails."""

    name = "baseline"

    def __init__(self, docs):
        # docs: list of (id, lowercased_text) tuples
        self.docs = docs

    def search(self, query):
        """Return the ids of every email whose subject+body contains `query`
        (case-insensitive substring match)."""
        q = query.lower()
        return [doc_id for doc_id, text in self.docs if q in text]

    def __len__(self):
        return len(self.docs)


def load_docs(path=DEFAULT_DATA, limit=None):
    """Read emails.jsonl and return a list of (id, lowercased subject+body).

    limit: only read the first `limit` emails (None = all of them).
    """
    path = Path(path)
    if not path.exists():
        sys.exit(
            f"ERROR: can't find {path}\n"
            "Run this from the project root (the folder that contains data/), "
            "e.g. cd ~/Desktop/Coding_Projects/email-search"
        )

    docs = []
    with path.open("r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, start=1):
            if limit is not None and len(docs) >= limit:
                break
            line = line.strip()
            if not line:
                continue
            try:
                email = json.loads(line)
            except json.JSONDecodeError:
                print(f"WARNING: skipping bad JSON on line {line_no}", file=sys.stderr)
                continue
            subject = email.get("subject") or ""
            body = email.get("body") or ""
            docs.append((email["id"], (subject + "\n" + body).lower()))
    return docs


def load_engine(path=DEFAULT_DATA, limit=None):
    """Entry point bench.py calls. Every engine file (baseline_search.py,
    index_search.py later, ...) provides this same function, so bench.py
    can benchmark any of them the same way."""
    return BaselineSearch(load_docs(path, limit))


def main():
    parser = argparse.ArgumentParser(description="Linear-scan email search (baseline).")
    parser.add_argument("query", help='word or phrase to search for, e.g. meeting or "energy trading"')
    parser.add_argument("--limit", type=int, default=None, help="only load the first N emails")
    parser.add_argument("--data", default=str(DEFAULT_DATA), help="path to emails.jsonl")
    args = parser.parse_args()

    t0 = time.perf_counter()
    engine = load_engine(args.data, args.limit)
    load_s = time.perf_counter() - t0
    print(f"Loaded {len(engine):,} emails in {load_s:.2f} s")

    t0 = time.perf_counter()
    ids = engine.search(args.query)
    search_ms = (time.perf_counter() - t0) * 1000
    print(f'"{args.query}": {len(ids):,} hits in {search_ms:.1f} ms')
    if ids:
        print(f"First ids: {ids[:10]}")


if __name__ == "__main__":
    main()
