"""
opensearch_search.py - Step 8: OpenSearch full-text search, for bench.py.

  POST /emails_all/_search
  {"query": {"bool": {"filter": [ match_phrase on subject OR body ]}}, "size": <all>}

Lucene's inverted index (the library inside OpenSearch), with the same
word rules as my index. All the real code is in opensearch_db.py.

  python opensearch_db.py --reindex --limit 10000   # once, to fill the index
  python bench.py --engine opensearch --limit 10000
"""

from opensearch_db import DEFAULT_DATA, OpenSearchSearch, open_engine


def load_engine(path=DEFAULT_DATA, limit=None) -> OpenSearchSearch:
    """Entry point bench.py calls. For this engine, "load" only means
    connecting to the index that opensearch_db.py --reindex filled earlier."""
    return open_engine(path, limit)
