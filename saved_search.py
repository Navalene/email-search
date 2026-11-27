"""
saved_search.py - Step 5: save the inverted index to disk and load it back.

Step 4 builds the index from emails.jsonl every time the program starts:
read 593 MB of JSON, tokenize ~100 million words, fill millions of small
arrays. That's the slow part (22 s on the full data). The index itself
never changes, so this file builds it ONCE, saves it to a single binary
file in data/, and from then on just loads that file.

The file format (all of it written by this file, no extra installs):

  1. A magic word, b"EMAILIDX", so we never load some other file by mistake.
  2. A small JSON header: counts, section sizes, and a fingerprint of the
     emails.jsonl it was built from (size + modified time). If you re-run
     parse_emails.py later, the fingerprint no longer matches and loading
     stops with a clear message instead of giving wrong results.
  3. Seven raw sections, one after another:
       words      every word, joined by "\\n" (word number = term id)
       doc_off    where each word's email-id list starts inside `docs`
       docs       ALL email-id lists glued into one long array
       pos_off    where each word's position list starts inside `positions`
       positions  ALL position lists glued into one long array
       doc_starts, doc_ids   the same two arrays as in Step 4

Why glue the lists together?
  The Step 4 index holds ~2 x (number of unique words) separate array
  objects. Writing and reading millions of tiny objects is slow. One long
  array per kind is a single read() straight into memory (array.fromfile),
  which runs at disk speed. To get one word's list we take a slice of the
  long array through a memoryview, which doesn't copy anything.
  Bonus: millions of fewer Python objects means noticeably less RAM.

The search code is NOT duplicated: LoadedIndex inherits search() from
Step 4's InvertedIndex and only changes how a word's list is fetched.

Commands (run from the project root, with the venv active):
  Build the index and save it:   python saved_search.py --save --limit 10000
  Prove saved == freshly built:  python saved_search.py --check --limit 10000
  Benchmark loading from disk:   python bench.py --engine saved --limit 10000
  Quick manual search:           python saved_search.py meeting --limit 10000
  (Leave out --limit to use all emails. Output is counts, times, and
  ids only - never email text.)
"""

import argparse
import gc
import json
import os
import random
import sys
import time
from array import array
from itertools import accumulate
from pathlib import Path

from index_search import DEFAULT_DATA, InvertedIndex, build_index, print_stats

MAGIC = b"EMAILIDX"
FORMAT_VERSION = 1
ITEM = "I"  # 4-byte unsigned ints, same as Step 4
SECTIONS = ["doc_off", "docs", "pos_off", "positions", "doc_starts", "doc_ids"]


def index_path(limit):
    """Where the saved index lives. data/ is gitignored, so it's never committed.
    Each --limit gets its own file, so the 10k test can't overwrite the full one."""
    name = "index_all.idx" if limit is None else f"index_{limit}.idx"
    return Path("data") / name


def source_fingerprint(path):
    """Size and last-modified time of emails.jsonl. Cheap to compute, and it
    changes whenever the file is rewritten."""
    st = os.stat(path)
    return {"size": st.st_size, "mtime_ns": st.st_mtime_ns}


def human_mb(n_bytes):
    return f"{n_bytes / 1024**2:,.0f} MB"


# ---------- saving ----------

