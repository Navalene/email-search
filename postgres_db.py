"""
postgres_db.py - Step 7: PostgreSQL as a search engine, for comparison.

My engines (Steps 3 to 5) are plain Python. Here the same emails go into
a real database, PostgreSQL 18, running in Docker, and we try the two
ways people usually search text in it:

  postgres_like  WHERE subject ILIKE '%meeting%' OR body ILIKE '%meeting%'
                 A case-insensitive substring match with no index. Postgres
                 reads every row, like my baseline. Same matching rules as
                 the baseline, so the hit counts should be the same.

  postgres_fts   WHERE tsv @@ phraseto_tsquery('simple', 'natural gas')
                 Postgres's built-in full-text search. Each email's words
                 are stored in a "tsvector" column (word -> positions) with
                 a GIN index on it, which is Postgres's inverted index.
                 Same idea as my index_search.py.

This file loads the emails into Postgres and holds the code both engines
share. The two engine files bench.py imports are tiny:
postgres_like_search.py and postgres_fts_search.py.

Matching rules for postgres_fts (chosen so ONLY the speed differs):
  Postgres's normal word splitter keeps "foo@enron.com" or "jeff.skilling"
  as one word, so "enron" wouldn't find it. My index splits on everything
  that isn't a-z or 0-9. To compare like with like, the text is cleaned the
  same way before Postgres sees it (lowercase, then every run of non a-z0-9
  characters becomes a space), and the 'simple' config is used (no
  stemming, no stop words). A phrase can't run from the subject into the
  body, same as my index.
  Postgres has limits my index doesn't: positions stop counting at 16,383
  words into an email, a word keeps at most 255 positions per email, and
  one email's tsvector can't be over 1 MB (very long emails get their body
  cut until it fits). Single words aren't affected. A phrase deep inside
  a very long email can be missed. `--compare` shows how much that matters.

Use it (run from the project root, with the venv active and the Docker
container running):
  python postgres_db.py --load --limit 10000    # load the first 10k emails
  python postgres_db.py --load                  # load all emails
  python postgres_db.py --compare --limit 10000 # hit counts vs my engines
  python bench.py --engine postgres_like --limit 10000
  python bench.py --engine postgres_fts --limit 10000
(These print only counts, times and sizes - never email text.)

Each --limit gets its own table (emails_10000, emails_all), so loading the
full set doesn't overwrite the 10k one. A small table, email_search_tables,
remembers what was loaded from which emails.jsonl, so the benchmark refuses
to run on a table that doesn't match your current data.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

try:
    import psycopg
    from psycopg import sql
except ModuleNotFoundError:
    sys.exit("ERROR: psycopg isn't installed. With the venv active, run:\n"
             "  pip install -r requirements.txt")

from index_search import tokenize

DEFAULT_DATA = Path("data") / "emails.jsonl"

# How to reach the database in Docker. Matches the `docker run` command in
# STEP7_GUIDE.md. Port 5433 (not Postgres's usual 5432) so it can't clash
# with any other Postgres on the Mac. Set EMAIL_SEARCH_PG to override.
DEFAULT_DSN = "postgresql://postgres:emailsearch@127.0.0.1:5433/emails"

META_TABLE = "email_search_tables"

# Turns subject + body into a tsvector with the same words as my index.
#  - lower() + regexp_replace(): same word rules as index_search.tokenize()
#  - 'qqgapqq' takes position 1 of the body and is then deleted, which
#    leaves a one-position gap so no phrase runs from subject into body
#  - bodies over 150,000 characters might not fit in 1 MB, so only those
#    take the slower path that halves the body until it fits
EMAIL_TSV_SQL = r"""
CREATE OR REPLACE FUNCTION email_tsv(subject text, body text)
RETURNS tsvector
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
DECLARE
    s tsvector := to_tsvector('simple',
        regexp_replace(lower(coalesce(subject, '')), '[^a-z0-9]+', ' ', 'g'));
    b text := regexp_replace(lower(coalesce(body, '')), '[^a-z0-9]+', ' ', 'g');
    n int;
    v tsvector;
BEGIN
    IF length(b) <= 150000 THEN
        RETURN s || ts_delete(to_tsvector('simple', 'qqgapqq ' || b), 'qqgapqq'::text);
    END IF;
    n := length(b);
    LOOP
        BEGIN
            v := s || ts_delete(to_tsvector('simple', 'qqgapqq ' || left(b, n)), 'qqgapqq'::text);
            IF n < length(b) THEN
                RAISE WARNING 'email_tsv: body cut to % of % characters', n, length(b);
            END IF;
            RETURN v;
        EXCEPTION WHEN program_limit_exceeded THEN
            n := n / 2;
        END;
    END LOOP;
