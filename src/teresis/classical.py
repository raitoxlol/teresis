"""Zero-neural classical IR engine: scope-local inverted index, TF-IDF cosine, phrase proximity, and RM3 PRF.

Every structure in this module is built strictly from the caller's visible rows (``base_where``)
and cached by the same SQLite write-generation key as ``_visible_stats``. No cross-scope statistics
or documents ever enter an index, and no neural inference or external dependencies are used.
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Any, Callable, Sequence

from . import text as T
from .ranking import _FRAME_STEMS, _ascii_fts_terms, _idf

_INDEX_MAX_ROWS = 25_000


def _smooth_idf(total: int, df: int) -> float:
    """Smooth always-positive Lucene IDF strictly over visible rows."""
    return math.log(1.0 + (total - df + 0.5) / (df + 0.5))


class ScopeIndex:
    """Strictly scope-local in-memory posting index for a single visible snapshot."""

    __slots__ = (
        "total",
        "avgdl",
        "mids",
        "rowids",
        "dls",
        "contents",
        "postings",
        "idf_map",
        "doc_top_terms",
        "doc_l2",
    )

    def __init__(self, rows: Sequence[Any], tokenize: Callable[[Sequence[str]], list[list[str]]]) -> None:
        n = len(rows)
        self.total = n
        self.mids: list[str] = [""] * n
        self.rowids: list[int] = [0] * n
        self.dls: list[int] = [0] * n
        self.contents: list[str] = [""] * n
        # term -> list of (doc_idx, cf, tf, kf, sublinear_eff_tf)
        self.postings: dict[str, list[tuple[int, int, int, int, float]]] = {}
        self.idf_map: dict[str, float] = {}
        self.doc_top_terms: list[tuple[tuple[str, float], ...]] = [() for _ in range(n)]
        self.doc_l2: list[float] = [1.0] * n

        non_ascii_texts: list[str] = []
        non_ascii_slots: list[tuple[int, int]] = []
        parsed: dict[tuple[int, int], list[str]] = {}

        for i, r in enumerate(rows):
            self.mids[i] = r["id"]
            self.rowids[i] = r["rowid"]
            c = r["content"] or ""
            tg = r["tags"] or ""
            k = r["key"] or ""
            self.contents[i] = c
            for fidx, txt in enumerate((c, tg, k)):
                if not txt:
                    parsed[(i, fidx)] = []
                elif txt.isascii():
                    parsed[(i, fidx)] = _ascii_fts_terms(txt)
                else:
                    non_ascii_slots.append((i, fidx))
                    non_ascii_texts.append(txt)

        if non_ascii_texts:
            for slot, wlist in zip(non_ascii_slots, tokenize(non_ascii_texts)):
                parsed[slot] = wlist

        dl_sum = 0
        postings = self.postings
        log = math.log
        for i in range(n):
            c_words = parsed[(i, 0)]
            t_words = parsed[(i, 1)]
            k_words = parsed[(i, 2)]
            dl = len(c_words)
            self.dls[i] = dl
            dl_sum += dl
            c_cnt = Counter(c_words)
            t_cnt = Counter(t_words) if t_words else None
            k_cnt = Counter(k_words) if k_words else None
            if c_cnt:
                inv_dl = 1.0 / max(1, dl)
                self.doc_top_terms[i] = tuple((term, tf * inv_dl) for term, tf in c_cnt.most_common(48))
            all_terms = set(c_cnt)
            if t_cnt:
                all_terms.update(t_cnt)
            if k_cnt:
                all_terms.update(k_cnt)
            for term in all_terms:
                cf = c_cnt.get(term, 0)
                tf = t_cnt.get(term, 0) if t_cnt else 0
                kf = k_cnt.get(term, 0) if k_cnt else 0
                eff = cf + 0.6 * tf + 1.5 * kf
                sub_tf = (1.0 + log(eff)) if eff > 0.0 else 0.0
                plist = postings.get(term)
                if plist is None:
                    postings[term] = [(i, cf, tf, kf, sub_tf)]
                else:
                    plist.append((i, cf, tf, kf, sub_tf))

        self.avgdl = (dl_sum / n) if n and dl_sum > 0 else 1.0
        l2_sq = [0.0] * n
        idf_map = self.idf_map
        for term, plist in postings.items():
            idf = _smooth_idf(n, len(plist))
            idf_map[term] = idf
            if idf <= 0.0:
                continue
            idf2 = idf * idf
            for idx, _cf, _tf, _kf, sub_tf in plist:
                if sub_tf > 0.0:
                    l2_sq[idx] += sub_tf * sub_tf * idf2
        self.doc_l2 = [math.sqrt(v) if v > 0.0 else 1.0 for v in l2_sq]

    def df(self, term: str) -> int:
        plist = self.postings.get(term)
        return len(plist) if plist is not None else 0

    def smooth_idf(self, term: str) -> float:
        return self.idf_map.get(term) or _smooth_idf(self.total, self.df(term))

    def tfidf_cosine(self, query_weights: dict[str, float]) -> dict[int, float]:
        """Scope-local L2-normalized sublinear TF-IDF cosine similarity (zero neural inference)."""
        if not query_weights or self.total < 2:
            return {}
        postings = self.postings
        idf_map = self.idf_map
        dots: dict[int, float] = {}
        q_norm_sq = 0.0
        for stem, q_tf_w in query_weights.items():
            plist = postings.get(stem)
            if not plist:
                continue
            idf = idf_map[stem]
            if idf <= 0.0:
                continue
            qw = q_tf_w * idf
            q_norm_sq += qw * qw
            qw_idf = qw * idf
            for idx, _cf, _tf, _kf, sub_tf in plist:
                if sub_tf > 0.0:
                    dots[idx] = dots.get(idx, 0.0) + qw_idf * sub_tf
        if not dots or q_norm_sq <= 0.0:
            return {}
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
        dls = self.dls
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
                for idx, cf, tf, kf, _ in plist:
                    s = 0.0
                    if cf:
                        s += cf * k1_p1 / (cf + k1 * (one_minus_b + b_over_avg * dls[idx]))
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
                    other_maps.append({idx: (cf, tf, kf) for idx, cf, tf, kf, _ in op})
                if not ok:
                    continue
                for idx, cf, tf, kf, _ in plist:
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
                        s += mc * k1_p1 / (mc + k1 * (one_minus_b + b_over_avg * dls[idx]))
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
        text = index.contents[idx]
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
    top_docs = sorted(bm25_scores.items(), key=lambda kv: -kv[1])[:k_docs]
    s_max = top_docs[0][1]
    if s_max <= 1e-6:
        return {}
    temp = max(1.0, s_max * 0.25)
    weights_d = [math.exp((s - s_max) / temp) for _, s in top_docs]
    z = sum(weights_d) or 1.0
    probs_d = [w / z for w in weights_d]

    term_mass: dict[str, float] = {}
    stopwords = T.STOPWORDS
    for (idx, _), pd in zip(top_docs, probs_d):
        for term, tf_norm in index.doc_top_terms[idx]:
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
