# Benchmark results

- **Data:** 255,499 emails from the Enron dataset (deduplicated)
- **Machine:** Apple M1, 8 GB RAM, macOS 27.0.1, Python 3.15.2
- **Queries:** the same 10 queries for every engine (query set v1)
- **Generated:** 2026-12-01 by `report.py` from `benchmark_results.csv`

## Summary

| Engine | How it works | Startup | Peak RAM | Typical query | Faster than baseline |
| --- | --- | ---: | ---: | ---: | ---: |
| `baseline` | Linear scan: substring check on every email | 1.99 s | 585 MB | 230.0 ms | (reference) |
| `index` | Inverted index, built from emails.jsonl at startup | 22.3 s | 664 MB | 0.30 ms | 772x |
| `saved` | Inverted index, loaded from a saved file | 0.44 s | 506 MB | 0.29 ms | 803x |
| `postgres_like` | PostgreSQL `ILIKE '%word%'`, no index (reads every row) | 0.07 s | 63 MB (client) | 1,479.3 ms | 6.4x slower |
| `postgres_fts` | PostgreSQL full-text search (`tsvector` + GIN index) | 0.07 s | 65 MB (client) | 23.9 ms | 9.6x |
| `opensearch` | OpenSearch 3 (Lucene inverted index), phrase filter | 0.06 s | 86 MB (client) | 19.5 ms | 12x |

Startup = loading the emails (baseline), building the index (`index`) or reading the saved index file (`saved`). Typical query = median of the 10 per-query medians below. For PostgreSQL and OpenSearch, startup is only connecting to a server that was loaded beforehand (a one-time cost, like saving the index file), and peak RAM is only the Python client: the server's own memory isn't included. Query times include the round trip to the server in Docker.

## Time per query (median)

| Query | `baseline` | `index` | `saved` | `postgres_like` | `postgres_fts` | `opensearch` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| meeting | 249.4 ms | 0.35 ms (706x) | 0.33 ms (749x) | 3,952.0 ms (16x slower) | 26.0 ms (9.6x) | 38.2 ms (6.5x) |
| enron | 208.7 ms | 1.4 ms (150x) | 1.4 ms (153x) | 3,761.6 ms (18x slower) | 73.0 ms (2.9x) | 101.8 ms (2.1x) |
| please | 239.1 ms | 1.4 ms (171x) | 1.4 ms (173x) | 1,404.5 ms (5.9x slower) | 68.3 ms (3.5x) | 96.8 ms (2.5x) |
| california | 211.9 ms | 0.24 ms (898x) | 0.23 ms (910x) | 1,437.6 ms (6.8x slower) | 19.9 ms (11x) | 22.4 ms (9.5x) |
| contract | 231.0 ms | 0.24 ms (951x) | 0.24 ms (963x) | 1,436.7 ms (6.2x slower) | 21.8 ms (11x) | 21.9 ms (11x) |
| arbitration | 224.8 ms | 0.013 ms (17,294x) | 0.013 ms (17,294x) | 1,533.7 ms (6.8x slower) | 11.2 ms (20x) | 13.0 ms (17x) |
| subpoena | 281.7 ms | 0.006 ms (46,950x) | 0.006 ms (46,950x) | 1,496.3 ms (5.3x slower) | 10.4 ms (27x) | 12.5 ms (23x) |
| "conference call" | 229.0 ms | 7.8 ms (29x) | 8.0 ms (29x) | 1,472.6 ms (6.4x slower) | 86.0 ms (2.7x) | 16.6 ms (14x) |
| "natural gas" | 242.4 ms | 16.0 ms (15x) | 16.3 ms (15x) | 1,486.1 ms (6.1x slower) | 101.4 ms (2.4x) | 17.1 ms (14x) |
| zzyzxqv | 220.2 ms | <0.001 ms (>220,168x) | <0.001 ms (>220,168x) | 1,421.8 ms (6.5x slower) | 0.66 ms (335x) | 2.4 ms (92x) |

In brackets: how many times faster than the baseline on that query.

## Hit counts

