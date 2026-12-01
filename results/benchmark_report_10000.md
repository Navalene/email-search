# Benchmark results

- **Data:** 10,000 emails from the Enron dataset (deduplicated)
- **Machine:** Apple M1, 8 GB RAM, macOS 27.0.1, Python 3.15.2
- **Queries:** the same 10 queries for every engine (query set v1)
- **Generated:** 2026-12-01 by `report.py` from `benchmark_results.csv`

## Summary

| Engine | How it works | Startup | Peak RAM | Typical query | Faster than baseline |
| --- | --- | ---: | ---: | ---: | ---: |
| `baseline` | Linear scan: substring check on every email | 0.15 s | 51 MB | 11.8 ms | (reference) |
| `index` | Inverted index, built from emails.jsonl at startup | 1.12 s | 72 MB | 0.008 ms | 1,470x |
| `saved` | Inverted index, loaded from a saved file | 0.02 s | 55 MB | 0.007 ms | 1,568x |
| `postgres_like` | PostgreSQL `ILIKE '%word%'`, no index (reads every row) | 0.03 s | 45 MB (client) | 190.4 ms | 16x slower |
| `postgres_fts` | PostgreSQL full-text search (`tsvector` + GIN index) | 0.04 s | 46 MB (client) | 2.3 ms | 5.2x |
| `opensearch` | OpenSearch 3 (Lucene inverted index), phrase filter | 0.03 s | 43 MB (client) | 3.2 ms | 3.6x |

Startup = loading the emails (baseline), building the index (`index`) or reading the saved index file (`saved`). Typical query = median of the 10 per-query medians below. For PostgreSQL and OpenSearch, startup is only connecting to a server that was loaded beforehand (a one-time cost, like saving the index file), and peak RAM is only the Python client: the server's own memory isn't included. Query times include the round trip to the server in Docker.

## Time per query (median)

| Query | `baseline` | `index` | `saved` | `postgres_like` | `postgres_fts` | `opensearch` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| meeting | 17.4 ms | 0.009 ms (1,930x) | 0.008 ms (2,171x) | 195.8 ms (11x slower) | 12.0 ms (1.4x) | 12.6 ms (1.4x) |
| enron | 12.0 ms | 0.048 ms (251x) | 0.049 ms (245x) | 172.0 ms (14x slower) | 13.0 ms (1.1x slower) | 14.0 ms (1.2x slower) |
| please | 11.5 ms | 0.045 ms (255x) | 0.050 ms (230x) | 184.3 ms (16x slower) | 13.4 ms (1.2x slower) | 14.1 ms (1.2x slower) |
| california | 10.7 ms | 0.004 ms (2,670x) | 0.004 ms (2,670x) | 186.8 ms (17x slower) | 1.2 ms (9.1x) | 3.1 ms (3.5x) |
| contract | 12.0 ms | 0.007 ms (1,717x) | 0.007 ms (1,717x) | 190.8 ms (16x slower) | 12.0 ms (1.0x) | 11.5 ms (1.0x) |
| arbitration | 10.7 ms | 0.001 ms (10,725x) | 0.001 ms (10,725x) | 197.4 ms (18x slower) | 0.88 ms (12x) | 2.8 ms (3.9x) |
| subpoena | 13.5 ms | 0.001 ms (13,543x) | 0.001 ms (13,543x) | 195.4 ms (14x slower) | 0.68 ms (20x) | 2.6 ms (5.3x) |
| "conference call" | 10.9 ms | 0.18 ms (60x) | 0.19 ms (58x) | 190.1 ms (17x slower) | 2.0 ms (5.5x) | 2.8 ms (3.8x) |
| "natural gas" | 12.1 ms | 0.52 ms (23x) | 0.51 ms (24x) | 192.5 ms (16x slower) | 2.6 ms (4.7x) | 3.4 ms (3.6x) |
| zzyzxqv | 10.5 ms | <0.001 ms (>10,542x) | <0.001 ms (>10,542x) | 184.1 ms (17x slower) | 0.58 ms (18x) | 2.4 ms (4.4x) |

In brackets: how many times faster than the baseline on that query.

## Hit counts

