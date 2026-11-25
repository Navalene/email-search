# Email Search Engine (from scratch)

A full-text search engine built from scratch in Python, benchmarked against
PostgreSQL and OpenSearch on ~500k real emails from the public Enron dataset.

## Status
Work in progress.

## Data
This project uses the Enron Email Dataset from Carnegie Mellon University:
https://www.cs.cmu.edu/~enron/

The data is NOT included in this repo. To reproduce:
1. Download `enron_mail_20150507.tar.gz` from the link above.
2. Place it in the `data/` folder.
3. Unpack it so you have `data/maildir/`.