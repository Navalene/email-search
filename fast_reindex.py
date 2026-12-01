"""
fast_reindex.py - Step 9: a fast, safe reindexer (PostgreSQL -> OpenSearch).

Step 8's naive reindexer (opensearch_db.py --reindex) copies the emails
one HTTP request at a time. This one fixes each of its five problems:

  1. Bulk API. Up to 1,000 emails go in ONE request (POST /_bulk), so
     OpenSearch answers (and syncs to disk) once per batch, not per email.
     A batch is capped at about 10 MB so one huge email can't make a
     request enormous.
  2. Keyset pagination. Each page asks Postgres for
       WHERE id > <last id of the previous page> ORDER BY id LIMIT 1000
     which jumps straight to the right place with the primary-key index.
     LIMIT/OFFSET instead walks past every earlier row again.
  3. Parallel workers. One thread reads Postgres while 4 worker threads
     (each with its own connection) send batches, so OpenSearch always has
     work and Postgres reads overlap with sending. Threads are enough:
     they spend most of their time waiting on the network, and Python
     lets other threads run while one waits.
  4. Checkpointing. Every couple of seconds it saves "every email up to id
     N is in" to OpenSearch's small meta index. After Ctrl+C or a crash,
     running the same command again carries on from there.
  5. Alias swap. It fills a NEW index (emails_all_v<date and time>) while
     the old one keeps answering searches. At the end one atomic request
     points the name "emails_all" (an ALIAS: a second name for an index)
     at the new index, and only then is the old one deleted. Searches
     never see a missing or half-filled index.

  Plus one standard bulk-loading setting: refresh_interval = -1 while
  loading. Normally OpenSearch makes new emails searchable every second
  (a "refresh", which writes a small new segment). While nobody can search
  the new index yet, that's wasted work, so it's off until the end.

Every run is saved to results/reindex_runs.csv next to the naive runs,
so report.py can show before and after.

Use it (from the project root, venv active, BOTH containers running):
  python fast_reindex.py --limit 10000          # emails_10000
  python fast_reindex.py                        # all emails
  python fast_reindex.py --workers 1            # bulk + keyset only, no parallelism
  python fast_reindex.py --restart              # ignore a saved checkpoint
  python fast_reindex.py --limit 10000 --stop-after 5000   # pretend to crash halfway
(These print only counts, times and sizes - never email text.)
"""

import argparse
import datetime as dt
import json
import queue
import sys
import threading
import time
from typing import Any, Callable, Optional

import postgres_db
from opensearch_db import (DEFAULT_DATA, META_INDEX, Client, OpenSearchError, alias_targets,
                           ensure_meta_index, human_mb, index_body, index_name, index_stats,
                           save_reindex_run, server_version)
from postgres_db import q, source_fingerprint, table_name

PAGE_SIZE = 1000                  # emails per Postgres page (and per bulk request)
MAX_BULK_BYTES = 10 * 1024**2     # split a page into more requests above ~10 MB
DEFAULT_WORKERS = 4               # sending threads; sensible for an 8 GB Mac
CHECKPOINT_EVERY_S = 2.0          # how often the checkpoint is saved
MAX_RETRIES = 8                   # for "too busy" answers (HTTP 429)


class Stopped(Exception):
    """--stop-after reached: behaves like a crash (checkpoint kept)."""


def checkpoint_id(alias):
    return f"{alias}__checkpoint"


def new_index_name(alias):
    """emails_all -> emails_all_v20261201093000123 (date, time, milliseconds)."""
    return f"{alias}_v{dt.datetime.now().strftime('%Y%m%d%H%M%S%f')[:-3]}"


# ---------- sending batches ----------

def bulk_bodies(index, rows):
    """Turn a page of (id, subject, body) rows into one or more _bulk
    request bodies (newline-separated JSON), each at most ~MAX_BULK_BYTES."""
    bodies, parts, size = [], [], 0
    for doc_id, subject, body in rows:
        action = json.dumps({"index": {"_index": index, "_id": str(doc_id)}})
        doc = json.dumps({"id": doc_id, "subject": subject, "body": body})
        piece = f"{action}\n{doc}\n".encode("utf-8")
        if parts and size + len(piece) > MAX_BULK_BYTES:
            bodies.append(b"".join(parts))
            parts, size = [], 0
        parts.append(piece)
        size += len(piece)
    if parts:
        bodies.append(b"".join(parts))
    return bodies


