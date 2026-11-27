"""
index_search.py - Step 4: my own inverted index, built from scratch.

The baseline (baseline_search.py) reads EVERY email for EVERY search.
This engine does the expensive work once, up front:

  1. Tokenize each email: lowercase it and split it into words
     ("Conference-Call at 3pm!" -> ["conference", "call", "at", "3pm"]).
  2. Build an INVERTED INDEX: for every word, remember which emails
     contain it (like the index at the back of a book).
  3. To search one word, just look it up. No scanning.

Data structures (all from the standard library, no extra installs):

  vocab       dict   word -> term id (0, 1, 2, ...)
  doc_lists   list   term id -> array of email ids that contain the word
                     (each email id once, sorted ascending)
  pos_lists   list   term id -> array of every POSITION where the word
                     appears, sorted ascending

  "Position" is a global word counter: imagine all emails glued into
  one long stream of words. The first word of email 1 is position 0,
  and so on. We skip one position between emails (and between a
  subject and its body), so a phrase can never run across them.

  doc_starts  array  where each email starts in that stream
  doc_ids     array  the email id that goes with each doc_starts entry
                     (to turn a position back into an email id)

Why arrays and not normal Python lists?
  A Python list of ints costs ~8 bytes per item for the pointer plus
  28+ bytes for each int object. array('I') stores raw 4-byte numbers,
  so the index uses a fraction of the RAM. That matters on an 8 GB Mac.

How searches work:
  - One word ("meeting"): return doc_lists[word]. That's it.
  - A phrase ("natural gas"): a match means "natural" at some
    position p AND "gas" at position p + 1. So we add 1 to every
    "natural" position and intersect that with the "gas" positions
    as sets. Every surviving position is a match, and doc_starts
    tells us which email it's in. The adding (map + operator.add) and
    the set intersection both run inside Python's C code, so there's
    no slow Python loop over hundreds of thousands of positions.
    Longer phrases work the same way, with a different shift per word.

Matching rules (different from the baseline on purpose):
  - Whole words only: "meeting" does NOT match "meetings".
    The baseline is a substring match, so it finds more hits for
    common words. index_search.py --compare shows the difference.
  - Punctuation and extra spaces are ignored inside phrases:
    "natural gas", "Natural  Gas" and "natural-gas" all match.
  - A phrase can't span the subject and the body (we leave a gap of
    one position between them).

Use it three ways:
  - Through the benchmark:  python bench.py --engine index --limit 10000
  - Quick manual search:    python index_search.py meeting --limit 10000
  - Hit-count check vs the baseline:
                            python index_search.py --compare --limit 10000
  (All of these print only counts, times, and ids - never email text.)
"""

import argparse
import gc
import json
import operator
import re
import sys
import time
from array import array
from bisect import bisect_right
from itertools import repeat
from pathlib import Path

DEFAULT_DATA = Path("data") / "emails.jsonl"

# A "word" is a run of letters a-z and digits 0-9 (after lowercasing).
# Everything else (spaces, punctuation, symbols) separates words.
TOKEN_RE = re.compile(r"[a-z0-9]+")

# Positions are stored as 4-byte unsigned ints, so the whole word stream
# must fit under ~4.29 billion. All of Enron is roughly 100 million words.
MAX_POSITION = 2**32 - 1


def tokenize(text):
    """Lowercase `text` and return its list of words."""
    return TOKEN_RE.findall(text.lower())