def save_index(index, out_path, source_path, limit):
    """Write a built InvertedIndex to `out_path`. Returns the file size in bytes."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Term ids were handed out in insertion order (0, 1, 2, ...), and dicts
    # keep insertion order, so list(vocab) is already sorted by term id.
    words = list(index.vocab)
    assert len(words) == len(index.doc_lists) == len(index.pos_lists)
    words_blob = "\n".join(words).encode("utf-8")

    doc_off = array(ITEM, accumulate(map(len, index.doc_lists), initial=0))
    pos_off = array(ITEM, accumulate(map(len, index.pos_lists), initial=0))
    counts = {
        "doc_off": len(doc_off),
        "docs": doc_off[-1],
        "pos_off": len(pos_off),
        "positions": pos_off[-1],
        "doc_starts": len(index.doc_starts),
        "doc_ids": len(index.doc_ids),
    }
    header = {
        "version": FORMAT_VERSION,
        "item": ITEM,
        "itemsize": array(ITEM).itemsize,
        "byteorder": sys.byteorder,
        "limit": limit,
        "source": source_fingerprint(source_path),
        "num_terms": len(words),
        "num_tokens": index.num_tokens,
        "next_pos": index.next_pos,
        "words_bytes": len(words_blob),
        "counts": counts,
    }
    header_bytes = json.dumps(header).encode("utf-8")

    # Write to a temporary file first and rename it at the end. If you press
    # Ctrl+C halfway, the old index (if any) is untouched and no broken
    # half-written file is left behind under the real name.
    tmp_path = out_path.with_suffix(".tmp")
    with tmp_path.open("wb") as f:
        f.write(MAGIC)
        f.write(len(header_bytes).to_bytes(8, "little"))
        f.write(header_bytes)
        f.write(words_blob)
        doc_off.tofile(f)
        for a in index.doc_lists:   # glue: write each small array back to back
            f.write(a)
        pos_off.tofile(f)
        for a in index.pos_lists:
            f.write(a)
        index.doc_starts.tofile(f)
        index.doc_ids.tofile(f)
    os.replace(tmp_path, out_path)
    return out_path.stat().st_size


# ---------- loading ----------

class LoadedIndex(InvertedIndex):
    """The same index, read back from disk. search() comes from Step 4's
    InvertedIndex unchanged; only the two list-fetching methods differ."""

    name = "saved"

    def __init__(self, vocab, doc_off, docs, pos_off, positions,
                 doc_starts, doc_ids, num_tokens, next_pos):
        self.vocab = vocab
        self.doc_off = doc_off
        self.pos_off = pos_off
        self.docs = docs
        self.positions = positions
        # memoryview slices share memory with the big arrays (no copying)
        self._docs_mv = memoryview(docs)
        self._pos_mv = memoryview(positions)
        self.doc_starts = doc_starts
        self.doc_ids = doc_ids
        self.num_tokens = num_tokens
        self.next_pos = next_pos

    def add(self, *args):
        raise TypeError("a loaded index is read-only; rebuild with --save to change it")

    def _docs(self, tid):
        return self._docs_mv[self.doc_off[tid]:self.doc_off[tid + 1]]

    def _positions(self, tid):
        return self._pos_mv[self.pos_off[tid]:self.pos_off[tid + 1]]

    def stats(self):
        array_bytes = sum(len(a) for a in (self.doc_off, self.docs, self.pos_off,
                                           self.positions, self.doc_starts,
                                           self.doc_ids)) * 4
        return {
            "docs": len(self.doc_ids),
            "tokens": self.num_tokens,
            "unique_words": len(self.vocab),
            "postings": len(self.docs),
            "positions": len(self.positions),
            "array_mb": array_bytes / 1024**2,
        }


def load_index(in_path, source_path=None):
    """Read a saved index file. If `source_path` is given and exists, check
    that the index was built from that exact version of emails.jsonl."""
    in_path = Path(in_path)
    with in_path.open("rb") as f:
        if f.read(len(MAGIC)) != MAGIC:
            sys.exit(f"ERROR: {in_path} is not a saved email index")
        header_len = int.from_bytes(f.read(8), "little")
        header = json.loads(f.read(header_len))
        if header["version"] != FORMAT_VERSION or header["item"] != ITEM:
            sys.exit(f"ERROR: {in_path} was saved by a different version. "
                     "Rebuild it with --save.")
        if header["itemsize"] != array(ITEM).itemsize:
            sys.exit("ERROR: this index was saved on a machine with a different int size. "
                     "Rebuild it with --save.")

        if source_path is not None and Path(source_path).exists():
            if source_fingerprint(source_path) != header["source"]:
                sys.exit(
                    f"ERROR: {source_path} has changed since {in_path} was saved,\n"
                    "so the saved index could give wrong results. Rebuild it:\n"
                    "  python saved_search.py --save"
                    + (f" --limit {header['limit']}" if header["limit"] else "")
                )

        # Check the file is exactly as long as the header says, before
        # reading hundreds of MB (catches a save that was cut off).
        expected = (f.tell() + header["words_bytes"]
                    + sum(header["counts"].values()) * header["itemsize"])
        actual = in_path.stat().st_size
        if actual < expected:
            sys.exit(f"ERROR: {in_path} is cut off (incomplete). Rebuild it with --save.")
        if actual > expected:
            sys.exit(f"ERROR: {in_path} has extra bytes at the end. Rebuild it with --save.")

        words_blob = f.read(header["words_bytes"])
        words = words_blob.decode("utf-8").split("\n") if header["num_terms"] else []

        arrays = {}
        for name in SECTIONS:
            # Make an array of the right size, then read the file straight
            # into its memory: one big read at disk speed, and no temporary
            # copy (array.fromfile would briefly need twice the RAM).
            a = array(ITEM, [0]) * header["counts"][name]
            if f.readinto(a) != len(a) * a.itemsize:
                sys.exit(f"ERROR: {in_path} is cut off (incomplete). Rebuild it with --save.")
            if header["byteorder"] != sys.byteorder:
                a.byteswap()
            arrays[name] = a

    if len(words) != header["num_terms"]:
        sys.exit(f"ERROR: {in_path} has a damaged word list. Rebuild it with --save.")
    # zip + range + dict all run in C, so this is fast even for millions of words
    vocab = dict(zip(words, range(len(words))))
    return LoadedIndex(vocab, arrays["doc_off"], arrays["docs"], arrays["pos_off"],
                       arrays["positions"], arrays["doc_starts"], arrays["doc_ids"],
                       header["num_tokens"], header["next_pos"])


def load_engine(path=DEFAULT_DATA, limit=None):
    """Entry point bench.py calls. For this engine, "load" means read the
    saved index file only. Run --save first."""
    idx_file = index_path(limit)
    if not idx_file.exists():
        sys.exit(
            f"ERROR: no saved index at {idx_file}. Build and save it first:\n"
            "  python saved_search.py --save" + (f" --limit {limit}" if limit else "")
        )
    index = load_index(idx_file, source_path=path)
    gc.freeze()   # same reason as Step 4: keeps bench.py's gc.collect() fast
    return index


# ---------- command line ----------

def cmd_save(data, limit):
    print("Building index from emails.jsonl (this is the slow part)...", flush=True)
    t0 = time.perf_counter()
    index = build_index(data, limit)
    build_s = time.perf_counter() - t0
    print(f"Built index of {len(index):,} emails in {build_s:.2f} s")
    print_stats(index)

    out = index_path(limit)
    print(f"Saving to {out}...", flush=True)
    t0 = time.perf_counter()
    size = save_index(index, out, data, limit)
    save_s = time.perf_counter() - t0
    print(f"Saved in {save_s:.2f} s, file size {human_mb(size)}")

    del index
    gc.collect()
    t0 = time.perf_counter()
    loaded = load_index(out, source_path=data)
    load_s = time.perf_counter() - t0
    print(f"Loaded it back in {load_s:.2f} s "
          f"({build_s / load_s:,.0f}x faster than building)")
    return loaded


def cmd_check(data, limit, seed=0):
    """Build a fresh index AND load the saved one, then prove they're identical:
    every word's email list and position list, plus real searches."""
    from bench import QUERIES

    idx_file = index_path(limit)
    if not idx_file.exists():
        sys.exit(f"ERROR: no saved index at {idx_file}. Run --save first.")
    print("Building a fresh index to compare against...", flush=True)
    built = build_index(data, limit)
    print("Loading the saved index...", flush=True)
    loaded = load_index(idx_file, source_path=data)

    problems = []
    if list(built.vocab) != list(loaded.vocab):
        problems.append("word lists differ")
    else:
        for tid in range(len(built.vocab)):
            if (built._docs(tid) != loaded._docs(tid)
                    or built._positions(tid) != loaded._positions(tid)):
                problems.append(f"lists for word #{tid} differ")
                break
    if built.doc_starts != loaded.doc_starts or built.doc_ids != loaded.doc_ids:
        problems.append("email start tables differ")

    # Real searches too: the benchmark queries plus 1,000 random words.
    rng = random.Random(seed)
    words = list(built.vocab)
    queries = list(QUERIES) + rng.sample(words, min(1000, len(words)))
    for q in queries:
        if built.search(q) != loaded.search(q):
            problems.append(f"search {q!r} differs")
            break

    s = built.stats()
    print(f"Compared {s['unique_words']:,} word lists ({s['postings']:,} postings, "
          f"{s['positions']:,} positions) and {len(queries):,} searches")
    if problems:
        print("MISMATCH: " + "; ".join(problems))
        sys.exit(1)
    print("OK: the saved index is identical to a freshly built one")