def send_bulk(client, body, sleep=time.sleep):
    """Send one bulk request. If OpenSearch says it's too busy (HTTP 429,
    for the whole request or some emails in it), wait and send the whole
    batch again: it's safe, because each email keeps its id, so a resend
    overwrites instead of adding a copy. Any other error stops the run."""
    # filter_path: only send back errors (not one line per email), so the
    # answer stays tiny when everything worked.
    params = {"filter_path": "errors,items.*.error,items.*.status"}
    for attempt in range(MAX_RETRIES + 1):
        status, answer = client.bulk(body, params)
        if status == 200 and not answer.get("errors"):
            return attempt
        items = [next(iter(i.values())) for i in answer.get("items", [])]
        failed = [i for i in items if i.get("error")]
        busy = status == 429 or (status == 200 and failed and all(i.get("status") == 429 for i in failed))
        if not busy or attempt == MAX_RETRIES:
            real = [i for i in failed if i.get("status") != 429] or failed
            reason: Any = real[0]["error"] if real else answer.get("error", answer)
            if isinstance(reason, dict):
                reason = f"{reason.get('type')}: {reason.get('reason')}"
            raise OpenSearchError(f"bulk request failed (HTTP {status}): {reason}")
        sleep(min(0.5 * 2 ** attempt, 10))
    raise AssertionError("unreachable")


class Workers:
    """N threads, each with its own OpenSearch connection. The main thread
    puts pages on `todo`; a worker sends the page and reports it on `done`."""

    def __init__(self, n, index):
        self.index = index
        self.todo: "queue.Queue[Optional[tuple[int, list]]]" = queue.Queue(maxsize=n * 2)
        self.done: "queue.Queue[tuple[int, float, int]]" = queue.Queue()
        self.error: Optional[BaseException] = None
        self.stop = threading.Event()
        self.threads = [threading.Thread(target=self._run, daemon=True, name=f"worker-{i + 1}")
                        for i in range(n)]
        for t in self.threads:
            t.start()

    def _run(self):
        client = Client()
        try:
            while not self.stop.is_set():
                item = self.todo.get()
                if item is None:
                    return
                seq, rows = item
                t0 = time.perf_counter()
                retries = 0
                for body in bulk_bodies(self.index, rows):
                    retries += send_bulk(client, body)
                self.done.put((seq, time.perf_counter() - t0, retries))
        except BaseException as e:   # report it to the main thread, which stops the run
            self.error = e
            self.stop.set()
        finally:
            client.close()

    def check(self):
        if self.error is not None:
            raise self.error

    def put(self, item):
        """Hand a page to the workers, waiting while they're all busy."""
        while True:
            self.check()
            try:
                self.todo.put(item, timeout=0.2)
                return
            except queue.Full:
                pass

    def finish(self):
        """No more pages: let each worker finish and exit."""
        for _ in self.threads:
            self.put(None)
        for t in self.threads:
            while t.is_alive():
                t.join(0.2)
                self.check()
        self.check()

    def abandon(self):
        """Stop quickly (Ctrl+C or an error): unsent pages are dropped,
        which is fine, because the checkpoint only covers confirmed ones."""
        self.stop.set()
        try:
            while True:
                self.todo.get_nowait()
        except queue.Empty:
            pass
        for _ in self.threads:
            try:
                self.todo.put_nowait(None)
            except queue.Full:
                break
        for t in self.threads:
            t.join(5)


# ---------- checkpoints ----------

def load_checkpoint(client, alias, pg_table, docs, size, mtime_ns):
    """A saved checkpoint that still fits this run, or None."""
    ensure_meta_index(client)
    answer = client.request("GET", f"/{META_INDEX}/_doc/{checkpoint_id(alias)}", ok=(200, 404))
    cp = answer.get("_source") if answer.get("found") else None
    if cp is None:
        return None
    fits = (cp.get("pg_table") == pg_table and cp.get("docs") == docs
            and cp.get("source_size") == size and cp.get("source_mtime_ns") == mtime_ns
            and client.exists(f"/{cp.get('index')}"))
    return cp if fits else None