class InvertedIndex:
    """In-memory positional inverted index."""

    name = "index"

    def __init__(self):
        self.vocab = {}              # word -> term id
        self.doc_lists = []          # term id -> array('I') of email ids
        self.pos_lists = []          # term id -> array('I') of global positions
        self.doc_starts = array("I")  # global position where each email starts
        self.doc_ids = array("I")     # email id for each entry of doc_starts
        self.next_pos = 0            # next free position in the word stream
        self.num_tokens = 0

    # ---------- building ----------

    def add(self, doc_id, subject, body):
        """Add one email to the index. Emails must be added in increasing
        doc_id order so every list stays sorted."""
        vocab = self.vocab
        doc_lists = self.doc_lists
        pos_lists = self.pos_lists

        self.doc_starts.append(self.next_pos)
        self.doc_ids.append(doc_id)

        pos = self.next_pos
        seen = set()  # term ids already recorded for this email
        for text in (subject, body):
            for word in tokenize(text):
                tid = vocab.get(word)
                if tid is None:
                    tid = len(doc_lists)
                    vocab[word] = tid
                    doc_lists.append(array("I"))
                    pos_lists.append(array("I"))
                pos_lists[tid].append(pos)
                pos += 1
                if tid not in seen:
                    seen.add(tid)
                    doc_lists[tid].append(doc_id)
            pos += 1  # gap: no phrase across subject/body or across emails

        if pos > MAX_POSITION:
            sys.exit("ERROR: too many words to fit positions in 4 bytes")
        self.num_tokens += pos - self.next_pos - 2
        self.next_pos = pos

    # ---------- searching ----------

    # search() reads the lists through these two methods, so LoadedIndex
    # (saved_search.py) can store them differently and reuse search() as is.
    def _docs(self, tid):
        """Sorted email ids that contain term `tid`."""
        return self.doc_lists[tid]

    def _positions(self, tid):
        """Sorted global positions of term `tid`."""
        return self.pos_lists[tid]

    def search(self, query):
        """Return the sorted ids of every email that contains `query` as a
        whole word (one word) or as an exact phrase (several words)."""
        words = tokenize(query)
        if not words:
            return []

        tids = []
        for word in words:
            tid = self.vocab.get(word)
            if tid is None:
                return []           # a word that's in no email -> no match
            tids.append(tid)

        if len(tids) == 1:
            return self._docs(tids[0]).tolist()

        # Phrase search.
        # Pick the most common word as the "anchor" (word number a of the
        # phrase). In a match, word i sits (a - i) positions before the
        # anchor, so word i's positions shifted by +(a - i) must land
        # exactly on anchor positions. We only shift (and build sets from)
        # the smaller lists and stream the biggest list through unchanged.
        pos_lists = [self._positions(tid) for tid in tids]
        a = max(range(len(tids)), key=lambda i: len(pos_lists[i]))
        others = sorted((i for i in range(len(tids)) if i != a),
                        key=lambda i: len(pos_lists[i]))   # rarest first

        hits = None   # anchor positions that can still be part of a match
        for i in others:
            shifted = map(operator.add, pos_lists[i], repeat(a - i))
            if hits is None:
                hits = set(shifted)
            else:
                hits.intersection_update(shifted)
            if not hits:
                return []
        assert hits is not None   # a phrase has 2+ words, so the loop always ran
        hits.intersection_update(pos_lists[a])

        # Turn matching positions back into email ids. Positions come out
        # sorted, so the email ids do too; skip repeats within one email.
        doc_starts = self.doc_starts
        doc_ids = self.doc_ids
        result = []
        last = None
        for p in sorted(hits):
            doc_id = doc_ids[bisect_right(doc_starts, p) - 1]
            if doc_id != last:
                result.append(doc_id)
                last = doc_id
        return result

    # ---------- info ----------

    def __len__(self):
        return len(self.doc_ids)

    def stats(self):
        """Sizes of the index, plus the memory its arrays use."""
        postings = sum(len(a) for a in self.doc_lists)
        positions = sum(len(a) for a in self.pos_lists)
        array_bytes = (postings + positions + 2 * len(self.doc_ids)) * 4
        return {
            "docs": len(self.doc_ids),
            "tokens": self.num_tokens,
            "unique_words": len(self.vocab),
            "postings": postings,          # (word, email) pairs
            "positions": positions,        # one per word occurrence
            "array_mb": array_bytes / 1024**2,
        }


