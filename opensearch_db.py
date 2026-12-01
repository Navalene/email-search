"""
opensearch_db.py - Steps 8 and 9: OpenSearch, and the naive reindexer.

OpenSearch is a search server built on Lucene, the same inverted-index
library behind Elasticsearch. It runs in Docker next to PostgreSQL.

In real companies the database (PostgreSQL) is the "source of truth" and a
search server like OpenSearch holds a copy that's built for searching.
Copying the data over is called REINDEXING, and it has to be redone
whenever the mapping (how text is split into words) changes. This file
has the first, deliberately NAIVE reindexer:

  - reads the emails from PostgreSQL page by page with LIMIT/OFFSET
    (each page makes Postgres skip over every row before it again)
  - sends ONE HTTP request per email (PUT /emails_all/_doc/<id>)
  - deletes the old index first, so searches fail while it runs
  - keeps OpenSearch's default settings (refresh every second, and a
    disk sync after every single request)
  - can't resume: Ctrl+C means starting over

It prints how its time splits between reading Postgres and sending to
OpenSearch, and saves every reindex run to results/reindex_runs.csv.
Step 9's fast_reindex.py fixes each problem above (bulk API, keyset
pagination, parallel workers, checkpointing, alias swap) and measures the
difference. This naive version stays here, unchanged in how it works, so
the "before" number can be measured again at any time.

Step 9 change: after a fast reindex, "emails_all" is an ALIAS (a second
name) pointing at a real index like "emails_all_v20261201093000123".
Searching works the same through either. The naive reindexer now deletes
whatever is behind the name (the alias's real index too) before it starts.

Matching rules (chosen so ONLY the speed differs from my index):
  A custom analyzer splits text on everything that isn't A-Z, a-z or 0-9
  and lowercases the words, like index_search.tokenize() (plus a fix for
  the two odd characters Python lowercases into a-z letters). Subject and
  body are separate fields, so a phrase can't run from one into the
  other. Unlike Postgres, Lucene has no 16,383-position or 1 MB limit, so
  phrases deep inside very long emails are found too.

The search engine itself (what bench.py runs) sends one request per query:
  a phrase match on subject OR body, in "filter" mode (no relevance
  scoring - my engines don't rank either), asking for every matching id,
  read from a numeric "id" field instead of each stored document.
  OpenSearch normally returns at most 10,000 hits per request, so the
  index is created with max_result_window = number of emails. Its query
  cache is turned off, so repeated benchmark runs really search instead
  of reading a remembered answer (my index doesn't cache answers either).

Use it (from the project root, venv active, BOTH containers running):
  python opensearch_db.py --reindex --limit 10000   # Postgres emails_10000 -> OpenSearch
  python opensearch_db.py --reindex                 # all emails
  python opensearch_db.py --compare --limit 10000   # hit counts vs my index
  python bench.py --engine opensearch --limit 10000
(These print only counts, times and sizes - never email text.)

Talks to OpenSearch with Python's built-in http.client (one kept-open
connection), so there's nothing new to install.
"""

import argparse
import csv
import datetime as dt
import http.client
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode, urlsplit

import postgres_db
from postgres_db import DEFAULT_DATA, q, source_fingerprint, table_name

# Matches the `docker run` command in STEP8_GUIDE.md. Set EMAIL_SEARCH_OS
# to override.
DEFAULT_URL = "http://127.0.0.1:9200"

META_INDEX = "email_search_meta"   # one small document per loaded index
PAGE_SIZE = 1000                   # rows per Postgres page
REINDEX_CSV = Path("results") / "reindex_runs.csv"
REINDEX_FIELDS = [
    "timestamp", "method", "docs", "total_s", "read_s", "send_s", "finish_s",
    "docs_per_s", "index_mb", "opensearch", "machine", "ram_gb", "os", "python", "note",
]


class OpenSearchError(Exception):
    pass


# ---------- talking to OpenSearch ----------

