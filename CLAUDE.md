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
├── .gitignore              # ignores data/, .venv/, __pycache__/, benchmark_results.csv, .DS_Store, .vscode/
├── README.md               # public write-up with results (Step 10)
├── CLAUDE.md               # this file
├── requirements.txt        # psycopg[binary]
├── parse_emails.py         # Step 2: raw maildir -> data/emails.jsonl
├── bench.py                # Step 3: benchmark any engine on the fixed 10 queries
├── baseline_search.py      # Step 3: linear scan
├── index_search.py         # Step 4: inverted index + phrase search
├── saved_search.py         # Step 5: save/load the index (data/index_all.idx)
├── report.py               # Steps 6-9: results tables -> results/benchmark_report_<N>.md
├── postgres_db.py, postgres_like_search.py, postgres_fts_search.py   # Step 7
├── opensearch_db.py, opensearch_search.py                           # Step 8 (naive reindexer)
├── fast_reindex.py         # Step 9: fast reindexer
├── check_readme.py         # Step 10: README tables match the report, links work
├── test_*.py               # tests, made-up data only
├── results/                # committed: reports + reindex_runs.csv
└── data/                   # NEVER committed (maildir, emails.jsonl, saved index)
```

Docker containers: `email-pg` (PostgreSQL 18, port 5433) and `email-os`
(OpenSearch 3.10.1, port 9200). Start with `docker start <name>`. New VS Code
terminals may need `source ~/.zshrc` before `docker` is found.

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

All 10 steps done. Full results: `results/benchmark_report_255499.md`.

- [x] Step 1: Project setup
- [x] Step 2: Parse the emails: 517,401 raw files -> 255,499 unique (~134 s)
- [x] Step 3: Baseline search: 230 ms typical query
- [x] Step 4: Inverted index: 0.30 ms (772x), 22.3 s build
- [x] Step 5: Save/load the index: 0.44 s load, 0.29 ms (803x)
- [x] Step 6: Benchmark report (`report.py`)
- [x] Step 7: PostgreSQL: `ILIKE` 1,479 ms (6.4x slower), full-text 23.9 ms (9.6x)
- [x] Step 8: OpenSearch 19.5 ms (12x), naive reindex 286.9 s
- [x] Step 9: Fast reindex 16.8 s with 4 workers (17x), 39.8 s with 1 (7.2x)
- [x] Step 10: README write-up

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
