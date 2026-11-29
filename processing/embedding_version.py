"""Read the prevailing embedding_version from an index and refuse a mismatch (place#292).

Kept free of torch so it can be tested; used by phonetics.inference.backfill_embeddings.
"""
from __future__ import annotations


def prevailing_embedding_version(es, index: str) -> tuple[int | None, dict[int, int]]:
    """(version with the most docs, {version: doc_count}) read from the index itself.

    place#292: ``--embedding-version`` is hand-supplied and nothing downstream can
    correct it, so a stale help string once told operators to write v7 into a v8 index.
    Docs with no ``embedding_version`` are not counted. (None, {}) means nothing carries one.
    """
    resp = es.search(index=index, size=0, aggs={"v": {"terms": {"field": "embedding_version",
                                                                  "size": 50}}})
    counts = {int(b["key"]): int(b["doc_count"]) for b in resp["aggregations"]["v"]["buckets"]}
    return (max(counts, key=counts.get) if counts else None), counts


def resolve_embedding_version(requested: int | None, es, index: str,
                              allow_change: bool = False) -> int:
    """The version to stamp, or SystemExit when it disagrees with the index (place#292)."""
    prevailing, counts = prevailing_embedding_version(es, index)
    if requested is None:
        if prevailing is None:
            raise SystemExit(f"[index] {index} has no embedding_version to infer: pass "
                             "--embedding-version and --allow-version-change.")
        print(f"[index] --embedding-version not given: using the index's own, v{prevailing} "
              f"({counts})")
        return prevailing
    if prevailing is not None and requested != prevailing and not allow_change:
        raise SystemExit(f"[index] REFUSED: --embedding-version {requested} but {index} is "
                         f"v{prevailing} ({counts}). Writing it would leave vectors that are "
                         "present, well-shaped and silently wrong under KNN. If this is a "
                         "deliberate migration to a new generation, add --allow-version-change.")
    return requested
