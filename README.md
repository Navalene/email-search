# Email Search Engine (from scratch)

A full-text search engine for email, written from scratch in plain Python, then benchmarked against **PostgreSQL** and **OpenSearch** on **255,499 real emails** from the public Enron dataset. Every number below was measured on one laptop, with the same data and the same 10 queries for every engine, and the tables are generated from the raw results by a script, not typed by hand.

**Headline results** (Apple M1, 8 GB RAM, Python 3.15.2):

- My inverted index answers a typical query in **0.30 ms**, **772x faster** than a linear scan (230 ms).
- Saved to disk, it starts in **0.44 s** instead of 22.3 s, and beats the linear scan **from the very first query**.
- PostgreSQL full-text search takes **23.9 ms** and OpenSearch **19.5 ms** per typical query. PostgreSQL `ILIKE` takes **1,479 ms**, 6.4x *slower* than my linear scan.
- My fast reindexer copies all 255,499 emails from PostgreSQL into OpenSearch in **16.8 s** instead of 286.9 s (**17x faster**), and searches keep working the whole time.

Full results: [results/benchmark_report_255499.md](results/benchmark_report_255499.md) (all emails) and [results/benchmark_report_10000.md](results/benchmark_report_10000.md) (first 10,000).

## Contents

- [Results](#results)
- [How my search engine works](#how-my-search-engine-works)
- [PostgreSQL and OpenSearch](#postgresql-and-opensearch)
- [Making the reindexer 17x faster](#making-the-reindexer-17x-faster)
- [What I learned](#what-i-learned)
- [How it was measured](#how-it-was-measured)
- [Run it yourself](#run-it-yourself)
- [Project layout](#project-layout)
- [Build history](#build-history)

## Results

### Search speed

<!-- copied from results/benchmark_report_255499.md -->
| Engine | How it works | Startup | Peak RAM | Typical query | Faster than baseline |
| --- | --- | ---: | ---: | ---: | ---: |
| `baseline` | Linear scan: substring check on every email | 1.99 s | 585 MB | 230.0 ms | (reference) |
| `index` | Inverted index, built from emails.jsonl at startup | 22.3 s | 664 MB | 0.30 ms | 772x |
| `saved` | Inverted index, loaded from a saved file | 0.44 s | 506 MB | 0.29 ms | 803x |
| `postgres_like` | PostgreSQL `ILIKE '%word%'`, no index (reads every row) | 0.07 s | 63 MB (client) | 1,479.3 ms | 6.4x slower |
| `postgres_fts` | PostgreSQL full-text search (`tsvector` + GIN index) | 0.07 s | 65 MB (client) | 23.9 ms | 9.6x |
| `opensearch` | OpenSearch 3 (Lucene inverted index), phrase filter | 0.06 s | 86 MB (client) | 19.5 ms | 12x |
<!-- end of copy -->

**Typical query** is the median of the 10 per-query medians. **Startup** is loading the emails (`baseline`), building the index (`index`) or reading the saved index file (`saved`). For PostgreSQL and OpenSearch, startup is only connecting to a server that was loaded beforehand, and peak RAM is only the Python client, not the server.

One-time setup costs that aren't in the table:

| Engine | One-time setup | Size |
| --- | ---: | ---: |
| `saved` | build + save the index file: about 23 s | 435 MB file |
| `postgres_fts` | load all emails and build the GIN index: 92.5 s | 1,117 MB database |
| `opensearch` | reindex from PostgreSQL: 16.8 s (fast) or 286.9 s (naive) | 431 MB index |

The per-query times range from 0.006 ms (`subpoena`, a rare word) to 16 ms (`"natural gas"`, a phrase with thousands of matches) for my index. The full per-query table, the hit counts and a "startup + N queries" table are in the [full report](results/benchmark_report_255499.md).

### Reindexing PostgreSQL into OpenSearch

<!-- copied from results/benchmark_report_255499.md -->
| Method | How it works | Total time | Emails/s | Reading Postgres | Faster than naive | Index size | Searches during it | After a crash |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | --- |
| naive | One request per email, `LIMIT/OFFSET` pages, 1 connection | 286.9 s | 890 | 23.1 s | (reference) | 393 MB | fail (old index deleted first) | starts over |
| fast (1 worker) | Bulk requests, keyset pages, 1 worker (no parallelism) | 39.8 s | 6,423 | 5.91 s | 7.2x | 423 MB | keep working (alias swap) | resumes from checkpoint |
| fast (4 workers) | Bulk requests, keyset pages, 4 parallel workers | 16.8 s | 15,172 | 8.42 s | 17x | 431 MB | keep working (alias swap) | resumes from checkpoint |
<!-- end of copy -->

Both reindexers build the same index: `opensearch_db.py --compare` finds 0 differences in hit counts against my own index after each one.

## How my search engine works

Everything is in [`index_search.py`](index_search.py) and [`saved_search.py`](saved_search.py), using only Python's standard library.

- **Words:** lowercase the text, then split on anything that isn't `a-z` or `0-9`. So `Natural-Gas` becomes `natural`, `gas`.
- **Inverted index:** for every word, a sorted list of the emails that contain it, plus a sorted list of every position where it appears. Positions count words across all emails as one long stream, with a gap between emails and between subject and body, so a phrase can never run from one email into the next.
- **One word:** a dictionary lookup that returns the stored list. Nothing is scanned.
- **A phrase like "natural gas":** take every position of `natural`, add 1, and intersect with the positions of `gas`. Both steps run in Python's built-in C code (`map` and `set`), not in a Python loop.
- **Memory:** the lists are `array('I')` (4 bytes per number) instead of Python lists (about 36 bytes per number), which keeps the full index under 700 MB on an 8 GB laptop. After building, `gc.freeze()` tells the garbage collector to stop re-checking the index's millions of objects.
- **Saving to disk:** the saved file glues every word's list into one long array, plus an offsets array that says where each word's piece starts. Loading is then mostly two big reads, and `memoryview` slices out one word's list without copying it. That's why `saved` starts in 0.44 s and uses less RAM than building.
- **Safety:** the file remembers the size and timestamp of the emails file it came from and refuses to load if that changed. It's written to a temporary file and renamed at the end, so stopping a save halfway never leaves a broken index. `saved_search.py --check` compares every word's lists and 1,010 searches between a fresh build and the loaded file.

The baseline ([`baseline_search.py`](baseline_search.py)) is the honest "before": load every email into memory and check `query in subject or query in body` for each one.

## PostgreSQL and OpenSearch

Both run locally in Docker, and each one is matched with my engine that follows the same matching rules, so only the speed differs:

| Engine | What it runs | Same rules as |
| --- | --- | --- |
| `postgres_like` | `WHERE subject ILIKE '%meeting%' OR body ILIKE '%meeting%'` | `baseline` (substring, reads every row) |
| `postgres_fts` | a `tsvector` column with a GIN index, queried with `phraseto_tsquery('simple', ...)` | `index` (Postgres's own inverted index) |
| `opensearch` | a custom analyzer with my word rules, `match_phrase` on subject or body | `index` (Lucene's inverted index) |

[`postgres_db.py --compare`](postgres_db.py) and [`opensearch_db.py --compare`](opensearch_db.py) check that each pair finds the same emails. OpenSearch matches my index exactly on all 10 queries. PostgreSQL full-text search differs by a handful of hits on the two phrases, because Postgres stops counting word positions after 16,383, so a phrase deep inside a very long email can't be found.

## Making the reindexer 17x faster

When you change how text is split into words, every email has to be copied from the source of truth (PostgreSQL) into a fresh OpenSearch index. [`opensearch_db.py --reindex`](opensearch_db.py) is the naive version, and [`fast_reindex.py`](fast_reindex.py) fixes each of its problems:

| The naive reindexer... | The fast one... | Why it helps |
| --- | --- | --- |
| sends one HTTP request per email | sends 1,000 emails per `_bulk` request (capped at about 10 MB) | 256 requests instead of 255,499 |
| reads Postgres with `LIMIT 1000 OFFSET n` | reads with `WHERE id > last_id ORDER BY id LIMIT 1000` (keyset pagination) | Postgres jumps to the right row through the primary key instead of walking past every earlier row again |
| reads, then sends, then reads | has 4 worker threads sending while the main thread reads the next page | OpenSearch always has work, and reading Postgres is hidden inside the sending time |
| starts over after a crash | saves a checkpoint every 2 seconds and resumes from it | a crash costs seconds, not the whole run |
| deletes the old index first | fills a new index behind an alias and swaps the name in one atomic step at the end | searches keep working, with the old answers, the whole time |

It also turns off OpenSearch's once-a-second refresh while loading, since nobody can search the new index before the swap. The 1-worker row splits the gain in two: bulk requests and keyset pages alone give **7.2x**, and parallel workers take it to **17x**. During the 4-worker run, a second terminal asked OpenSearch for the email count once a second and got 255,499 every time.

## What I learned

- **An index is a trade: time up front for speed later.** Building costs 22.3 s, so `index` only beats the linear scan after 89 queries. Saving it to disk removes that trade: `saved` wins from the first query.
- **My index beats PostgreSQL and OpenSearch per query, and that's expected.** It runs inside the same Python process, keeps everything in memory, and only returns matching ids. The servers pay for a network round trip to Docker, ranking and filtering machinery, durability, and handling many users at once. They're the right choice for a real product; the point here was to understand what they do under the hood.
- **A database doesn't make a bad query fast.** `ILIKE '%word%'` can't use an index, so Postgres reads every row from disk and is 6.4x slower than a Python loop over emails already in memory. The same database with a GIN index is 62x faster than that.
- **Most of the naive reindexer's time was waiting.** 263 of its 287 seconds were spent on 255,499 round trips. Batching removed the waiting; parallelism then used the CPU that was left.
- **"Same results" has to be checked, not assumed.** Substring matching and whole-word matching give different hit counts (`meeting` also finds `meetings`), and Postgres has a word-position limit. Every engine has a `--compare` command, and the hit count table in the full report shows exactly where they differ and why.

## How it was measured

- [`bench.py`](bench.py) runs every engine through the same 10 queries: common words (`meeting`, `enron`, `please`), medium (`california`, `contract`), rare (`arbitration`, `subpoena`), two phrases (`"conference call"`, `"natural gas"`) and a word that never appears (`zzyzxqv`).
- Each query gets a warm-up run that's thrown away, then 5 measured runs for the slow engines and 50 for the fast ones, each timed with `time.perf_counter()` after a `gc.collect()`. A query's time is the median of its runs.
- Every run is appended to `benchmark_results.csv` with the machine's details, and [`report.py`](report.py) turns the CSV into the Markdown tables in `results/`. Reindex runs go to [`results/reindex_runs.csv`](results/reindex_runs.csv).
- Same machine (Apple M1, 8 GB RAM, macOS), same data, one engine at a time, with other heavy apps closed. PostgreSQL 18 and OpenSearch 3.10.1 ran in Docker Desktop on the same laptop.
- Everything was run on the first 10,000 emails first, then on all 255,499.

## Run it yourself

You need Python 3 (I used 3.15.2), Docker Desktop for the PostgreSQL and OpenSearch parts, and about 8 GB of free disk (the unpacked emails, the saved index and the two Docker images add up).

**1. Get the data.** The emails are not in this repo. Download `enron_mail_20150507.tar.gz` from the [Enron Email Dataset at CMU](https://www.cs.cmu.edu/~enron/) into `data/`, then:

```
tar -xzf data/enron_mail_20150507.tar.gz -C data
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python parse_emails.py
```

`parse_emails.py` reads the 517,401 raw files in `data/maildir/`, removes 261,902 duplicates (Enron stores a copy of an email in every folder it's in, each with its own Message-ID, so duplicates are found by a SHA-1 fingerprint of the content) and writes 255,499 emails to `data/emails.jsonl` in about 2 minutes.

**2. Benchmark my engines.** Add `--limit 10000` to any command to try it on the first 10,000 emails.

```
python bench.py --engine baseline
python bench.py --engine index --runs 50
python saved_search.py --save
python bench.py --engine saved --runs 50
```

**3. PostgreSQL** (port 5433, only reachable from your own machine):

```
docker run --name email-pg -e POSTGRES_PASSWORD=emailsearch -e POSTGRES_DB=emails -p 127.0.0.1:5433:5432 --shm-size=256m -v email-pg-data:/var/lib/postgresql -d postgres:18
python postgres_db.py --load
python bench.py --engine postgres_like
python bench.py --engine postgres_fts --runs 50
```

**4. OpenSearch** (wait about 30 seconds after `docker run`):

```
docker run --name email-os -e discovery.type=single-node -e DISABLE_SECURITY_PLUGIN=true -e DISABLE_PERFORMANCE_ANALYZER_AGENT_CLI=true -e "OPENSEARCH_JAVA_OPTS=-Xms1g -Xmx1g" -p 127.0.0.1:9200:9200 -v email-os-data:/usr/share/opensearch/data -d opensearchproject/opensearch:3.10.1
python opensearch_db.py --reindex
python fast_reindex.py --workers 1
python fast_reindex.py
python bench.py --engine opensearch --runs 50
```

**5. Make the report:**

```
python report.py
```

**Tests** use made-up emails only (the PostgreSQL and OpenSearch tests need their containers running):

```
python test_index.py
python test_saved.py
python test_report.py
python test_postgres.py
python test_opensearch.py
python test_fast_reindex.py
```

## Project layout

| File | What it does |
| --- | --- |
| [`parse_emails.py`](parse_emails.py) | raw Enron maildir to one clean, deduplicated `data/emails.jsonl` |
| [`bench.py`](bench.py) | runs any engine on the fixed query list and saves the timings |
| [`baseline_search.py`](baseline_search.py) | linear scan, the "before" |
| [`index_search.py`](index_search.py) | my inverted index with phrase search |
| [`saved_search.py`](saved_search.py) | saves the index to one file and loads it back |
| [`postgres_db.py`](postgres_db.py) | loads emails into PostgreSQL, shared Postgres code, `--compare` |
| [`postgres_like_search.py`](postgres_like_search.py), [`postgres_fts_search.py`](postgres_fts_search.py) | the two PostgreSQL engines for `bench.py` |
| [`opensearch_db.py`](opensearch_db.py) | OpenSearch client, the naive reindexer, `--compare` |
| [`opensearch_search.py`](opensearch_search.py) | the OpenSearch engine for `bench.py` |
| [`fast_reindex.py`](fast_reindex.py) | the fast reindexer |
| [`report.py`](report.py) | turns the raw timings into the tables in `results/` |
| [`check_readme.py`](check_readme.py) | checks this README's results tables match the generated report |
| `test_*.py` | tests for each part |
| [`results/`](results/) | generated reports and reindex timings |

## Build history

Built one step at a time, each step measured before moving on:

| Step | What | Commit |
| --- | --- | --- |
| 1 | Project setup | `d963bac` |
| 2 | Parse and deduplicate the emails | `7a5fd48` |
| 3 | Baseline substring search and benchmark harness | `2da3a8f` |
| 4 | Inverted index with phrase search | `f1dbd83` |
| 5 | Save and load the index | `c06470b` |
| 6 | Benchmark report generator | `151e738` |
| 7 | PostgreSQL `ILIKE` and full-text search | `4d74cc4` |
| 8 | OpenSearch and the naive reindexer | `a7f58e9` |
| 9 | Fast reindexer | `b073b5a` |
| 10 | This README | |

## Data and privacy

The [Enron Email Dataset](https://www.cs.cmu.edu/~enron/) was made public during the federal investigation of Enron and is published by Carnegie Mellon University for research. These are still real people's emails, so this repo never includes them: `data/` is gitignored, and the results, tests and this README only contain counts, times and sizes. The tests use made-up emails.
