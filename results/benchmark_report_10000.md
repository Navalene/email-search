# Benchmark results

- **Data:** 10,000 emails from the Enron dataset (deduplicated)
- **Machine:** Apple M1, 8 GB RAM, macOS 27.0.1, Python 3.15.2
- **Queries:** the same 10 queries for every engine (query set v1)
- **Generated:** 2026-11-29 by `report.py` from `benchmark_results.csv`

## Summary

| Engine | How it works | Startup | Peak RAM | Typical query | Faster than baseline |
| --- | --- | ---: | ---: | ---: | ---: |
| `baseline` | Linear scan: substring check on every email | 0.15 s | 51 MB | 11.8 ms | (reference) |
| `index` | Inverted index, built from emails.jsonl at startup | 1.12 s | 72 MB | 0.008 ms | 1,470x |
| `saved` | Inverted index, loaded from a saved file | 0.02 s | 55 MB | 0.007 ms | 1,568x |

Startup = loading the emails (baseline), building the index (`index`) or reading the saved index file (`saved`). Typical query = median of the 10 per-query medians below.

## Time per query (median)

| Query | `baseline` | `index` | `saved` |
| --- | ---: | ---: | ---: |
| meeting | 17.4 ms | 0.009 ms (1,930x) | 0.008 ms (2,171x) |
| enron | 12.0 ms | 0.048 ms (251x) | 0.049 ms (245x) |
| please | 11.5 ms | 0.045 ms (255x) | 0.050 ms (230x) |
| california | 10.7 ms | 0.004 ms (2,670x) | 0.004 ms (2,670x) |
| contract | 12.0 ms | 0.007 ms (1,717x) | 0.007 ms (1,717x) |
| arbitration | 10.7 ms | 0.001 ms (10,725x) | 0.001 ms (10,725x) |
| subpoena | 13.5 ms | 0.001 ms (13,543x) | 0.001 ms (13,543x) |
| "conference call" | 10.9 ms | 0.18 ms (60x) | 0.19 ms (58x) |
| "natural gas" | 12.1 ms | 0.52 ms (23x) | 0.51 ms (24x) |
| zzyzxqv | 10.5 ms | <0.001 ms (>10,542x) | <0.001 ms (>10,542x) |

In brackets: how many times faster than the baseline on that query.

## Hit counts

| Query | `baseline` | `index` | `saved` |
| --- | ---: | ---: | ---: |
| meeting | 759 | 696 | 696 |
| enron | 4,373 | 4,314 | 4,314 |
| please | 4,221 | 4,183 | 4,183 |
| california | 335 | 334 | 334 |
| contract | 768 | 548 | 548 |
| arbitration | 15 | 15 | 15 |
| subpoena | 13 | 8 | 8 |
| "conference call" | 124 | 122 | 122 |
| "natural gas" | 360 | 369 | 369 |
| zzyzxqv | 0 | 0 | 0 |

The baseline is a substring match ("meeting" also finds "meetings"), the index matches whole words, so the baseline finds more hits for common words. For phrases the index can find a few more, because it also matches "natural-gas" or a line break between the two words.

## Cold start: startup + N typical queries

| Engine | 1 query | 100 queries | 10,000 queries | Beats the baseline |
| --- | ---: | ---: | ---: | ---: |
| `baseline` | 0.16 s | 1.32 s | 117.7 s | - |
| `index` | 1.12 s | 1.12 s | 1.20 s | after 83 queries |
| `saved` | 0.02 s | 0.02 s | 0.09 s | from the 1st query |

Estimated as startup + N x typical query time. Building the index costs time up front; this shows how quickly it pays for itself.

## How it was measured

- `bench.py` runs each query as a warm-up first (thrown away), then times each measured run with `time.perf_counter()`, after a `gc.collect()` so a garbage-collection pause never lands inside a run.
- Each query's time is the median of its measured runs. The fast engines get more measured runs, because sub-millisecond times are noisier.
- Each engine is a separate `python bench.py` run on the same machine and the same data, one after another, with other heavy apps closed.

| Engine | Run at | Warm-up runs | Measured runs | Note |
| --- | --- | ---: | ---: | --- |
| `baseline` | 2026-11-29 14:27:02 | 1 | 5 | step6 |
| `index` | 2026-11-29 14:27:52 | 1 | 5 | step6 |
| `saved` | 2026-11-29 14:31:31 | 1 | 50 | step6 |
