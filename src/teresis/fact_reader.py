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
        import numpy as np

        if not question.strip() or not passage.strip():
            return False
        pair = self._tokenizer.encode(question, passage)
        # Do not let a clipped passage hide a qualifying or contradictory clause.
        if len(pair.ids) > 512 or pair.ids[0] != self._tokenizer.token_to_id('<s>'):
            return False
        inputs = {'input_ids': np.asarray([pair.ids], dtype=np.int64),
                  'attention_mask': np.asarray([pair.attention_mask], dtype=np.int64)}
        start, end = self._session.run(['start_logits', 'end_logits'], inputs)
        if any(x.shape != (1, len(pair.ids)) or not np.isfinite(x).all() for x in (start, end)):
            raise ValueError('invalid answerability logits')
        left, right = int(start.argmax()), int(end.argmax())
        return (left <= right and pair.sequence_ids[left] == pair.sequence_ids[right] == 1
                and start[0, left] > start[0, 0] and end[0, right] > end[0, 0]
                and pair.offsets[left][0] < pair.offsets[right][1])


class FactReader:
    """Experimental: check only the hybrid winner. Use one store per authorization boundary.

    Index documents with the same local passage encoder. No model is loaded
    implicitly. The verifier sees current raw content; it must be trusted. This
    cannot verify compound questions, contradictions or source credibility.
    """

    def __init__(self, store: MmapStore, *, encoder: FastEmbedEmbedder, verifier: LocalAnswerability):
        self._store = store
        self._encoder = encoder
        self._verifier = verifier

    def recall(self, question: str) -> FactResult:
        empty = FactResult(None, 'insufficient_evidence')
        if not question.strip():
            return empty
        vectors = self._encoder.embed_query([question])
        if len(vectors) != 1 or not any(vectors[0]) or not all(math.isfinite(x) for x in vectors[0]):
            raise ValueError('expected one nonzero finite query vector')
        # v1 records are immutable and revisions append. Fail closed if the
        # collection changed between ranking, fetching and local verification.
        size = len(self._store)
        hits = self._store.hybrid(question, vectors, k=10)
        if not hits:
            return empty
        node = self._store.get(hits[0].id)
        if node.superseded_by or node.stale_hops or len(self._store) != size:
            return FactResult(None, 'collection_changed')
        supported = self._verifier.supports(question, node.content)
        if len(self._store) != size:
            return FactResult(None, 'collection_changed')
        if not isinstance(supported, bool):
            raise ValueError('expected a boolean answerability verdict')
        return FactResult(node.id, 'candidate') if supported else empty