class Client:
    """Minimal OpenSearch client: JSON over one kept-open HTTP connection.
    (Opening a new connection per request would add its own delay to
    every query and every indexed email.)"""

    def __init__(self, url=None):
        self.url = url or os.environ.get("EMAIL_SEARCH_OS", DEFAULT_URL)
        parts = urlsplit(self.url)
        self.host = parts.hostname or "127.0.0.1"
        self.port = parts.port or 9200
        self.conn: Optional[http.client.HTTPConnection] = None
        self.sleep = time.sleep   # tests replace this, so retries don't really wait

    def _connection(self):
        if self.conn is None:
            self.conn = http.client.HTTPConnection(self.host, self.port, timeout=120)
        return self.conn

    def _send(self, method, path, data=None, headers=None):
        """One HTTP request -> (status, raw answer bytes)."""
        for attempt in (1, 2):
            conn = self._connection()
            try:
                conn.request(method, path, body=data, headers=headers or {})
                resp = conn.getresponse()
                return resp.status, resp.read()
            except ConnectionRefusedError:
                self.close()
                sys.exit(
                    f"ERROR: can't connect to OpenSearch at {self.url}.\n"
                    "Is Docker Desktop open and the container running? Try:\n"
                    "  docker start email-os\n"
                    "then wait about 30 seconds (OpenSearch is slow to start) and run this again."
                )
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError):
                # The server closed our kept-open connection: open a new one, once.
                self.close()
                if attempt == 2:
                    raise
        raise AssertionError("unreachable")

    def request(self, method, path, body: Any = None, params=None, ok=(200, 201)) -> Any:
        """Send one request and return the decoded JSON answer. Raises
        OpenSearchError if the status isn't in `ok`."""
        if params:
            path += "?" + urlencode(params)
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"} if data is not None else {}
        status, raw = self._send(method, path, data, headers)
        for attempt in range(5):
            # 429 = "too busy right now" (e.g. its memory is briefly full while
            # it cleans up after a big reindex): wait a little and ask again.
            if status != 429 or 429 in ok:
                break
            self.sleep(0.5 * 2 ** attempt)
            status, raw = self._send(method, path, data, headers)
        answer = json.loads(raw) if raw else {}
        if status not in ok:
            reason = answer.get("error", answer) if isinstance(answer, dict) else answer
            if isinstance(reason, dict):
                reason = reason.get("reason", reason)
            raise OpenSearchError(f"{method} {path} -> HTTP {status}: {reason}")
        return answer

    def bulk(self, ndjson: bytes, params=None):
        """POST /_bulk with newline-separated JSON (an action line, then the
        document, for every email). Returns (HTTP status, decoded answer):
        the caller decides what to retry."""
        path = "/_bulk" + ("?" + urlencode(params) if params else "")
        status, raw = self._send("POST", path, ndjson,
                                 {"Content-Type": "application/x-ndjson"})
        return status, (json.loads(raw) if raw else {})

    def exists(self, path):
        """True if HEAD <path> answers 200 (used for "does this index exist?")."""
        return self._send("HEAD", path)[0] == 200

    def close(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None


def index_name(limit):
    """Same names as the PostgreSQL tables: emails_10000, emails_all."""
    return table_name(limit)


def index_body(docs):
    """Settings and mapping for an email index."""
    return {
        "settings": {
            "number_of_shards": 1,        # one machine, so one shard
            "number_of_replicas": 0,      # no second copy (there's no second machine)
            "max_result_window": max(10_000, docs),   # let one request return every hit
            "queries.cache.enabled": False,           # measure real searches, not a cache
            "analysis": {
                "char_filter": {
                    # The only two characters outside A-Z/a-z/0-9 that Python's
                    # lower() turns into a-z letters (Turkish dotted I and the
                    # Kelvin sign). Mapped first, so the words come out exactly
                    # like index_search.tokenize() makes them.
                    "py_lower": {"type": "mapping",
                                 "mappings": ["\u0130 => i\u0307", "\u212a => k"]},
                },
                "tokenizer": {
                    # Same word rules as index_search.tokenize(): a word is a
                    # run of letters a-z and digits 0-9, everything else splits.
                    "az09": {"type": "pattern", "pattern": "[^A-Za-z0-9]+"},
                },
                "filter": {
                    # Lucene refuses words over 32,766 bytes. None of my queries
                    # is that long, so cutting giant "words" (pasted data) is safe.
                    "max_word": {"type": "truncate", "length": 1000},
                },
                "analyzer": {
                    "email_words": {"type": "custom", "char_filter": ["py_lower"],
                                    "tokenizer": "az09",
                                    "filter": ["lowercase", "max_word"]},
                },
            },
        },
        "mappings": {
            "dynamic": "strict",          # refuse any field not listed here
            "properties": {
                # The email id again, as a number with "doc values" (a column of
                # values Lucene can read very fast), so searches can return ids
                # without opening each stored document.
                "id": {"type": "integer"},
                # norms: False -> no per-field length info, only needed for scoring
                "subject": {"type": "text", "analyzer": "email_words", "norms": False},
                "body": {"type": "text", "analyzer": "email_words", "norms": False},
            },
        },
    }


def server_version(client):
    return client.request("GET", "/")["version"]["number"]


def index_stats(client, index):
    """(size on disk in bytes, number of segments) of an index, or of the
    real index behind an alias: the segments (pieces of the index) that
    searches use right now, read from the segment list. (Step 9 change:
    the store size in _stats is only re-measured every 10 seconds, so right
    after a fast reindex it was out of date and counted merged-away files.)"""
    answer = client.request("GET", f"/{index}/_segments")
    sizes = [seg["size_in_bytes"]
             for idx in answer["indices"].values()
             for copies in idx["shards"].values()
             for copy in copies
             for seg in copy["segments"].values() if seg.get("search")]
    return sum(sizes), len(sizes)


def alias_targets(client, name):
    """The real indexes behind an alias (usually one), or [] if `name`
    isn't an alias (a plain index, or nothing at all)."""
    answer = client.request("GET", f"/_alias/{name}", ok=(200, 404))
    if "error" in answer or "status" in answer:
        return []
    return sorted(answer)


def delete_index_or_alias(client, name):
    """Delete `name` whether it's a plain index (Step 8) or an alias
    (Step 9). OpenSearch refuses DELETE on an alias, so for an alias the
    real indexes behind it are deleted, and the alias goes with them."""
    targets = alias_targets(client, name)
    for target in targets:
        client.request("DELETE", f"/{target}", ok=(200, 404))
    if not targets:
        client.request("DELETE", f"/{name}", ok=(200, 404))


def ensure_meta_index(client):
    if not client.exists(f"/{META_INDEX}"):
        client.request("PUT", f"/{META_INDEX}", {
            "settings": {"number_of_shards": 1, "number_of_replicas": 0},
            "mappings": {"dynamic": False},
        }, ok=(200, 400))   # 400 = another run created it a moment ago


def get_meta(client, index):
    ensure_meta_index(client)
    answer = client.request("GET", f"/{META_INDEX}/_doc/{index}", ok=(200, 404))
    return answer.get("_source") if answer.get("found") else None


# ---------- the naive reindexer ----------

def reindex(path=DEFAULT_DATA, limit=None, index=None, pg_table=None, quiet=False, note=""):
    """Copy a loaded PostgreSQL table into a brand-new OpenSearch index,
    the naive way. Returns a dict of timings and sizes."""
    say = (lambda *a, **k: None) if quiet else print
    index = index or index_name(limit)
    pg_table = pg_table or table_name(limit)

    # open_engine() checks the Postgres table exists and matches emails.jsonl.
    pg = postgres_db.open_engine("like", path, limit, table=pg_table)
    docs = len(pg)
    size, mtime_ns = source_fingerprint(path)
    client = Client()
    version = server_version(client)

    # Naive step 1: throw the old index away. Searches fail until we're done.
    ensure_meta_index(client)
    client.request("DELETE", f"/{META_INDEX}/_doc/{index}", params={"refresh": "true"},
                   ok=(200, 404))
    delete_index_or_alias(client, index)
    client.request("PUT", f"/{index}", index_body(docs))
    client.request("GET", f"/_cluster/health/{index}",
                   params={"wait_for_status": "green", "timeout": "60s"})

    say(f"Reindexing {docs:,} emails: PostgreSQL {pg_table} -> OpenSearch {index}")
    say(f"(naive: LIMIT/OFFSET pages of {PAGE_SIZE:,}, one HTTP request per email)", flush=True)
    every = 10_000 if docs >= 50_000 else max(1, docs // 5)
    read_s = send_s = 0.0
    sent = 0
    page_sql = q("SELECT id, subject, body FROM {t} ORDER BY id LIMIT %s OFFSET %s", t=pg_table)
    t_all = time.perf_counter()
    offset = 0
    while True:
        # Naive step 2: OFFSET pagination. To get page 200, Postgres walks
        # past the first 199,000 rows again, so pages get slower and slower.
        t0 = time.perf_counter()
        rows = pg.conn.execute(page_sql, (PAGE_SIZE, offset)).fetchall()
        read_s += time.perf_counter() - t0
        if not rows:
            break
        offset += len(rows)

        # Naive step 3: one request (and one wait for the answer) per email.
        t0 = time.perf_counter()
        for doc_id, subject, body in rows:
            client.request("PUT", f"/{index}/_doc/{doc_id}", {"id": doc_id, "subject": subject, "body": body})
            sent += 1
            if sent % every == 0:
                elapsed = time.perf_counter() - t_all
                rate = sent / elapsed
                left = (docs - sent) / rate
                left_text = f"{left:,.0f} s" if left < 120 else f"{left / 60:,.0f} min"
                say(f"  {sent:,} emails ({elapsed:,.0f} s, {rate:,.0f} emails/s, "
                    f"about {left_text} left)", flush=True)
        send_s += time.perf_counter() - t0

    # Make everything searchable now, check nothing went missing, and only
    # then write the meta document that tells the benchmark it's complete.
    t0 = time.perf_counter()
    client.request("POST", f"/{index}/_refresh")
    count = client.request("GET", f"/{index}/_count")["count"]
    if count != docs or sent != docs:
        sys.exit(f"ERROR: Postgres has {docs:,} emails, sent {sent:,}, OpenSearch has {count:,}.")
    total_s = time.perf_counter() - t_all
    client.request("PUT", f"/{META_INDEX}/_doc/{index}", {
        "docs": docs, "source_size": size, "source_mtime_ns": mtime_ns,
        "pg_table": pg_table, "reindex_s": total_s, "method": "naive", "index": index,
        "loaded_at": dt.datetime.now().isoformat(timespec="seconds"),
    }, params={"refresh": "true"})
    finish_s = time.perf_counter() - t0
    index_bytes, segments = index_stats(client, index)
    client.close()
    pg.close()
    return {"index": index, "pg_table": pg_table, "docs": docs, "total_s": total_s,
            "read_s": read_s, "send_s": send_s, "finish_s": finish_s,
            "index_bytes": index_bytes, "segments": segments, "version": version,
            "method": "naive", "note": note}


def save_reindex_run(r, csv_path=REINDEX_CSV):
    """Append one reindex run to results/reindex_runs.csv (numbers only),
    so Step 9's faster reindexer can be compared without copying by hand."""
    from bench import machine_info
    row = {
        "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
        "method": r["method"], "docs": r["docs"],
        "total_s": round(r["total_s"], 2), "read_s": round(r["read_s"], 2),
        "send_s": round(r["send_s"], 2), "finish_s": round(r["finish_s"], 2),
        "docs_per_s": round(r["docs"] / r["total_s"], 1) if r["total_s"] else "",
        "index_mb": round(r["index_bytes"] / 1024**2, 1), "opensearch": r["version"],
        "note": r["note"], **machine_info(),
    }
    csv_path = Path(csv_path)
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    new_file = not csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=REINDEX_FIELDS)
        if new_file:
            writer.writeheader()
        writer.writerow(row)
    return csv_path


# ---------- searching ----------

class OpenSearchSearch:
    """Searches one fully reindexed OpenSearch index."""

    name = "opensearch"

    def __init__(self, client, index, docs):
        self.client = client
        self.index = index
        self.docs = docs

    def search(self, query):
        """Sorted ids of emails whose subject or body has `query` as a whole
        word or exact phrase. OpenSearch splits the query into words with the
        same analyzer it used for the emails."""
        body = {
            "size": max(1, self.docs),   # every hit, not just the first 10
            # Return ids without opening each stored document: no _source, no
            # stored fields, just the "id" doc value used for sorting. Reading
            # the stored _id of every hit instead made "meeting" ~20x slower.
            "_source": False,
            "stored_fields": "_none_",
            "sort": [{"id": "asc"}],     # ascending ids, like the other engines
            "track_total_hits": False,   # we count the ids ourselves
            "query": {"bool": {"filter": [{"bool": {
                "should": [{"match_phrase": {"subject": query}},
                           {"match_phrase": {"body": query}}],
                "minimum_should_match": 1,
            }}]}},
        }
        # filter_path trims the answer to just the ids (much less JSON to send)
        answer = self.client.request("POST", f"/{self.index}/_search", body,
                                     params={"filter_path": "hits.hits.sort"})
        hits = answer.get("hits", {}).get("hits", [])   # {} when nothing matched
        return [h["sort"][0] for h in hits]

    def __len__(self):
        return self.docs

    def close(self):
        self.client.close()


def open_engine(path=DEFAULT_DATA, limit=None, index=None):
    """Connect to an index that --reindex finished, and check it matches
    the current emails.jsonl."""
    index = index or index_name(limit)
    client = Client()
    meta = get_meta(client, index)
    cmd = "python opensearch_db.py --reindex" + (f" --limit {limit}" if limit else "")
    if meta is None or not client.exists(f"/{index}"):
        client.close()
        sys.exit(f"ERROR: no complete {index} index in OpenSearch yet "
                 "(never reindexed, or a reindex was stopped halfway). Reindex it:\n"
                 f"  {cmd}")
    if Path(path).exists() and (meta["source_size"], meta["source_mtime_ns"]) != source_fingerprint(path):
        client.close()
        sys.exit(f"ERROR: {index} was built from a different version of {path}.\n"
                 "Load PostgreSQL again (python postgres_db.py --load"
                 + (f" --limit {limit}" if limit else "") + f"), then:\n  {cmd}")
    return OpenSearchSearch(client, index, int(meta["docs"]))


# ---------- command line ----------

def human_mb(n_bytes):
    return f"{n_bytes / 1024**2:,.0f} MB"


def cmd_reindex(data, limit, note):
    try:
        r = reindex(data, limit, note=note)
    except KeyboardInterrupt:
        sys.exit("\nStopped. The index is incomplete, so the benchmark will refuse it "
                 "until a reindex finishes. (The naive reindexer can't resume; "
                 "fast_reindex.py can.)")
    print()
    print(f"Reindexed {r['docs']:,} emails into {r['index']} (OpenSearch {r['version']})")
    print(f"Reindex time: {r['total_s']:.1f} s total = read Postgres {r['read_s']:.1f} s "
          f"+ send to OpenSearch {r['send_s']:.1f} s + refresh/check {r['finish_s']:.1f} s")
    print(f"Speed: {r['docs'] / r['total_s']:,.0f} emails/s, "
          f"{r['send_s'] / r['docs'] * 1000:.2f} ms per email request")
    print(f"Size on disk: {human_mb(r['index_bytes'])} ({r['segments']} segments)")
    print(f"Saved this run to {save_reindex_run(r)}")


def cmd_compare(data, limit):
    """Hit counts of my index vs OpenSearch on the benchmark queries.
    Prints numbers only, never email text."""
    import index_search
    from bench import QUERIES

    engine = open_engine(data, limit)
    print("Building index...", flush=True)
    idx = index_search.build_index(data, limit)
    if len(idx) != len(engine):
        sys.exit(f"ERROR: different email counts: index {len(idx):,}, opensearch {len(engine):,}")
    print()
    header = f"{'query':<18}{'index':>10}{'opensearch':>12}{'differ':>8}"
    print(header)
    print("-" * len(header))
    total = 0
    for query in QUERIES:
        i, o = set(idx.search(query)), set(engine.search(query))
        total += len(i ^ o)
        print(f"{query:<18}{len(i):>10,}{len(o):>12,}{len(i ^ o):>8,}")
    print()
    print("differ = emails found by only one of the two (0 = exactly the same emails).")
    if total:
        print("OpenSearch uses the same word rules as my index, so every 'differ' should be 0.")
        print("Send me a screenshot of this table.")
    engine.close()


def main():
    parser = argparse.ArgumentParser(description="Naive OpenSearch reindexer and hit-count check (Steps 8-9).")
    parser.add_argument("--reindex", action="store_true",
                        help="copy the PostgreSQL table into a new OpenSearch index (naive; "
                             "the fast one is fast_reindex.py)")
    parser.add_argument("--compare", action="store_true",
                        help="compare hit counts with my index on the benchmark queries")
    parser.add_argument("--limit", type=int, default=None, help="only use the first N emails")
    parser.add_argument("--data", default=str(DEFAULT_DATA), help="path to emails.jsonl")
    parser.add_argument("--note", default="", help="free-text note saved with a reindex run")
    args = parser.parse_args()

    if args.reindex:
        cmd_reindex(args.data, args.limit, args.note)
    elif args.compare:
        cmd_compare(args.data, args.limit)
    else:
        parser.error("use --reindex or --compare")


if __name__ == "__main__":
    main()
