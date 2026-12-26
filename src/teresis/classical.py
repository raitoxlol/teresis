"""Zero-neural classical IR engine: scope-local inverted index, TF-IDF cosine, phrase proximity, and RM3 PRF.

Every structure in this module is built strictly from the caller's visible rows (``base_where``)
and refreshed from the same SQLite snapshot as the query. No cross-scope statistics
or documents ever enter an index, and no neural inference or external dependencies are used.
"""

from __future__ import annotations

import heapq
import math
from collections import Counter, OrderedDict
from functools import lru_cache
from typing import Sequence

from . import text as T
from .ranking import _FRAME_STEMS, _ascii_fts_terms, _idf

_INDEX_MAX_ROWS = 25_000
_GRAM_LIMIT = 192


@lru_cache(maxsize=1)
def _native_columns():
    # Keep small and pure Python installs independent of the optional wheel.
    try:
        from ._mmap_native import _trigram_columns
    except ImportError:
        return None
    return _trigram_columns


def _smooth_idf(total: int, df: int) -> float:
    """Smooth always-positive Lucene IDF strictly over visible rows."""
    return math.log(1.0 + (total - df + 0.5) / (df + 0.5))


@lru_cache(maxsize=256)
def _frequencies(cf: int, tf: int, kf: int) -> tuple[int, int, int, float]:
    # Most postings have (1, 0, 0). Share numeric tuples, never cache text globally.
    return cf, tf, kf, 1.0 + math.log(cf + 0.6 * tf + 1.5 * kf)


_SINGLE = _frequencies(1, 0, 0)


class Document:
    """Per-row parse shared by overlapping visible indexes. Contains no corpus statistics."""

    __slots__ = ("mid", "fields", "dl", "terms", "top", "ascii_lower", "__weakref__")

    def __init__(self, mid, fields, words):
        self.mid, self.fields = mid, fields
        self.dl = len(words[0])
        content = fields[0]
        self.ascii_lower = content.lower() if content.isascii() and "\0" not in content else None
        # With unique words and no other fields, Counter.most_common just
        # preserves word order and all postings have the same frequency.
        if not words[1] and not words[2]:
            unique = set(words[0])
            if len(unique) == self.dl:
                self.terms = dict.fromkeys(unique, _SINGLE)
                self.top = tuple(words[0][:48])
                return
        cs = Counter(words[0])
        ts = Counter(words[1]) if words[1] else {}
        ks = Counter(words[2]) if words[2] else {}
        terms = set(cs)
        terms.update(ts)
        terms.update(ks)
        if ts or ks:
            self.terms = {term: _frequencies(cs.get(term, 0), ts.get(term, 0), ks.get(term, 0)) for term in terms}
        else:
            self.terms = {term: _frequencies(cs[term], 0, 0) for term in terms}
        self.top = tuple(term for term, _ in cs.most_common(48))


def _documents(rows, tokenize, shared_docs):
    """Batch non-ASCII fields in the scratch FTS table, retaining row and field order."""
    pending, texts = [], []
    chars = 0

    def flush():
        tokens = iter(tokenize(texts))
        for row, fields, doc in pending:
            if doc is None:
                words = [_ascii_fts_terms(t) if t.isascii() else next(tokens) for t in fields]
                doc = shared_docs[row["rowid"]] = Document(row["id"], fields, words)
            yield row, doc
        pending.clear()
        texts.clear()

    for row in rows:
        rid, mid = row["rowid"], row["id"]
        fields = (row["content"] or "", row["tags"] or "", row["key"] or "")
        doc = shared_docs.get(rid)
        if doc is None or doc.mid != mid or doc.fields != fields:
            if not fields[1] and not fields[2] and fields[0].isascii():
                words = (_ascii_fts_terms(fields[0]), (), ())
                doc = shared_docs[rid] = Document(mid, fields, words)
            elif all(t.isascii() for t in fields):
                doc = shared_docs[rid] = Document(mid, fields, [_ascii_fts_terms(t) for t in fields])
            else:
                doc = None
                for t in fields:
                    if not t.isascii():
                        texts.append(t)
                        chars += len(t)
        if not pending and doc is not None:
            yield row, doc
            continue
        pending.append((row, fields, doc))
        if len(pending) >= 64 or chars >= 65536:
            yield from flush()
            chars = 0
    if pending:
        yield from flush()


