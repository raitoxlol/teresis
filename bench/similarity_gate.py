"""Rejected similarity-only gate retained as a benchmark control.

This ranks potential evidence. It does not establish entailment, authorize access,
or turn retrieved text into an answer. Existing search methods are unchanged.
"""
from __future__ import annotations

import math
from bisect import bisect_left
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from teresis.mmap_store import Hit, MmapStore

QueryEncoder = Callable[[Sequence[str]], Sequence[Sequence[float]]]


@dataclass(frozen=True)
class EvidenceResult:
    hits: tuple[Hit, ...]
    reason: Literal['candidates', 'insufficient_evidence', 'collection_changed']
    # Upper-tail rank of the strongest eligible similarity among negative maxima.
    # This is not the probability that the document answers the question.
    null_tail: float | None = None


def _encode(encoder: QueryEncoder, texts: Sequence[str]) -> list[list[float]]:
    vectors = [[float(x) for x in vector] for vector in encoder(texts)]
    if len(vectors) != len(texts) or any(
        not all(math.isfinite(x) for x in vector) or not any(vector) for vector in vectors
    ):
        raise ValueError('expected one finite, nonzero query vector per text')
    return vectors


class EvidenceReader:
    """Calibrate against unanswered queries on one snapshot of an append-only store.

    Pass a trusted local query encoder matching the stored passage vectors. Each
    negative should be a distinct, representative query with no relevant record.
    Rebuild after writes. Do not share a store across authorization boundaries.
    """

    def __init__(self, store: MmapStore, *, encode_queries: QueryEncoder,
                 negatives: Sequence[str], alpha: float):
        if not 0 < alpha < 1:
            raise ValueError('alpha must be strictly between zero and one')
        if isinstance(negatives, str):
            raise TypeError('pass a sequence of negative queries, not a string')
        texts = [text.strip() for text in negatives]
        if not all(texts) or len({s.casefold() for s in texts}) != len(texts):
            raise ValueError('negative queries must be nonempty and distinct')
        if 1 / (len(texts) + 1) > alpha:
            raise ValueError('too few negatives for this alpha')
        self._store = store
        self._size = len(store)
        self._encode_queries = encode_queries
        self._alpha = alpha
        maxima = []
        for vector in _encode(encode_queries, texts):
            hits = store.search([vector], k=1)
            if not hits or not math.isfinite(hits[0].score):
                raise ValueError('calibration requires current records with valid vectors')
            maxima.append(hits[0].score)
        if len(store) != self._size:
            raise RuntimeError('collection changed during calibration')
        self._maxima = sorted(maxima)

    def recall(self, query: str, *, k: int = 5) -> EvidenceResult:
        """Keep supported dense candidates in hybrid order, or return no hits."""
        if k < 1:
            raise ValueError('k must be positive')
        if not query.strip():
            return EvidenceResult((), 'insufficient_evidence')
        if len(self._store) != self._size:
            return EvidenceResult((), 'collection_changed')
        vectors = _encode(self._encode_queries, [query])
        dense = self._store.search(vectors, k=k)
        hybrid = self._store.hybrid(query, vectors, k=k)
        # Every v1 revision appends a record. Do not mix different snapshots
        # across these two reads or silently reuse an outdated calibration.
        if len(self._store) != self._size:
            return EvidenceResult((), 'collection_changed')
        n = len(self._maxima)
        tails = {
            hit.id: (1 + n - bisect_left(self._maxima, hit.score)) / (n + 1)
            for hit in dense if math.isfinite(hit.score) and hit.score > 0
        }
        eligible = [hit for hit in hybrid if hit.id in tails]
        best = min((tails[hit.id] for hit in eligible), default=None)
        kept = tuple(hit for hit in eligible if tails[hit.id] <= self._alpha)
        return EvidenceResult(kept, 'candidates' if kept else 'insufficient_evidence', best)