END
$$;
"""


# ---------- connecting ----------

def dsn():
    return os.environ.get("EMAIL_SEARCH_PG", DEFAULT_DSN)


def connect(autocommit=True):
    try:
        return psycopg.connect(dsn(), autocommit=autocommit, connect_timeout=5)
    except psycopg.OperationalError as e:
        first_line = str(e).strip().splitlines()[0] if str(e).strip() else repr(e)
        sys.exit(
            "ERROR: can't connect to PostgreSQL.\n"
            f"  ({first_line})\n"
            "Is Docker Desktop open and the container running? Try:\n"
            "  docker start email-pg\n"
            "then wait 5 seconds and run this again."
        )


def table_name(limit):
    return "emails_all" if limit is None else f"emails_{int(limit)}"


def source_fingerprint(path):
    """Size + modification time of emails.jsonl (same idea as saved_search.py):
    if the file changes, the loaded table is out of date."""
    st = Path(path).stat()
    return st.st_size, st.st_mtime_ns


def q(template, **tables):
    """A SQL statement with table/index names filled in safely, e.g.
    q("DROP TABLE {t}", t="emails_all"). sql.Identifier quotes each name,
    so a name can never be mistaken for SQL code."""
    return sql.SQL(template).format(**{k: sql.Identifier(v) for k, v in tables.items()})


def fetch_one(conn, query, params=()):
    """First row of a query that always returns exactly one row."""
    row = conn.execute(query, params).fetchone()
    assert row is not None
    return row


def ensure_meta(conn):
    conn.execute(q("""
        CREATE TABLE IF NOT EXISTS {meta} (
            table_name      text PRIMARY KEY,
            docs            integer NOT NULL,
            source_size     bigint NOT NULL,
            source_mtime_ns bigint NOT NULL,
            load_s          double precision NOT NULL,
            loaded_at       timestamptz NOT NULL DEFAULT now()
        )""", meta=META_TABLE))


# ---------- loading ----------

def clean(text):
    """Postgres text can't hold the NUL character (\\x00), and a broken
    character (a lone surrogate from bad JSON escapes) can't be sent as
    UTF-8. Both are rare. NUL becomes a space (it already separates words
    for my index, so word matches stay the same); a broken character
    becomes "?". Normal text passes through untouched."""
    if "\x00" in text:
        text = text.replace("\x00", " ")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        text = text.encode("utf-8", "replace").decode("utf-8")
    return text


def read_emails(path, limit):
    """Yield (id, subject, body) from emails.jsonl, like build_index() does."""
    path = Path(path)
    if not path.exists():
        sys.exit(
            f"ERROR: can't find {path}\n"
            "Run this from the project root (the folder that contains data/), "
            "e.g. cd ~/Desktop/Coding_Projects/email-search"
        )
    count = 0
    last_id = 0
    with path.open("r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, start=1):
            if limit is not None and count >= limit:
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
            count += 1
            yield doc_id, clean(email.get("subject") or ""), clean(email.get("body") or "")


def human_mb(n_bytes):
    return f"{n_bytes / 1024**2:,.0f} MB"


def load_table(path=DEFAULT_DATA, limit=None, table=None, quiet=False):
    """Load emails.jsonl into a fresh table, then index it.

    Loads into <table>_loading first and only swaps it in at the very end,
    so stopping halfway (Ctrl+C) never leaves a half-loaded table behind
    that the benchmark would use. Returns a dict of timings and sizes.
    """
    say = (lambda *a, **k: None) if quiet else print
    table = table or table_name(limit)
    tmp = f"{table}_loading"
    size, mtime_ns = source_fingerprint(path) if Path(path).exists() else (0, 0)

    conn = connect()
    cut_bodies = []
    conn.add_notice_handler(
        lambda d: cut_bodies.append(d.message_primary)
        if (d.message_primary or "").startswith("email_tsv:") else None)
    conn.execute("SET client_min_messages = warning")   # hide "word is too long" notices
    conn.execute("SET maintenance_work_mem = '256MB'")  # faster index builds (default 64MB)
    ensure_meta(conn)
    conn.execute(EMAIL_TSV_SQL)
    conn.execute(q("DROP TABLE IF EXISTS {tmp}", tmp=tmp))
    # PostgreSQL 18 makes generated columns VIRTUAL (computed on every read)
    # unless you say STORED. We want it computed once, at load time.
    conn.execute(q("""
        CREATE TABLE {tmp} (
            id      integer NOT NULL,
            subject text NOT NULL,
            body    text NOT NULL,
            tsv     tsvector GENERATED ALWAYS AS (email_tsv(subject, body)) STORED
        )""", tmp=tmp))

    times = {}
    say(f"Copying emails into {table} (Postgres builds each tsvector as it goes)...", flush=True)
    t_all = t0 = time.perf_counter()
    docs = 0
    with conn.cursor() as cur:
        with cur.copy(q("COPY {tmp} (id, subject, body) FROM STDIN", tmp=tmp)) as copy:
            for row in read_emails(path, limit):
                copy.write_row(row)
                docs += 1
                if docs % 50_000 == 0:
                    say(f"  {docs:,} emails ({time.perf_counter() - t0:.0f} s)", flush=True)
    times["copy_s"] = time.perf_counter() - t0
    say(f"  {docs:,} emails copied in {times['copy_s']:.1f} s")

    say("Adding the primary key (id)...", flush=True)
    t0 = time.perf_counter()
    conn.execute(q("ALTER TABLE {tmp} ADD CONSTRAINT {pkey} PRIMARY KEY (id)",
                   tmp=tmp, pkey=f"{tmp}_pkey"))
    times["pkey_s"] = time.perf_counter() - t0
    say(f"  done in {times['pkey_s']:.1f} s")

    say("Building the GIN full-text index...", flush=True)
    t0 = time.perf_counter()
    conn.execute(q("CREATE INDEX {gin} ON {tmp} USING gin (tsv)", tmp=tmp, gin=f"{tmp}_tsv"))
    times["gin_s"] = time.perf_counter() - t0
    say(f"  done in {times['gin_s']:.1f} s")

    say("VACUUM ANALYZE (table statistics for the query planner)...", flush=True)
    t0 = time.perf_counter()
    conn.execute(q("VACUUM (ANALYZE) {tmp}", tmp=tmp))
    times["vacuum_s"] = time.perf_counter() - t0
    say(f"  done in {times['vacuum_s']:.1f} s")
    times["total_s"] = time.perf_counter() - t_all

    # Swap the new table in, all or nothing.
    with conn.transaction():
        conn.execute(q("DROP TABLE IF EXISTS {t}", t=table))
        conn.execute(q("ALTER TABLE {tmp} RENAME TO {t}", tmp=tmp, t=table))
        conn.execute(q("ALTER INDEX {a} RENAME TO {b}", a=f"{tmp}_pkey", b=f"{table}_pkey"))
        conn.execute(q("ALTER INDEX {a} RENAME TO {b}", a=f"{tmp}_tsv", b=f"{table}_tsv"))
        conn.execute(q("""
            INSERT INTO {meta} (table_name, docs, source_size, source_mtime_ns, load_s)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (table_name) DO UPDATE SET
                docs = EXCLUDED.docs, source_size = EXCLUDED.source_size,
                source_mtime_ns = EXCLUDED.source_mtime_ns,
                load_s = EXCLUDED.load_s, loaded_at = now()""", meta=META_TABLE),
            (table, docs, size, mtime_ns, times["total_s"]))

    row = fetch_one(conn,
        "SELECT pg_total_relation_size(%s), pg_relation_size(%s), "
        "pg_database_size(current_database()), split_part(current_setting('server_version'), ' ', 1)",
        (table, f"{table}_tsv"))
    conn.close()
    return {"table": table, "docs": docs, "cut_bodies": len(cut_bodies),
            "total_bytes": row[0], "gin_bytes": row[1], "db_bytes": row[2],
            "server_version": row[3], **times}


# ---------- searching ----------

def like_pattern(query):
    """'%query%' for ILIKE, with ILIKE's own wildcards (% and _) and its
    escape character (\\) escaped, so they're matched literally."""
    q = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{q}%"