class ScopeIndex:
    """Scope-local postings keyed by stable SQLite rowid."""

    def __init__(self):
        self.docs: dict[int, Document] = {}
        self.postings: dict[str, dict[int, tuple[int, int, int, float]]] = {}
        self.sum_dl = 0
        self.expiries: dict[int, float] = {}
        self._restore_term_order = False
        self.idf_map: dict[str, float] = {}
        self.doc_l2: dict[int, float] = {}
        self._uniform: dict[str, bool] = {}
        self._gram_votes: OrderedDict[str, int] = OrderedDict()
        # Reuse lexical channel scores only. No queries, rendered records, access counts or final ranks.
        self.lexical_scores: OrderedDict[tuple, tuple] = OrderedDict()
        self._ascii = None
        self._native = None
        self.seq = 0
        self.at = None

    @property
    def total(self):
        return len(self.docs)

    @property
    def avgdl(self):
        return self.sum_dl / self.total if self.sum_dl else 1.0

    def update(self, changed, rows, tokenize, shared_docs):
        """Replace only changed visible rows. Posting iteration follows snapshot rowid order."""
        dirty = False
        # New rows in a full build already arrive in rowid order.
        last_rid = max(self.docs, default=0) if changed else 0
        for rid in changed:
            old = self.docs.pop(rid, None)
            if old is not None:
                self.expiries.pop(rid, None)
                self.sum_dl -= old.dl
                for term in old.terms:
                    posting = self.postings[term]
                    if len(posting) > 1 and next(iter(posting)) == rid:
                        self._restore_term_order = True
                    del posting[rid]
                    if not posting:
                        del self.postings[term]
                dirty = True

        for row, doc in _documents(rows, tokenize, shared_docs):
            rid = row["rowid"]
            self.docs[rid] = doc
            if row["expires_at"] is not None:
                self.expiries[rid] = row["expires_at"]
            self.sum_dl += doc.dl
            for term, counts in doc.terms.items():
                posting = self.postings.setdefault(term, {})
                posting[rid] = counts
                if changed and rid < last_rid:
                    self._restore_term_order = True
                    self.postings[term] = dict(sorted(posting.items()))
            dirty = True
        if dirty:
            self.doc_l2.clear()
            self.idf_map.clear()
            self._uniform.clear()
            self._gram_votes.clear()
            self.lexical_scores.clear()
            self._ascii = self._native = None

    def trigram_hits(self, needles, need, limit):
        """One byte per visible ASCII row, one vote per distinct gram.

        At most 24 grams are requested, so adding these packed integers
        cannot carry into an adjacent byte. The rows stay in SQLite order.
        """
        if self._ascii is None:
            self._ascii, self._native = [], []
            for rid in sorted(self.docs):
                doc = self.docs[rid]
                if doc.ascii_lower is None:
                    self._native.append((rid, doc.mid))
                else:
                    self._ascii.append((rid, doc.ascii_lower))
        built = {}
        if len(self._ascii) >= 512 and 4 <= len(needles) <= 24:
            missing = [g for g in needles if g not in self._gram_votes]
            if len(missing) >= 4 and (scan := _native_columns()) is not None:
                built = dict(zip(missing, scan(self._ascii, missing)))
        votes = 0
        for gram in needles:
            column = self._gram_votes.get(gram)
            if column is None:
                bits = built.get(gram)
                if bits is None:
                    bits = bytes([gram in s for _, s in self._ascii])
                column = int.from_bytes(bits, "little")
                self._gram_votes[gram] = column
                if len(self._gram_votes) > _GRAM_LIMIT:
                    self._gram_votes.popitem(last=False)
            else:
                self._gram_votes.move_to_end(gram)
            votes += column
        counts = votes.to_bytes(len(self._ascii), "little")
        hits = []
        for score in range(len(needles), need - 1, -1):
            start = 0
            while (offset := counts.find(score, start)) >= 0:
                rid = self._ascii[offset][0]
                hits.append((-score, rid, self.docs[rid].mid))
                if len(hits) >= limit:
                    return hits, self._native
                start = offset + 1
        return hits, self._native

    def _norms(self, hits):
        if len(self.doc_l2) == self.total or not hits:
            return
        # Match a fresh rowid-ordered build even in the last floating-point bit:
        # sum in the order each term was first encountered in the visible documents.
        if self._restore_term_order:
            ordered = dict.fromkeys(term for rid in sorted(self.docs) for term in self.docs[rid].terms)
            self.postings = {term: self.postings[term] for term in ordered}
            self._restore_term_order = False
        # A captured turn changes IDF even for untouched rows. For selective
        # queries only normalize the rows that contribute to the dot product.
        # Keep the same term order and multiplication grouping as the full pass.
        if len(hits) * 10 < self.total:
            missing = [rid for rid in hits if rid not in self.doc_l2]
            if not missing:
                return
            order = {term: i for i, term in enumerate(self.postings)}
            for rid in missing:
                terms = self.docs[rid].terms
                square = 0.0
                for term in sorted(terms, key=order.__getitem__):
                    sub_tf = terms[term][3]
                    idf = self.smooth_idf(term)
                    square += sub_tf * sub_tf * (idf * idf)
                self.doc_l2[rid] = math.sqrt(square) if square > 0.0 else 1.0
            return
        squares = dict.fromkeys(self.docs, 0.0)
        total = self.total
        for term, posting in self.postings.items():
            idf = self.idf_map[term] = _smooth_idf(total, len(posting))
            idf2 = idf * idf
            for idx, (_, _, _, sub_tf) in posting.items():
                squares[idx] += sub_tf * sub_tf * idf2
        self.doc_l2 = {idx: math.sqrt(s) if s > 0.0 else 1.0 for idx, s in squares.items()}

    def df(self, term: str) -> int:
        plist = self.postings.get(term)
        return len(plist) if plist is not None else 0

    def smooth_idf(self, term: str) -> float:
        value = self.idf_map.get(term)
        if value is None:
            df = self.df(term)
            value = _smooth_idf(self.total, df)
            if df:
                self.idf_map[term] = value
        return value

    def tfidf_cosine(self, query_weights: dict[str, float]) -> dict[int, float]:
        """Scope-local L2-normalized sublinear TF-IDF cosine similarity (zero neural inference)."""
        if not query_weights or self.total < 2:
            return {}
        postings = self.postings
        dots: dict[int, float] = {}
        q_norm_sq = 0.0
        for stem, q_tf_w in query_weights.items():
            plist = postings.get(stem)
            if not plist:
                continue
            idf = self.smooth_idf(stem)
            if idf <= 0.0:
                continue
            qw = q_tf_w * idf
            q_norm_sq += qw * qw
            qw_idf = qw * idf
            if not dots and self._uniform.get(stem):
                dots = dict.fromkeys(plist, qw_idf * _SINGLE[3])
                continue
            for idx, (_cf, _tf, _kf, sub_tf) in plist.items():
                if sub_tf > 0.0:
                    dots[idx] = dots.get(idx, 0.0) + qw_idf * sub_tf
        if not dots or q_norm_sq <= 0.0:
            return {}
        self._norms(dots)
        inv_q = 1.0 / math.sqrt(q_norm_sq)
        doc_l2 = self.doc_l2
        return {idx: (dot * inv_q) / doc_l2[idx] for idx, dot in dots.items()}

    def bm25_score(
        self,
        query_terms: Sequence[tuple[str, tuple[str, ...], float]],
        *,
        k1: float = 1.2,
        b: float = 0.55,
    ) -> dict[int, float]:
        """Scope-local Okapi BM25 across content (1.0), tags (0.6), key (1.5)."""
        scores: dict[int, float] = {}
        docs = self.docs
        avgdl = self.avgdl
        postings = self.postings
        k1_p1 = k1 + 1.0
        one_minus_b = 1.0 - b
        b_over_avg = b / avgdl

        for stem, more, idf in query_terms:
            plist = postings.get(stem)
            if not plist:
                continue
            if not more:
                # A term occurring once per matching document in rows of
                # equal length contributes exactly the same factor to each.
                if len(plist) >= 32:
                    dl = docs[next(iter(plist))].dl
                    uniform = self._uniform.get(stem)
                    if uniform is None:
                        uniform = all(freq is _SINGLE and docs[i].dl == dl for i, freq in plist.items())
                        self._uniform[stem] = uniform
                    if uniform:
                        increment = idf * (k1_p1 / (1 + k1 * (one_minus_b + b_over_avg * dl)))
                        if not scores:
                            scores = dict.fromkeys(plist, increment)
                        else:
                            for idx in plist:
                                scores[idx] = scores.get(idx, 0.0) + increment
                        continue
                for idx, (cf, tf, kf, _) in plist.items():
                    s = 0.0
                    if cf:
                        s += cf * k1_p1 / (cf + k1 * (one_minus_b + b_over_avg * docs[idx].dl))
                    if tf:
                        s += 0.6 * tf * k1_p1 / (tf + k1)
                    if kf:
                        s += 1.5 * kf * k1_p1 / (kf + k1)
                    scores[idx] = scores.get(idx, 0.0) + idf * s
            else:
                other_maps = []
                ok = True
                for m in more:
                    op = postings.get(m)
                    if not op:
                        ok = False
                        break
                    other_maps.append(op)
                if not ok:
                    continue
                for idx, (cf, tf, kf, _) in plist.items():
                    mc, mt, mk = cf, tf, kf
                    for om in other_maps:
                        o = om.get(idx)
                        if o is None:
                            mc = mt = mk = 0
                            break
                        if o[0] < mc:
                            mc = o[0]
                        if o[1] < mt:
                            mt = o[1]
                        if o[2] < mk:
                            mk = o[2]
                    s = 0.0
                    if mc:
                        s += mc * k1_p1 / (mc + k1 * (one_minus_b + b_over_avg * docs[idx].dl))
                    if mt:
                        s += 0.6 * mt * k1_p1 / (mt + k1)
                    if mk:
                        s += 1.5 * mk * k1_p1 / (mk + k1)
                    if s > 0.0:
                        scores[idx] = scores.get(idx, 0.0) + idf * s
        return scores