def save_checkpoint(client, alias, cp):
    client.request("PUT", f"/{META_INDEX}/_doc/{checkpoint_id(alias)}", cp)


def delete_checkpoint(client, alias):
    client.request("DELETE", f"/{META_INDEX}/_doc/{checkpoint_id(alias)}", ok=(200, 404))


def settled_stats(client, index, timeout_s=120.0):
    """(size on disk, segments) once OpenSearch has finished merging.

    A bulk load writes many small segments (pieces of the index) that
    OpenSearch keeps merging into bigger ones in the background for a
    while. Measuring right away would give a number that depends on
    timing, so wait (up to 2 minutes) until no merge is running and the
    segments stop changing. Not part of the reindex time: the new index is
    already live and searchable."""
    deadline = time.perf_counter() + timeout_s
    previous = None
    while time.perf_counter() < deadline:
        client.request("POST", f"/{index}/_refresh")   # lets finished merges take over
        merging = client.request("GET", f"/{index}/_stats/merge")["_all"]["primaries"]["merges"]["current"]
        now = index_stats(client, index)
        if not merging and now == previous:
            return now
        previous = None if merging else now
        time.sleep(1)
    return index_stats(client, index)


def leftover_indexes(client, alias, keep):
    """Half-built <alias>_v... indexes from stopped runs that nothing uses."""
    rows = client.request("GET", f"/_cat/indices/{alias}_v*", params={"format": "json", "h": "index"})
    return sorted(r["index"] for r in rows if r["index"] not in keep)


# ---------- the fast reindexer ----------