def build_index(path=DEFAULT_DATA, limit=None):
    """Read emails.jsonl and build the index.

    limit: only index the first `limit` emails (None = all of them).
    """
    path = Path(path)
    if not path.exists():
        sys.exit(
            f"ERROR: can't find {path}\n"
            "Run this from the project root (the folder that contains data/), "
            "e.g. cd ~/Desktop/Coding_Projects/email-search"
        )

    index = InvertedIndex()
    last_id = 0
    with path.open("r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, start=1):
            if limit is not None and len(index) >= limit:
                break
            line = line.strip()
            if not line:
                continue
            try:
                email = json.loads(line)
            except json.JSONDecodeError:
                print(f"WARNING: skipping bad JSON on line {line_no}", file=sys.stderr)
                continue
            doc_id = email["id"]
            if doc_id <= last_id:
                sys.exit(f"ERROR: ids must increase line by line (line {line_no} has id {doc_id})")
            last_id = doc_id
            index.add(doc_id, email.get("subject") or "", email.get("body") or "")
    return index


def load_engine(path=DEFAULT_DATA, limit=None):
    """Entry point bench.py calls (same interface as baseline_search.py).
    For this engine, "load" means read the emails AND build the index."""
    index = build_index(path, limit)
    # The index never changes after it's built. gc.freeze() tells Python's
    # garbage collector to stop re-checking its millions of objects, so
    # bench.py's gc.collect() between runs takes microseconds, not ~1 s.
    # (Search times are measured after gc.collect(), so they're unaffected.)
    gc.freeze()
    return index


def print_stats(index):
    s = index.stats()
    print(f"Index: {s['unique_words']:,} unique words, {s['postings']:,} postings, "
          f"{s['positions']:,} word positions ({s['array_mb']:,.0f} MB of arrays)")


def compare(path, limit):
    """Run the fixed benchmark queries through both engines and compare hit
    counts. Prints numbers only, never email text."""
    import baseline_search
    from bench import QUERIES

    print("Loading baseline...", flush=True)
    base = baseline_search.load_engine(path, limit)
    print("Building index...", flush=True)
    idx = build_index(path, limit)
    print()
    header = f"{'query':<18}{'baseline':>10}{'index':>10}{'both':>10}{'index only':>12}"
    print(header)
    print("-" * len(header))
    for q in QUERIES:
        b = set(base.search(q))
        i = set(idx.search(q))
        print(f"{q:<18}{len(b):>10,}{len(i):>10,}{len(b & i):>10,}{len(i - b):>12,}")
    print()
    print("baseline = substring match, index = whole-word match.")
    print("'index only' > 0 is expected for phrases: the index also matches")
    print('"natural  gas" / "natural-gas" / a line break between the words.')


def main():
    parser = argparse.ArgumentParser(description="Inverted-index email search (Step 4).")
    parser.add_argument("query", nargs="?", help='word or phrase, e.g. meeting or "natural gas"')
    parser.add_argument("--limit", type=int, default=None, help="only index the first N emails")
    parser.add_argument("--data", default=str(DEFAULT_DATA), help="path to emails.jsonl")
    parser.add_argument("--compare", action="store_true",
                        help="compare hit counts with the baseline on the benchmark queries")
    args = parser.parse_args()

    if args.compare:
        compare(args.data, args.limit)
        return
    if not args.query:
        parser.error("give a query, or use --compare")

    t0 = time.perf_counter()
    index = build_index(args.data, args.limit)
    build_s = time.perf_counter() - t0
    print(f"Indexed {len(index):,} emails in {build_s:.2f} s")
    print_stats(index)

    t0 = time.perf_counter()
    ids = index.search(args.query)
    search_ms = (time.perf_counter() - t0) * 1000
    print(f'"{args.query}": {len(ids):,} hits in {search_ms:.3f} ms')
    if ids:
        print(f"First ids: {ids[:10]}")


if __name__ == "__main__":
    main()