def phrase_scores(
    raw_query: str,
    candidate_indices: Sequence[int],
    index: ScopeIndex,
) -> dict[int, float]:
    """IDF-weighted adjacent query-bigram proximity over top lexical candidates."""
    toks = T.tokens(raw_query)
    if len(toks) < 2:
        return {}
    stems: list[str] = []
    for t in toks:
        ts = _ascii_fts_terms(t) if t.isascii() else None
        stems.append(ts[0] if ts else T._stem(t))
    bigrams: list[tuple[str, str, float]] = []
    seen_bg: set[tuple[str, str]] = set()
    for a, b in zip(stems, stems[1:]):
        if a != b and (a, b) not in seen_bg:
            seen_bg.add((a, b))
            w = index.smooth_idf(a) + index.smooth_idf(b)
            bigrams.append((a, b, w))
        if len(bigrams) >= 24:
            break
    if not bigrams:
        return {}

    total_bw = sum(w for _, _, w in bigrams) or 1.0
    need_terms = {t for a, b, _ in bigrams for t in (a, b)}
    out: dict[int, float] = {}

    for idx in candidate_indices:
        text = index.docs[idx].fields[0]
        if not text:
            continue
        words = _ascii_fts_terms(text) if text.isascii() else [T._stem(w) for w in T.tokens(text, keep_stopwords=True)]
        pos: dict[str, list[int]] = {}
        for p, w in enumerate(words):
            if w in need_terms:
                pos.setdefault(w, []).append(p)
        if len(pos) < 2:
            continue
        total_p = 0.0
        for a, b, bw in bigrams:
            pa = pos.get(a)
            pb = pos.get(b)
            if not pa or not pb:
                continue
            ia = ib = 0
            best_gap = 12
            while ia < len(pa) and ib < len(pb):
                diff = pb[ib] - pa[ia]
                if diff > 0:
                    gap = diff - 1
                    if gap < best_gap:
                        best_gap = gap
                    ia += 1
                else:
                    gap = -diff
                    if gap < best_gap:
                        best_gap = gap
                    ib += 1
                if best_gap == 0:
                    break
            if best_gap < 12:
                total_p += bw * math.exp(-best_gap / 2.0)
        if total_p > 0.0:
            out[idx] = total_p / total_bw
    return out


