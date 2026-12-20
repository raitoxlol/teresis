"""Experimental paired question/passage gate; see evidence_protocol.md."""
from __future__ import annotations

import math
from bisect import bisect_left
from dataclasses import dataclass

from similarity_gate import _encode


@dataclass(frozen=True)
class RankedEvidence:
    ranked: tuple[int, ...]
    selected: tuple[int, ...]
    null_tail: float | None


class CrossGate:
    def __init__(self, store, encode_queries, rerank, negatives, *, alpha, k):
        self.store = store
        self.size = len(store)
        self.encode = encode_queries
        self.rerank = rerank
        self.k = k
        self.alpha = alpha
        self.maxima = sorted(max(score for _, score in self._rank(q)) for q in negatives)

    def _rank(self, query):
        vector = _encode(self.encode, [query])
        hits = self.store.hybrid(query, vector, k=self.k)
        nodes = self.store.get_many([hit.id for hit in hits])
        if len(self.store) != self.size or any(node.stale_hops or node.superseded_by for node in nodes):
            raise RuntimeError('collection changed')
        scores = self.rerank(query, [node.content for node in nodes])
        if len(self.store) != self.size or not all(math.isfinite(s) for s in scores):
            raise RuntimeError('collection changed or invalid scores')
        return sorted(zip((n.id for n in nodes), scores, strict=True), key=lambda x: -x[1])

    def recall(self, query):
        pairs = self._rank(query)
        n = len(self.maxima)
        tails = [(1 + n - bisect_left(self.maxima, score)) / (n + 1) for _, score in pairs]
        return RankedEvidence(tuple(i for i, _ in pairs),
                              tuple(i for (i, _), p in zip(pairs, tails) if p <= self.alpha),
                              min(tails, default=None))
