"""
postgres_like_search.py - Step 7: PostgreSQL ILIKE search, for bench.py.

  SELECT id FROM emails_all
  WHERE subject ILIKE '%meeting%' OR body ILIKE '%meeting%'

A case-insensitive substring match with no index: Postgres reads every
row, like my baseline. All the real code is in postgres_db.py.

  python postgres_db.py --load --limit 10000     # once, to fill the table
  python bench.py --engine postgres_like --limit 10000
"""

from postgres_db import DEFAULT_DATA, PostgresSearch, open_engine


def load_engine(path=DEFAULT_DATA, limit=None) -> PostgresSearch:
    """Entry point bench.py calls. For this engine, "load" only means
    connecting to the table that postgres_db.py --load filled earlier."""
    return open_engine("like", path, limit)