def reindex(path=DEFAULT_DATA, limit=None, alias=None, pg_table=None, workers=DEFAULT_WORKERS,
            page_size=PAGE_SIZE, restart=False, stop_after=None, quiet=False, note="",
            on_page: Optional[Callable[[int], None]] = None):
    """Copy a loaded PostgreSQL table into OpenSearch the fast way, then
    point `alias` at the result. Returns a dict of timings and sizes.
    on_page(emails_confirmed) is called after each confirmed page (tests
    use it to search in the middle of a reindex)."""
    say = (lambda *a, **k: None) if quiet else print
    alias = alias or index_name(limit)
    pg_table = pg_table or table_name(limit)

    pg = postgres_db.open_engine("like", path, limit, table=pg_table)
    docs = len(pg)
    size, mtime_ns = source_fingerprint(path)
    client = Client()
    version = server_version(client)
    ensure_meta_index(client)

    # Old live index(es) behind the name: an alias's targets, or a plain
    # index from Step 8's naive reindexer. They keep serving searches.
    live = alias_targets(client, alias)

    # Resume from a checkpoint, or start a new index.
    cp: Optional[dict[str, Any]] = None
    if not restart:
        cp = load_checkpoint(client, alias, pg_table, docs, size, mtime_ns)
    keep = set(live) | ({cp["index"]} if cp else set())
    for old in leftover_indexes(client, alias, keep):
        client.request("DELETE", f"/{old}", ok=(200, 404))   # from a stopped or --restart run
    if cp is None:
        delete_checkpoint(client, alias)
        target = new_index_name(alias)
        settings = index_body(docs)
        settings["settings"]["refresh_interval"] = "-1"   # no refreshes while loading
        client.request("PUT", f"/{target}", settings)
        client.request("GET", f"/_cluster/health/{target}",
                       params={"wait_for_status": "green", "timeout": "60s"})
        cp = {"index": target, "pg_table": pg_table, "docs": docs, "source_size": size,
              "source_mtime_ns": mtime_ns, "last_id": 0, "done": 0,
              "started_at": dt.datetime.now().isoformat(timespec="seconds")}
        save_checkpoint(client, alias, cp)
        resumed = False
    else:
        target = cp["index"]
        resumed = True

    plural = "s" if workers != 1 else ""
    say(f"Reindexing {docs:,} emails: PostgreSQL {pg_table} -> OpenSearch {target}")
    say(f"(fast: keyset pages of {page_size:,}, bulk requests, {workers} worker{plural}; "
        f"searches keep using the current {alias} until the swap)")
    if resumed:
        say(f"Resuming from the checkpoint: {cp['done']:,} of {docs:,} emails already in "
            f"(up to id {cp['last_id']:,})")
    sys.stdout.flush()

    page_sql = q("SELECT id, subject, body FROM {t} WHERE id > %s ORDER BY id LIMIT %s",
                 t=pg_table)
    every = 25_000 if docs >= 50_000 else max(1, docs // 5)
    start_done = cp["done"]
    read_s = 0.0
    pages: dict[int, tuple[int, int]] = {}   # page number -> (its last id, its size)
    finished: set[int] = set()
    next_confirm = 0      # pages before this one are all confirmed
    retries = 0
    last_save = time.perf_counter()
    next_progress = (start_done // every + 1) * every
    pool = Workers(workers, target)

    def confirm():
        """Move the checkpoint forward over pages the workers finished.
        Pages finish out of order; the checkpoint only moves past a page
        once every page before it is done too."""
        nonlocal next_confirm, last_save, next_progress, retries
        while True:
            try:
                seq, _, r = pool.done.get_nowait()
            except queue.Empty:
                break
            finished.add(seq)
            retries += r
        moved = False
        while next_confirm in finished:
            finished.discard(next_confirm)
            cp["last_id"], n = pages.pop(next_confirm)
            cp["done"] += n
            next_confirm += 1
            moved = True
            if on_page:
                on_page(cp["done"])
        if moved:
            if cp["done"] >= next_progress:
                elapsed = time.perf_counter() - t_all
                rate = (cp["done"] - start_done) / elapsed if elapsed else 0.0
                left = (docs - cp["done"]) / rate if rate else 0.0
                say(f"  {cp['done']:,} emails ({elapsed:,.0f} s, {rate:,.0f} emails/s, "
                    f"about {left:,.0f} s left)", flush=True)
                next_progress = (cp["done"] // every + 1) * every
            if time.perf_counter() - last_save >= CHECKPOINT_EVERY_S:
                save_checkpoint(client, alias, cp)
                last_save = time.perf_counter()

    t_all = time.perf_counter()
    try:
        last_id = cp["last_id"]
        seq = 0
        handed_out = 0
        while True:
            if stop_after is not None and handed_out >= stop_after:
                # Pretend to crash: let the workers finish what they have,
                # so the checkpoint covers exactly those emails, then stop.
                pool.finish()
                confirm()
                raise Stopped()
            # Keyset pagination: start right after the last id we read.
            t0 = time.perf_counter()
            rows = pg.conn.execute(page_sql, (last_id, page_size)).fetchall()
            read_s += time.perf_counter() - t0
            if not rows:
                break
            last_id = rows[-1][0]
            pages[seq] = (last_id, len(rows))
            pool.put((seq, rows))
            seq += 1
            handed_out += len(rows)
            confirm()
        pool.finish()
        confirm()
    except (KeyboardInterrupt, Exception):   # Ctrl+C, --stop-after, or an error
        pool.abandon()
        try:
            save_checkpoint(client, alias, cp)   # only confirmed pages are in it
        finally:
            client.close()
            pg.close()
        raise
    load_s = time.perf_counter() - t_all

    # Finish: turn refreshes back on, make everything searchable, check the
    # count, and only then swap the alias over.
    t0 = time.perf_counter()
    client.request("PUT", f"/{target}/_settings", {"index": {"refresh_interval": None}})
    client.request("POST", f"/{target}/_refresh")
    count = client.request("GET", f"/{target}/_count")["count"]
    if count != docs:
        client.close()
        pg.close()
        sys.exit(f"ERROR: Postgres has {docs:,} emails but {target} has {count:,}. "
                 "Run again with --restart.")
    live = alias_targets(client, alias)   # look again right before swapping
    plain_live = not live and client.exists(f"/{alias}")
    actions: list[dict] = [{"remove": {"index": old, "alias": alias}} for old in live]
    actions.append({"add": {"index": target, "alias": alias}})
    if plain_live:
        # Step 8's plain index has the name we want: drop it in the same step.
        actions.append({"remove_index": {"index": alias}})
    client.request("POST", "/_aliases", {"actions": actions})   # all at once, or nothing
    swap_s = time.perf_counter() - t0
    total_s = time.perf_counter() - t_all

    method = f"fast ({workers} worker{plural})" + (", resumed" if resumed else "")
    client.request("PUT", f"/{META_INDEX}/_doc/{alias}", {
        "docs": docs, "source_size": size, "source_mtime_ns": mtime_ns,
        "pg_table": pg_table, "reindex_s": total_s, "method": method, "index": target,
        "loaded_at": dt.datetime.now().isoformat(timespec="seconds"),
    }, params={"refresh": "true"})
    delete_checkpoint(client, alias)
    for old in live:   # nobody searches these any more
        client.request("DELETE", f"/{old}", ok=(200, 404))
    say("Swapped. Waiting for OpenSearch to finish merging, to measure the size "
        "(not part of the reindex time)...", flush=True)
    index_bytes, segments = settled_stats(client, target)
    client.close()
    pg.close()
    sent = docs - start_done
    return {"index": target, "alias": alias, "pg_table": pg_table, "docs": sent,
            "total_docs": docs, "total_s": total_s, "read_s": read_s, "send_s": load_s,
            "finish_s": swap_s, "index_bytes": index_bytes, "segments": segments,
            "version": version, "method": method, "workers": workers, "retries": retries,
            "resumed": resumed, "replaced": live or ([alias] if plain_live else []),
            "note": note}


# ---------- command line ----------

def main():
    parser = argparse.ArgumentParser(description="Fast OpenSearch reindexer (Step 9).")
    parser.add_argument("--limit", type=int, default=None, help="only use the first N emails")
    parser.add_argument("--data", default=str(DEFAULT_DATA), help="path to emails.jsonl")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                        help=f"sending threads (default {DEFAULT_WORKERS})")
    parser.add_argument("--restart", action="store_true",
                        help="ignore a saved checkpoint and start from the first email")
    parser.add_argument("--stop-after", type=int, default=None, metavar="N",
                        help="stop after N emails (whole pages), as if it crashed, to try resuming")
    parser.add_argument("--note", default="", help="free-text note saved with the run")
    args = parser.parse_args()
    if not 1 <= args.workers <= 16:
        parser.error("--workers must be between 1 and 16")

    try:
        r = reindex(args.data, args.limit, workers=args.workers, restart=args.restart,
                    stop_after=args.stop_after, note=args.note)
    except KeyboardInterrupt:
        sys.exit("\nStopped. The checkpoint is saved and searches still use the old index.\n"
                 "Run the same command again to carry on from where it stopped.")
    except Stopped:
        sys.exit("\nStopped on purpose (--stop-after), like a crash. The checkpoint is saved\n"
                 "and searches still use the old index. Run the same command again, without\n"
                 "--stop-after, to carry on from where it stopped.")

    print()
    print(f"Reindexed {r['docs']:,} emails into {r['index']} (OpenSearch {r['version']})")
    if r["resumed"]:
        print(f"(resumed: {r['total_docs'] - r['docs']:,} were already in from the stopped run)")
    print(f"Reindex time: {r['total_s']:.1f} s total = read + send {r['send_s']:.1f} s "
          f"(at the same time) + refresh/check/swap {r['finish_s']:.1f} s")
    print(f"  of which reading Postgres: {r['read_s']:.1f} s (keyset pages, "
          "while the workers were sending)")
    print(f"Speed: {r['docs'] / r['total_s']:,.0f} emails/s")
    if r["retries"]:
        print(f"OpenSearch was busy {r['retries']:,} times; those batches were sent again.")
    print(f"Size on disk: {human_mb(r['index_bytes'])} ({r['segments']} segments)")
    swapped = ", ".join(r["replaced"]) if r["replaced"] else "nothing (first time)"
    print(f"Alias swap: {r['alias']} -> {r['index']} (replaced {swapped})")
    print(f"Saved this run to {save_reindex_run(r)}")


if __name__ == "__main__":
    main()