| Query | `baseline` | `index` | `saved` | `postgres_like` | `postgres_fts` | `opensearch` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| meeting | 759 | 696 | 696 | 759 | 696 | 696 |
| enron | 4,373 | 4,314 | 4,314 | 4,373 | 4,314 | 4,314 |
| please | 4,221 | 4,183 | 4,183 | 4,221 | 4,183 | 4,183 |
| california | 335 | 334 | 334 | 335 | 334 | 334 |
| contract | 768 | 548 | 548 | 768 | 548 | 548 |
| arbitration | 15 | 15 | 15 | 15 | 15 | 15 |
| subpoena | 13 | 8 | 8 | 13 | 8 | 8 |
| "conference call" | 124 | 122 | 122 | 124 | 122 | 122 |
| "natural gas" | 360 | 369 | 369 | 360 | 369 | 369 |
| zzyzxqv | 0 | 0 | 0 | 0 | 0 | 0 |

The baseline is a substring match ("meeting" also finds "meetings"), the index matches whole words, so the baseline finds more hits for common words. For phrases the index can find a few more, because it also matches "natural-gas" or a line break between the two words. `postgres_like` uses the baseline's rules and `postgres_fts` uses the index's word rules, so each should match its partner. `postgres_fts` can miss a phrase deep inside a very long email, because Postgres stops counting word positions after 16,383. `opensearch` uses the index's word rules (a custom analyzer) and has no position limit, so it should match `index` exactly.

## Cold start: startup + N typical queries

| Engine | 1 query | 100 queries | 10,000 queries | Beats the baseline |
| --- | ---: | ---: | ---: | ---: |
| `baseline` | 0.16 s | 1.32 s | 117.7 s | - |
| `index` | 1.12 s | 1.12 s | 1.20 s | after 83 queries |
| `saved` | 0.02 s | 0.02 s | 0.09 s | from the 1st query |
| `postgres_like` | 0.22 s | 19.1 s | 32 min | never |
| `postgres_fts` | 0.04 s | 0.26 s | 22.8 s | from the 1st query |
| `opensearch` | 0.04 s | 0.36 s | 32.3 s | from the 1st query |

Estimated as startup + N x typical query time. Building the index costs time up front; this shows how quickly it pays for itself. "Only for the 1st query" / "only up to N queries" means the engine starts faster but is slower per query, so the baseline overtakes it after that.

## Reindexing: PostgreSQL to OpenSearch

| Method | How it works | Total time | Emails/s | Reading Postgres | Faster than naive | Index size | Searches during it | After a crash |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | --- |
| naive | One request per email, `LIMIT/OFFSET` pages, 1 connection | 14.9 s | 672 | 0.44 s | (reference) | 14 MB | fail (old index deleted first) | starts over |
| fast (4 workers) | Bulk requests, keyset pages, 4 parallel workers | 1.03 s | 9,709 | 0.33 s | 14x | 20 MB | keep working (alias swap) | resumes from checkpoint |

Copying every email from PostgreSQL (the source of truth) into a fresh OpenSearch index, as you must after changing how text is split into words. Total time includes the final refresh and count check. The naive reindexer reads a page, then sends it, so its time is reading + sending. The fast one reads the next page while its workers send, so reading Postgres is hidden inside its total. It also turns OpenSearch's 1-second refresh off while loading and fills a new index behind an alias, swapping it in only when complete. Both build the same index: `opensearch_db.py --compare` shows 0 differences after each.

## How it was measured

- `bench.py` runs each query as a warm-up first (thrown away), then times each measured run with `time.perf_counter()`, after a `gc.collect()` so a garbage-collection pause never lands inside a run.
- Each query's time is the median of its measured runs. The fast engines get more measured runs, because sub-millisecond times are noisier.
- Each engine is a separate `python bench.py` run on the same machine and the same data, one after another, with other heavy apps closed.

| Engine | Run at | Warm-up runs | Measured runs | Note |
| --- | --- | ---: | ---: | --- |
| `baseline` | 2026-11-29 14:27:02 | 1 | 5 | step6 |
| `index` | 2026-11-29 14:27:52 | 1 | 5 | step6 |
| `saved` | 2026-11-29 14:31:31 | 1 | 50 | step6 |
| `postgres_like` | 2026-11-30 12:40:40 | 1 | 5 | step7 |
| `postgres_fts` | 2026-11-30 12:41:32 | 1 | 50 | step7 |
| `opensearch` | 2026-11-30 15:40:25 | 1 | 50 | step8 |