| Query | `baseline` | `index` | `saved` | `postgres_like` | `postgres_fts` | `opensearch` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| meeting | 30,037 | 27,861 | 27,861 | 30,037 | 27,861 | 27,861 |
| enron | 114,436 | 112,591 | 112,591 | 114,436 | 112,591 | 112,591 |
| please | 114,628 | 113,786 | 113,786 | 114,628 | 113,786 | 113,786 |
| california | 19,187 | 19,098 | 19,098 | 19,187 | 19,098 | 19,098 |
| contract | 28,123 | 20,319 | 20,319 | 28,123 | 20,319 | 20,319 |
| arbitration | 1,096 | 1,091 | 1,091 | 1,096 | 1,091 | 1,091 |
| subpoena | 714 | 501 | 501 | 714 | 501 | 501 |
| "conference call" | 5,268 | 5,222 | 5,222 | 5,268 | 5,210 | 5,222 |
| "natural gas" | 8,003 | 8,222 | 8,222 | 8,003 | 8,219 | 8,222 |
| zzyzxqv | 0 | 0 | 0 | 0 | 0 | 0 |

The baseline is a substring match ("meeting" also finds "meetings"), the index matches whole words, so the baseline finds more hits for common words. For phrases the index can find a few more, because it also matches "natural-gas" or a line break between the two words. `postgres_like` uses the baseline's rules and `postgres_fts` uses the index's word rules, so each should match its partner. `postgres_fts` can miss a phrase deep inside a very long email, because Postgres stops counting word positions after 16,383. `opensearch` uses the index's word rules (a custom analyzer) and has no position limit, so it should match `index` exactly.

## Cold start: startup + N typical queries

| Engine | 1 query | 100 queries | 10,000 queries | Beats the baseline |
| --- | ---: | ---: | ---: | ---: |
| `baseline` | 2.22 s | 25.0 s | 38 min | - |
| `index` | 22.3 s | 22.3 s | 25.2 s | after 89 queries |
| `saved` | 0.44 s | 0.47 s | 3.30 s | from the 1st query |
| `postgres_like` | 1.54 s | 148.0 s | 247 min | only for the 1st query |
| `postgres_fts` | 0.09 s | 2.45 s | 238.8 s | from the 1st query |
| `opensearch` | 0.08 s | 2.01 s | 195.3 s | from the 1st query |

Estimated as startup + N x typical query time. Building the index costs time up front; this shows how quickly it pays for itself. "Only for the 1st query" / "only up to N queries" means the engine starts faster but is slower per query, so the baseline overtakes it after that.

## Reindexing: PostgreSQL to OpenSearch

| Method | How it works | Total time | Emails/s | Reading Postgres | Faster than naive | Index size | Searches during it | After a crash |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | --- |
| naive | One request per email, `LIMIT/OFFSET` pages, 1 connection | 286.9 s | 890 | 23.1 s | (reference) | 393 MB | fail (old index deleted first) | starts over |
| fast (1 worker) | Bulk requests, keyset pages, 1 worker (no parallelism) | 39.8 s | 6,423 | 5.91 s | 7.2x | 423 MB | keep working (alias swap) | resumes from checkpoint |
| fast (4 workers) | Bulk requests, keyset pages, 4 parallel workers | 16.8 s | 15,172 | 8.42 s | 17x | 431 MB | keep working (alias swap) | resumes from checkpoint |

Copying every email from PostgreSQL (the source of truth) into a fresh OpenSearch index, as you must after changing how text is split into words. Total time includes the final refresh and count check. The naive reindexer reads a page, then sends it, so its time is reading + sending. The fast one reads the next page while its workers send, so reading Postgres is hidden inside its total. It also turns OpenSearch's 1-second refresh off while loading and fills a new index behind an alias, swapping it in only when complete. Both build the same index: `opensearch_db.py --compare` shows 0 differences after each.

## How it was measured

- `bench.py` runs each query as a warm-up first (thrown away), then times each measured run with `time.perf_counter()`, after a `gc.collect()` so a garbage-collection pause never lands inside a run.
- Each query's time is the median of its measured runs. The fast engines get more measured runs, because sub-millisecond times are noisier.
- Each engine is a separate `python bench.py` run on the same machine and the same data, one after another, with other heavy apps closed.

| Engine | Run at | Warm-up runs | Measured runs | Note |
| --- | --- | ---: | ---: | --- |
| `baseline` | 2026-11-29 14:33:41 | 1 | 5 | step6 |
| `index` | 2026-11-29 14:34:56 | 1 | 50 | step6 |
| `saved` | 2026-11-29 14:35:40 | 1 | 50 | step6 |
| `postgres_like` | 2026-11-30 13:09:05 | 1 | 5 | step7 |
| `postgres_fts` | 2026-11-30 13:22:40 | 1 | 50 | step7 |
| `opensearch` | 2026-11-30 16:46:54 | 1 | 50 | step8 |
