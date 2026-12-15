"""Recall ranking: tuning weights, the scratch index tokenizer, word weights and the term cache."""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
from collections import Counter, OrderedDict
from contextlib import closing, contextmanager
from dataclasses import dataclass
from typing import Any, Sequence

from .schema import _PORTER_TOKENIZER
from . import text as T
from .strength import prior as strength_prior

# A question that asks for a time or date, and text that states one.
_ASKS_TIME = re.compile(r"(?:^|[.?!]\s*)(?:when|what time|what day|which day|how early|how late)\b", re.I)
_STATES_TIME = re.compile(
    r"\b\d{1,2}[:.]\d{2}\b|\b\d{1,2}\s?(?:am|pm)\b|\b(?:mon|tues|wednes|thurs|fri|satur|sun)days?\b"
    r"|\b(?:noon|midnight|morning|evening|tonight|tomorrow)\b|\b\d{4}-\d{2}-\d{2}\b"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b", re.I)

# The text ends with a question, ignoring a trailing bracketed note such as an image caption.
_ENDS_WITH_QUESTION = re.compile(r"\?[\s\"'\u201d)]*(?:\[[^\]]*\]\s*)?$")

# Bounds of the per-process recall caches.
_TERMS_MAX_ROWS = 32_768
_TERMS_MAX_CHARS = 32 << 20
_TERMS_MAX_TERMS = 2_000_000
_STATS_MAX = 64
_STATS_MAX_DF = 16_384
_INDEX_TERMS_MAX = 16_384
_INDEX_TERM_MAX_CHARS = 128
# Visible rows from which document counts say how common a word really is (see ``_idf``).
_ROBERTSON_MIN_ROWS = 100

# FTS5 treats ASCII punctuation (including underscores) as word boundaries.
_ASCII_TOKENS = bytes(i if i < 128 and chr(i).isalnum() else ord(" ") for i in range(256)).lower()


def _ascii_fts_terms(text: str) -> list[str]:
    """Exact match for SQLite FTS5 ``porter unicode61`` on pure ASCII text, without scratch SQL."""
    if not text:
        return []
    # No Porter suffix ends in a digit. Share short tokens like dates across rows,
    # but keep long, mostly unique identifiers out of the word cache.
    stem = T.porter_stem
    words = text.encode("ascii").translate(_ASCII_TOKENS).decode("ascii").split()
    return [w if len(w) > 4 and w[-1].isdigit() else stem(w) for w in words]

# Conversational query-framing stems (Porter-stemmed) that frequently appear in questions
# ("what activities did X participate in recently?") without carrying technical or topic identity;
# attenuated when content words are also present so rare meta-words do not drown real topics.
_FRAME_STEMS = frozenset({
    "recent", "late", "mention", "talk", "said", "told", "say", "tell", "ask",
    "happen", "wai", "activ", "particip", "partak", "thing", "exampl",
})
_COMPOUND_QUERY = re.compile(r"\b(?:and|or|both|between|compare|versus)\b", re.I)


def _cover_query_terms(query, ranked, explain):
    """Promote complementary lexical evidence within a bounded first-stage pool."""
    if len(ranked) < 2 or not _COMPOUND_QUERY.search(query):
        return ranked
    terms = {T.porter_stem(T.fold_diacritics(t)) for t in T.tokens(query)} - _FRAME_STEMS
    if len(terms) < 3:
        return ranked
    head = ranked[:20]
    matches = [
        terms.intersection(_ascii_fts_terms(m.content)) if m.content.isascii() else
        terms.intersection(T.porter_stem(T.fold_diacritics(t)) for t in T.tokens(m.content))
        for m in head
    ]
    counts = Counter(t for hits in matches for t in hits)
    weights = {t: len(head) - n for t, n in sorted(counts.items()) if n < len(head)}
    if len(weights) < 2:
        return ranked
    scale = 0.75 / sum(weights.values())
    uncovered = weights.keys() - matches[0]
    out = head[:1]
    left = list(range(1, len(head)))
    top = head[0].score or 0.0

    def bonus(i):
        return scale * sum(weights[t] for t in matches[i] & uncovered)

    while uncovered and left and len(out) < 10:
        best = max(left, key=lambda i: (head[i].score or 0.0) * (1 + bonus(i)))
        gain = bonus(best)
        mem = head[best]
        if gain:
            mem.score = min(top, round((mem.score or 0.0) * (1 + gain), 6))
            if explain and mem.why is not None:
                mem.why["query_coverage"] = round(gain, 4)
        left.remove(best)
        out.append(mem)
        uncovered -= matches[best]
    out.extend(head[i] for i in left)
    out.sort(key=lambda m: m.score or 0.0, reverse=True)
    return out + ranked[len(head):]


@contextmanager
def _index_tokenizer():
    """Tokenize query terms and visible row fields exactly as the index does, off disk."""
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute(f"CREATE VIRTUAL TABLE q USING fts5(text, {_PORTER_TOKENIZER})")
        db.execute("CREATE VIRTUAL TABLE vocab USING fts5vocab(q, instance)")
        db.commit()

        def tokenize(texts: Sequence[str]) -> list[list[str]]:
            tokens: list[list[str]] = [[] for _ in texts]
            db.executemany("INSERT INTO q(rowid,text) VALUES (?,?)",
                           ((i, t) for i, t in enumerate(texts, 1) if t))
            for doc, word in db.execute("SELECT doc, term FROM vocab ORDER BY doc, offset"):
                tokens[doc - 1].append(word)
            db.rollback()  # each batch starts with an empty index
            return tokens

        yield tokenize


class _LazyIndexTokenizer:
    """Create the scratch FTS index only when a scan actually has uncached text."""

    def __init__(self) -> None:
        self._cm = None
        self._fn = None

    def __call__(self, texts: Sequence[str]) -> list[list[str]]:
        if self._fn is None:
            self._cm = _index_tokenizer()
            self._fn = self._cm.__enter__()
        return self._fn(texts)

    def close(self) -> None:
        if self._cm is not None:
            self._cm.__exit__(None, None, None)
            self._cm = self._fn = None


def _idf(total: int, df: int) -> float:
    """Always-positive weight of a word held by ``df`` of the ``total`` visible rows."""
    if total < _ROBERTSON_MIN_ROWS:
        # In a handful of rows that all say "billing service", those words still carry the question:
        # a flat weight that stays well above zero.
        return math.log(1 + (total + 1) / (df + 0.5))
    # Robertson: a word in half the rows or more says almost nothing, so it cannot drown a rare one.
    return max(0.01, math.log(max(1e-6, (total - df + 0.5) / (df + 0.5))))


class _TermCache:
    """LRU of stemmed word counts per (content, tags, key), so repeated queries do not split and
    stem every candidate again. Keyed by a digest; bounded by rows, source characters and terms.
    One scan never evicts its own rows: a corpus over the bounds keeps the part that fits, where
    plain LRU would miss on every row of every query."""

    def __init__(self) -> None:
        # digest -> [scan that last used it, field counts, source characters, terms]
        self._rows: OrderedDict[bytes, list[Any]] = OrderedDict()
        self._chars = self._terms = self._scan = 0

    def clear(self) -> None:
        self._rows.clear()
        self._chars = self._terms = 0

    def scan(self, rows: list[sqlite3.Row], tokenize):
        """Yield field counts in row order; batch cold fields in the scratch index."""
        self._scan += 1
        for start in range(0, len(rows), 32):
            order, ready, cold = [], {}, {}
            for r in rows[start:start + 32]:
                content, tags, key = r["content"] or "", r["tags"] or "", r["key"] or ""
                raw = f"{len(content)}:{len(tags)}:{content}{tags}{key}"
                digest = hashlib.blake2b(raw.encode("utf-8", "surrogatepass"), digest_size=16).digest()
                order.append(digest)
                if (hit := self._rows.get(digest)) is not None:
                    hit[0] = self._scan
                    self._rows.move_to_end(digest)
                    ready[digest] = hit[1]
                else:
                    cold[digest] = (content, tags, key)
            if cold:
                non_ascii_texts = []
                non_ascii_slots = []
                field_words: dict[tuple[bytes, int], list[str]] = {}
                for digest, fields in cold.items():
                    for idx, text in enumerate(fields):
                        if text.isascii():
                            field_words[(digest, idx)] = _ascii_fts_terms(text)
                        else:
                            non_ascii_slots.append((digest, idx))
                            non_ascii_texts.append(text)
                if non_ascii_texts:
                    for slot, wlist in zip(non_ascii_slots, tokenize(non_ascii_texts)):
                        field_words[slot] = wlist
                for digest, fields in cold.items():
                    counts = tuple(Counter(field_words[(digest, idx)]) for idx in range(len(fields)))
                    ready[digest] = (counts, sum(counts[0].values()))
                    self._cache(digest, ready[digest], sum(map(len, fields)), sum(map(len, counts)))
            yield from (ready[d] for d in order)

    def _cache(self, digest, out, chars, terms) -> None:
        if chars > _TERMS_MAX_CHARS or terms > _TERMS_MAX_TERMS:
            return
        while (len(self._rows) >= _TERMS_MAX_ROWS or self._chars + chars > _TERMS_MAX_CHARS
               or self._terms + terms > _TERMS_MAX_TERMS):
            oldest = next(iter(self._rows))
            if self._rows[oldest][0] == self._scan:
                return
            _, _, old_chars, old_terms = self._rows.pop(oldest)
            self._chars -= old_chars
            self._terms -= old_terms
        self._rows[digest] = [self._scan, out, chars, terms]
        self._chars += chars
        self._terms += terms


@dataclass
class Weights:
    """Retrieval tuning. Defaults tuned on LongMemEval dev (n=80) and teresis.bench."""

    fts: float = 1.0
    trigram: float = 0.35
    vector: float = 2.0
    candidates: int = 60
    half_life_days: float = 30.0
    recency: float = 0.15  # max share of the score that recency can remove
    temporal: float = 0.25  # boost for memories inside a date/time window named in the query
    answer_type: float = 0.08  # boost for memories stating a time/date when the query asks "when"
    importance: float = 0.2  # importance scales score within [1 - w/2, 1 + w/2]
    access: float = 0.02
    pinned_boost: float = 1.05
    min_trigram_overlap: float = 0.5
    min_cosine: float = 0.0
    sub_query: float = 0.95  # scale for compound sub-query hits relative to the full query
    rerank: float = 0.65  # blend weight for optional cross-encoder reranker (0..1)
    rerank_pool: int = 25  # top first-stage candidates passed to optional reranker
    mmr: float = 0.0  # diversity penalty (0 = off): demotes near-copies of already-picked results
    entity_hop: float = 0.2  # scale for one entity-hop neighbours (0 = off)
    entity_min_mentions: int = 2  # inferred entity must appear in this many memories to be traversed
    neighbor: float = 0.8  # scale for the turns just before/after a matching episode (0 = off)
    neighbor_gap_s: float = 3600.0  # a neighbour turn must be this close in time (and in the same session)
    dup_jaccard: float = 0.9
    refine_containment: float = 0.9
