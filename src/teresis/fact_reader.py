"""Opt-in, local single-fact retrieval for an authorized native v1 store."""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .embed import FastEmbedEmbedder
    from .mmap_store import MmapStore


@dataclass(frozen=True)
class FactResult:
    """A candidate citation, not an answer or permission to disclose the record."""

    id: int | None
    reason: Literal['candidate', 'insufficient_evidence', 'collection_changed']


@dataclass(frozen=True)
class FactReview:
    """Only citation_id is a proposed citation. Ranked IDs are unverified leads."""

    ranked_ids: tuple[int, ...]
    citation_id: int | None
    decision: Literal['supported', 'uncertain', 'unsupported', 'collection_changed']
    reason: Literal['winner', 'disagreement', 'alternative_only', 'overlength', 'no_span', 'changed']


class PairTooLong(ValueError):
    """A complete question and passage do not fit the verifier."""


class LocalAnswerability:
    """RoBERTa SQuAD2 span check. Requires trusted local model and tokenizer files."""

    def __init__(self, directory: Path):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self._tokenizer = Tokenizer.from_file(str(directory / 'tokenizer.json'))
        self._tokenizer.no_truncation()
        self._tokenizer.no_padding()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self._session = ort.InferenceSession(str(directory / 'model.onnx'), options,
                                             providers=['CPUExecutionProvider'])

    def supports(self, question: str, passage: str) -> bool:
        try:
            return self.span(question, passage) is not None
        except PairTooLong:
            return False

    def span(self, question: str, passage: str) -> str | None:
        """Extract a literal passage substring for comparison, not an answer."""
        import numpy as np

        if not question.strip() or not passage.strip():
            return None
        pair = self._tokenizer.encode(question, passage)
        # Do not let a clipped passage hide a qualifying or contradictory clause.
        if len(pair.ids) > 512:
            raise PairTooLong('question and passage exceed 512 tokens')
        if pair.ids[0] != self._tokenizer.token_to_id('<s>'):
            return None
        inputs = {'input_ids': np.asarray([pair.ids], dtype=np.int64),
                  'attention_mask': np.asarray([pair.attention_mask], dtype=np.int64)}
        start, end = self._session.run(['start_logits', 'end_logits'], inputs)
        if any(x.shape != (1, len(pair.ids)) or not np.isfinite(x).all() for x in (start, end)):
            raise ValueError('invalid answerability logits')
        left, right = int(start.argmax()), int(end.argmax())
        if (left <= right and pair.sequence_ids[left] == pair.sequence_ids[right] == 1
                and start[0, left] > start[0, 0] and end[0, right] > end[0, 0]
                and pair.offsets[left][0] < pair.offsets[right][1]):
            return passage[pair.offsets[left][0]:pair.offsets[right][1]]
        return None


class FactReader:
    """Experimental single-fact checks. Use one store per authorization boundary.

    `recall` checks the hybrid winner; `review` also checks two alternatives.
    Index documents with the same local passage encoder. No model is loaded
    implicitly. The verifier sees current raw content; it must be trusted. Span
    agreement does not establish truth, source independence or consistency.
    """

    def __init__(self, store: MmapStore, *, encoder: FastEmbedEmbedder, verifier: LocalAnswerability):
        self._store = store
        self._encoder = encoder
        self._verifier = verifier

    def _rank(self, question: str) -> tuple[int, tuple[int, ...]]:
        if not question.strip():
            return 0, ()
        vectors = self._encoder.embed_query([question])
        if len(vectors) != 1 or not any(vectors[0]) or not all(math.isfinite(x) for x in vectors[0]):
            raise ValueError('expected one nonzero finite query vector')
        # v1 records are immutable and revisions append. Fail closed if the
        # collection changed between ranking, fetching and local verification.
        size = len(self._store)
        hits = self._store.hybrid(question, vectors, k=10)
        return size, tuple(hit.id for hit in hits)

    def recall(self, question: str) -> FactResult:
        empty = FactResult(None, 'insufficient_evidence')
        size, ids = self._rank(question)
        if not ids:
            return empty
        node = self._store.get(ids[0])
        if node.superseded_by or node.stale_hops or len(self._store) != size:
            return FactResult(None, 'collection_changed')
        supported = self._verifier.supports(question, node.content)
        if len(self._store) != size:
            return FactResult(None, 'collection_changed')
        if not isinstance(supported, bool):
            raise ValueError('expected a boolean answerability verdict')
        return FactResult(node.id, 'candidate') if supported else empty

    def review(self, question: str) -> FactReview:
        """Preserve hybrid ranking but withhold disputed or lower-only citations.

        A supported result is a model judgment, not proof. Only the first three
        records are checked. Never use ranked_ids as an automatic fallback.
        """
        size, ids = self._rank(question)
        changed = FactReview((), None, 'collection_changed', 'changed')
        if not ids:
            return FactReview((), None, 'unsupported', 'no_span')
        nodes = self._store.get_many(ids[:3])
        if len(self._store) != size or any(n.superseded_by or n.stale_hops for n in nodes):
            return changed
        spans = set()
        winner = False
        overlength = False
        for node in nodes:
            try:
                span = self._verifier.span(question, node.content)
            except PairTooLong:
                overlength = True
                span = None
            if len(self._store) != size:
                return changed
            if span is None:
                continue
            if not isinstance(span, str) or not span.strip() or span not in node.content:
                raise ValueError('expected a literal nonempty passage span')
            spans.add(' '.join(span.split()))
            if node.id == ids[0]:
                winner = True
        if overlength:
            return FactReview(ids, None, 'uncertain', 'overlength')
        if len(spans) > 1:
            return FactReview(ids, None, 'uncertain', 'disagreement')
        if winner:
            return FactReview(ids, ids[0], 'supported', 'winner')
        if spans:
            return FactReview(ids, None, 'uncertain', 'alternative_only')
        return FactReview(ids, None, 'unsupported', 'no_span')