class PostgresSearch:
    """One open connection to a loaded table. `kind` is 'like' or 'fts'."""

    def __init__(self, conn, table, docs, kind):
        if kind not in ("like", "fts"):
            raise ValueError(kind)
        self.conn = conn
        self.table = table
        self.docs = docs
        self.kind = kind
        self.name = f"postgres_{kind}"
        if kind == "like":
            self.sql = q("SELECT id FROM {t} "
                         "WHERE subject ILIKE %s OR body ILIKE %s ORDER BY id", t=table)
        else:
            self.sql = q("SELECT id FROM {t} "
                         "WHERE tsv @@ phraseto_tsquery('simple', %s) ORDER BY id", t=table)

    def search(self, query):
        """Sorted ids of matching emails, like the other engines return."""
        if self.kind == "like":
            pattern = like_pattern(query)
            params = (pattern, pattern)
        else:
            words = tokenize(query)          # same word rules as my index
            if not words:
                return []
            params = (" ".join(words),)
        with self.conn.cursor() as cur:
            cur.execute(self.sql, params)
            return [r[0] for r in cur.fetchall()]

    def __len__(self):
        return self.docs

    def close(self):
        self.conn.close()


def open_engine(kind, path=DEFAULT_DATA, limit=None, table=None):
    """Connect to an already loaded table and check it matches emails.jsonl."""
    table = table or table_name(limit)
    conn = connect()
    ensure_meta(conn)
    row = conn.execute(
        q("SELECT docs, source_size, source_mtime_ns FROM {meta} WHERE table_name = %s",
          meta=META_TABLE), (table,)).fetchone()
    exists = fetch_one(conn, "SELECT to_regclass(%s) IS NOT NULL", (table,))[0]
    load_cmd = "python postgres_db.py --load" + (f" --limit {limit}" if limit else "")
    if row is None or not exists:
        conn.close()
        sys.exit(f"ERROR: no {table} table in PostgreSQL yet. Load it first:\n  {load_cmd}")
    docs, size, mtime_ns = row
    if Path(path).exists() and (size, mtime_ns) != source_fingerprint(path):
        conn.close()
        sys.exit(f"ERROR: {table} was loaded from a different version of {path}.\n"
                 f"Load it again:\n  {load_cmd}")
    return PostgresSearch(conn, table, docs, kind)