def top_rows(scores: dict[int, float], limit: int, *, tie_by_rowid: bool = True) -> list[int]:
    """Highest scores first. RM3 keeps encounter order for tied feedback documents."""
    if not tie_by_rowid and len(scores) > 16 * limit:
        return heapq.nlargest(limit, scores, key=scores.__getitem__)
    # Postings are already in rowid order. TimSort merges their runs cheaply
    # and a stable second sort resolves ties without one tuple per match.
    rows = sorted(scores) if tie_by_rowid else list(scores)
    rows.sort(key=scores.__getitem__, reverse=True)
    return rows[:limit]


def rm3_scores(
    query_stems: set[str],
    bm25_scores: dict[int, float],
    index: ScopeIndex,
    *,
    k_docs: int = 8,
    k_terms: int = 10,
    k1: float = 1.2,
    b: float = 0.55,
) -> dict[int, float]:
    """Scope-local RM3 pseudo-relevance feedback computed strictly over ``index``."""
    if index.total < 20 or len(bm25_scores) < 2:
        return {}
    top_docs = top_rows(bm25_scores, k_docs, tie_by_rowid=False)
    s_max = bm25_scores[top_docs[0]]
    if s_max <= 1e-6:
        return {}
    temp = max(1.0, s_max * 0.25)
    weights_d = [math.exp((bm25_scores[i] - s_max) / temp) for i in top_docs]
    z = sum(weights_d) or 1.0
    probs_d = [w / z for w in weights_d]

    term_mass: dict[str, float] = {}
    stopwords = T.STOPWORDS
    for idx, pd in zip(top_docs, probs_d):
        doc = index.docs[idx]
        inv_dl = 1.0 / max(1, doc.dl)
        for term in doc.top:
            tf_norm = doc.terms[term][0] * inv_dl
            if len(term) < 3 or term in query_stems or term in stopwords or term in _FRAME_STEMS:
                continue
            if term.isdigit():
                continue
            term_mass[term] = term_mass.get(term, 0.0) + pd * tf_norm

    if not term_mass:
        return {}

    scored_terms: list[tuple[float, str]] = []
    total = index.total
    for term, mass in term_mass.items():
        df = index.df(term)
        if df < 2 or df > total * 0.4:
            continue
        idf = _idf(total, df)
        scored_terms.append((idf * mass, term))
    if not scored_terms:
        return {}
    scored_terms.sort(reverse=True)
    exp_terms = [(term, (), w) for w, term in scored_terms[:k_terms]]
    return index.bm25_score(exp_terms, k1=k1, b=b)
