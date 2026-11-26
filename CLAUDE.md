# Email Search Engine (from scratch)

Portfolio project: a full-text search engine built from scratch in Python,
benchmarked against PostgreSQL and OpenSearch on real emails from the public
Enron dataset. Goal: real before/after benchmark numbers for a resume and a
public GitHub write-up.

## How to work with me

- I'm a CS student (Python is my strong suit). I'm new to the terminal/Linux
  command line, Docker, and networking, so explain those in plain words.
- Go one step at a time and **confirm with me before moving to the next step**.
- Give me **whole files** to paste, not partial snippets or line-by-line edits.
- **Don't edit, create, or delete files on my computer without asking first.**
  I prefer to apply code changes myself.
- Give terminal commands **one per code block** so I can paste one line at a
  time (multi-line pastes have merged commands before).
- Give direct recommendations instead of open-ended lists of options.
- Test code before giving it to me when possible.

## Environment

- Mac (M1), VS Code, zsh
- Python 3.15.2 in a virtual environment at `.venv/`
  (created with `python3.15 -m venv .venv`; the Mac's built-in python3 is 3.9.6)
- Start of every session, from the project folder:
  `source .venv/bin/activate` (prompt should show `(.venv)`)
- Always run scripts from the project root: `~/Desktop/Coding_Projects/email-search`
- Git: branch `main`, not yet pushed to GitHub (GitHub username: navalene)

## Project layout

```
email-search/
├── .gitignore         # ignores data/, .venv/, __pycache__/, benchmark_results.csv, .DS_Store, .vscode/
├── README.md          # public description + how to get the data
├── CLAUDE.md          # this file
├── parse_emails.py    # Step 2: raw maildir -> data/emails.jsonl
└── data/              # NEVER committed
    ├── maildir/                       # unpacked Enron emails (~150 employee folders)
    ├── enron_mail_20150507.tar.gz     # original download (optional to keep)
    └── emails.jsonl                   # clean parsed emails, one JSON object per line
```

## Data rules

- Source: Enron Email Dataset, CMU: https://www.cs.cmu.edu/~enron/
  (file: `enron_mail_20150507.tar.gz`)
- These are real people's emails. Never commit anything in `data/`, and never
  show email contents in screenshots or the write-up. Show counts and timings only.
- `emails.jsonl` fields: `message_id`, `owner`, `folder`, `date` (ISO or null),
  `from`, `to`, `cc`, `subject`, `body`, `id` (1, 2, 3, ...)
- Dedupe uses a SHA-1 content fingerprint (date, from, to, cc, subject, body),
  because Enron gives every copy of an email its own Message-ID.

## Progress

- [x] **Step 1: Project setup.** Folder, venv, .gitignore, README, git, data unpacked
- [x] **Step 2: Parse the emails.** `parse_emails.py`, committed
  - 517,401 raw files → **255,499 unique emails**
  - 261,902 duplicates removed, 0 parse failures
  - Output: `data/emails.jsonl`, 593 MB
  - Full parse time: ~134 s (~3,900 files/sec)
- [ ] **Step 3: Baseline search** ← NEXT
- [ ] Step 4: Inverted index from scratch
- [ ] Step 5: Save/load index to disk, time the build
- [ ] Step 6: Benchmark my engine vs the baseline
- [ ] Step 7: PostgreSQL in Docker (`LIKE` vs built-in full-text search)
- [ ] Step 8: OpenSearch in Docker + naive reindexer
- [ ] Step 9: Optimize the reindexer (bulk API, keyset pagination, parallel
      workers, checkpointing, alias swap)
- [ ] Step 10: README write-up with results tables, push to GitHub

## Step 3 plan (next)

Two files:

1. `bench.py`: reusable benchmark tool
   - fixed list of ~10 queries (common words like "meeting", rare words like
     "arbitration", a couple of two-word phrases), the same for every engine
   - warm-up runs (thrown away), then measured runs
   - reports median and p95 per query, plus hit counts
   - appends results + machine info to `benchmark_results.csv`
2. `baseline_search.py`: the slow linear scan
   - loads `data/emails.jsonl` into memory (time the load)
   - lowercase substring match on subject + body for every email
   - run via `bench.py`: test with `--limit 10000` first, then the full set
   - use fewer measured runs (~5) because each search scans everything
   - watch RAM; if the Mac struggles, benchmark a fixed subset and say so in the README

Commit message: `Add baseline linear-scan search and benchmark tool`

## Benchmark rules (for real, repeatable numbers)

- Same data, same machine, same query list for every engine
- Warm up first; report median and p95 from many runs, not one
- Save results to CSV automatically; never copy numbers by hand
- Record machine specs (M1, RAM) next to results
- Close heavy apps while benchmarking

## Lessons learned so far

- VS Code "New File" creates the file inside whichever folder is selected.
  Click empty space in the sidebar first so files land in the project root, not `.venv/`.
- If an editor tab's path starts with `.venv >`, it's pointing at the wrong file.
  Close it and reopen from the sidebar.
- Always `git add <file>` before `git commit`.
- Check `git status` before committing to make sure nothing from `data/` shows up.
