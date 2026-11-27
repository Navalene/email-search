"""
test_index.py - correctness tests for index_search.py (Step 4).

Uses tiny made-up emails only (no real data), so it's safe to commit.
Run from the project root:  python test_index.py

Two kinds of tests:
  1. Hand-written cases with known answers (case, punctuation, the
     subject/body gap, missing words, repeated words).
  2. Random tests: build lots of small random indexes and check every
     search against a dead-simple reference that just scans the words.
"""

import random

from index_search import InvertedIndex, tokenize


def reference_search(docs, query):
    """Slow but obviously correct: does the query's word sequence appear
    in the subject's words or in the body's words?"""
    q = tokenize(query)
    if not q:
        return []
    result = []
    for doc_id, subject, body in docs:
        for words in (tokenize(subject), tokenize(body)):
            if any(words[i:i + len(q)] == q for i in range(len(words) - len(q) + 1)):
                result.append(doc_id)
                break
    return result


def test_known_cases():
    index = InvertedIndex()
    docs = [
        (1, "Meeting today", "Let's talk natural gas prices. Natural-gas!"),
        (2, "natural", "gas is cheap"),         # subject/body boundary: no phrase match
        (3, "", "meetings meeting MEETING"),
        (5, "Conference call", "conference\ncall at 3pm, the the the"),
        (9, "", ""),                            # empty email
    ]
    for doc in docs:
        index.add(*doc)

    assert len(index) == 5
    assert index.search("meeting") == [1, 3]
    assert index.search("MEETING") == [1, 3]
    assert index.search("meetings") == [3]
    assert index.search("natural gas") == [1]
    assert index.search("Natural   GAS") == [1]
    assert index.search("gas natural") == []
    assert index.search("natural gas natural") == []
    assert index.search("conference call") == [5]
    assert index.search("the the") == [5]
    assert index.search("the the the") == [5]
    assert index.search("the the the the") == []
    assert index.search("zzyzxqv") == []
    assert index.search("") == []
    assert index.search("!!!") == []
    print("known cases: OK")


def test_random(trials=300, seed=1):
    rng = random.Random(seed)
    words = "a b c d e f g".split()  # tiny vocabulary -> lots of repeats and phrase matches
    checked = 0
    for _ in range(trials):
        index = InvertedIndex()
        docs = []
        for doc_id in range(1, rng.randint(2, 40)):
            subject = " ".join(rng.choices(words, k=rng.randint(0, 4)))
            body = " ".join(rng.choices(words, k=rng.randint(0, 30)))
            docs.append((doc_id, subject, body))
            index.add(doc_id, subject, body)
        for _ in range(20):
            query = " ".join(rng.choices(words + ["zz"], k=rng.randint(1, 5)))
            assert index.search(query) == reference_search(docs, query), query
            checked += 1
    print(f"random tests: OK ({checked:,} searches matched the reference)")


if __name__ == "__main__":
    test_known_cases()
    test_random()
    print("all tests passed")
