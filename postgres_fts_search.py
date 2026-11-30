"""
postgres_fts_search.py - Step 7: PostgreSQL full-text search, for bench.py.

  SELECT id FROM emails_all
  WHERE tsv @@ phraseto_tsquery('simple', 'natural gas')

Postgres's built-in full-text search, using the GIN index (Postgres's
inverted index) on the tsv column. All the real code is in postgres_db.py.

  python postgres_db.py --load --limit 10000     # once, to fill the table
  python bench.py --engine postgres_fts --limit 10000
"""

from postgres_db import DEFAULT_DATA, PostgresSearch, open_engine


def load_engine(path=DEFAULT_DATA, limit=None) -> PostgresSearch:
    """Entry point bench.py calls. For this engine, "load" only means
    connecting to the table that postgres_db.py --load filled earlier."""
    return open_engine("fts", path, limit)