# ---------- command line ----------

def cmd_load(data, limit):
    print(f"Database: {dsn().split('@')[-1]}")
    r = load_table(data, limit)
    print()
    print(f"Loaded {r['docs']:,} emails into {r['table']} (PostgreSQL {r['server_version']})")
    print(f"Load time: {r['total_s']:.1f} s total = copy {r['copy_s']:.1f} s "
          f"+ primary key {r['pkey_s']:.1f} s + GIN index {r['gin_s']:.1f} s "
          f"+ vacuum {r['vacuum_s']:.1f} s")
    print(f"Size on disk: table + indexes {human_mb(r['total_bytes'])} "
          f"(GIN index {human_mb(r['gin_bytes'])}), whole database {human_mb(r['db_bytes'])}")
    if r["cut_bodies"]:
        n = r["cut_bodies"]
        print(f"Note: {n:,} very long email {'body was' if n == 1 else 'bodies were'} cut to fit "
              "Postgres's 1 MB tsvector limit (full-text search only; ILIKE sees the full text).")


def cmd_compare(data, limit):
    """Hit counts of all four engines on the benchmark queries. Prints
    numbers only, never email text."""
    import baseline_search
    import index_search
    from bench import QUERIES

    like = open_engine("like", data, limit)
    fts = open_engine("fts", data, limit)
    print("Loading baseline...", flush=True)
    base = baseline_search.load_engine(data, limit)
    print("Building index...", flush=True)
    idx = index_search.build_index(data, limit)
    if not (len(base) == len(idx) == len(like) == len(fts)):
        sys.exit(f"ERROR: engines have different email counts: baseline {len(base):,}, "
                 f"index {len(idx):,}, postgres {len(like):,}")
    print()
    header = (f"{'query':<18}{'baseline':>10}{'pg_like':>10}{'differ':>8}"
              f"{'index':>10}{'pg_fts':>10}{'differ':>8}")
    print(header)
    print("-" * len(header))
    total_like = total_fts = 0
    for q in QUERIES:
        b, l = set(base.search(q)), set(like.search(q))
        i, f = set(idx.search(q)), set(fts.search(q))
        d1, d2 = len(b ^ l), len(i ^ f)
        total_like += d1
        total_fts += d2
        print(f"{q:<18}{len(b):>10,}{len(l):>10,}{d1:>8,}{len(i):>10,}{len(f):>10,}{d2:>8,}")
    print()
    print("differ = emails found by only one of the pair (0 = exactly the same emails).")
    print("pg_like should match baseline, pg_fts should match index.")
    if total_like or total_fts:
        print("A few differences can come from rare characters (ones Python and Postgres")
        print("lowercase differently, or a NUL character, which Postgres can't store), or")
        print("for pg_fts phrases, Postgres's position limits in very long emails.")
        print("Send me a screenshot if any 'differ' is over 1% of its hits.")
    like.close()
    fts.close()


def main():
    parser = argparse.ArgumentParser(description="Load emails into PostgreSQL and compare hit counts (Step 7).")
    parser.add_argument("--load", action="store_true", help="load emails.jsonl into PostgreSQL")
    parser.add_argument("--compare", action="store_true",
                        help="compare hit counts with baseline and index on the benchmark queries")
    parser.add_argument("--limit", type=int, default=None, help="only use the first N emails")
    parser.add_argument("--data", default=str(DEFAULT_DATA), help="path to emails.jsonl")
    args = parser.parse_args()

    if args.load:
        cmd_load(args.data, args.limit)
    elif args.compare:
        cmd_compare(args.data, args.limit)
    else:
        parser.error("use --load or --compare")


if __name__ == "__main__":
    main()