def main():
    parser = argparse.ArgumentParser(description="Save/load the inverted index (Step 5).")
    parser.add_argument("query", nargs="?", help='word or phrase, e.g. meeting or "natural gas"')
    parser.add_argument("--limit", type=int, default=None, help="only index the first N emails")
    parser.add_argument("--data", default=str(DEFAULT_DATA), help="path to emails.jsonl")
    parser.add_argument("--save", action="store_true", help="build the index and save it to data/")
    parser.add_argument("--check", action="store_true",
                        help="check that the saved index matches a freshly built one")
    args = parser.parse_args()

    if args.save:
        index = cmd_save(args.data, args.limit)
        if not args.query:
            return
    elif args.check:
        cmd_check(args.data, args.limit)
        return
    elif not args.query:
        parser.error("give a query, or use --save / --check")
    else:
        t0 = time.perf_counter()
        index = load_engine(args.data, args.limit)
        print(f"Loaded {len(index):,} emails from {index_path(args.limit)} "
              f"in {time.perf_counter() - t0:.2f} s")
        print_stats(index)

    t0 = time.perf_counter()
    ids = index.search(args.query)
    search_ms = (time.perf_counter() - t0) * 1000
    print(f'"{args.query}": {len(ids):,} hits in {search_ms:.3f} ms')
    if ids:
        print(f"First ids: {ids[:10]}")


if __name__ == "__main__":
    main()
