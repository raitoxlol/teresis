"""Evidence graph: dependency edges written without a model, read at recall time.

Writes add ``memory_edges`` rows (``src`` depends on ``dst``) from an explicit ``meta.derived_from``
or from a cheap lexical test: the new memory repeats the value and subject of an earlier single-valued
fact. Recall uses the graph twice:

* ``propagate`` spreads score from the top hits over two hops of evidence (adjacent turns of the same
  session, shared low-degree entities, dependency edges) with truncated Personalized PageRank;
* ``revise`` lowers a hit whose basis, one or two dependency hops away, is superseded, corrected or
  retracted at the recall time.

SQLite stays authoritative. Edges are derived from stored rows and cascade with them; a store
without the table, a SQLite error or a missed deadline returns the ranking unchanged."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from typing import Any, Callable, Iterable, Sequence

from . import claims as _claims
from . import relations as _relations
from . import text as T

log = logging.getLogger("teresis")

EDGES_DDL = (
    "CREATE TABLE IF NOT EXISTS memory_edges ("
    " src TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,"
    " dst TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,"
    " kind TEXT NOT NULL, weight REAL NOT NULL, created_at REAL NOT NULL,"
    " PRIMARY KEY (src, dst, kind)) WITHOUT ROWID"
)
EDGES_INDEX = "CREATE INDEX IF NOT EXISTS ix_edges_dst ON memory_edges(dst)"
DERIVED, DEPENDS = "derived", "depends"
_SKIP_KINDS = ("episode", "candidate")
_COPULA = re.compile(r"^(?P<subject>.{3,80}?)\s+(?:is|are|was|were|uses|use|runs on|=)\s+(?:now\s+)?"
                     r"(?P<value>[^.;,!?]{1,40})$", re.I)
Query = Callable[[str, Sequence[Any]], list]


def has_edges(q: Query) -> bool:
    return bool(q("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_edges'", []))


def basis_parts(content: str) -> tuple[set[str], set[str]] | None:
    """(subject terms, value terms) of a short single-valued fact, or None."""
    text = (content or "").strip().rstrip(".!")
    if not text or len(text) > 160 or "\n" in text or "?" in text:
        return None
    m = _COPULA.match(text)
    claim = _claims.parse(text)
    value = claim.value if claim is not None else None
    if not value:
        rel = _relations.extract(text)
        value = rel.object if rel is not None else None
    if not value and m:
        value = m["value"]
    vterms = T.term_set(value or "")
    if not vterms or not any(len(t) >= 3 or any(ch.isdigit() for ch in t) for t in vterms):
        return None
    sterms = (T.term_set(m["subject"]) if m else T.term_set(text)) - vterms
    return sterms, vterms


def _can_depend(content: str, terms: set[str]) -> bool:
    # Every basis requires a value and two additional terms. A nonnumeric
    # value also needs a distinct subject term. Numeric bases can lack a subject.
    if len(terms) < 3 or (len(terms) == 3 and not any(ch.isdigit() for t in terms for ch in t)):
        return False
    return not (_claims._CORRECTION_MARK.search(content) or _claims._MOVED_FROM.search(content)
                or _claims._REJECTS.search(content))


def depends_on(basis: str, content: str, terms: set[str] | None = None) -> bool:
    """True when ``content`` restates the value of the fact ``basis`` while saying something more."""
    terms = T.term_set(content) if terms is None else terms
    return _can_depend(content, terms) and _matches_basis(basis, content, terms)


def _matches_basis(basis: str, content: str, terms: set[str]) -> bool:
    parts = basis_parts(basis)
    if parts is None:
        return False
    sterms, vterms = parts
    if not vterms <= terms:
        return False
    numeric = all(any(ch.isdigit() for ch in t) for t in vterms)
    if len(sterms & terms) < (min(2, len(sterms)) if numeric else 1):
        return False  # a bare number is shared by unrelated facts: it needs more of the subject
    if len(terms - sterms - vterms) < 2:
        return False  # a restatement, not a memory that builds on the fact
    own = basis_parts(content)
    if own is not None and own[0] and own[0] == sterms:
        return False  # the same attribute again: a revision, handled by supersession/corrections
    return _claims.relation(basis, content) != "correct"


def link(c: sqlite3.Connection, new_id: str, content: str, scope: str, kind: str, meta: dict,
         now: float, skip: Iterable[str], active: str, active_params: Sequence[Any]) -> list[str]:
    """Inside the write transaction: add the new memory's dependency edges. No model is called."""
    edges: list[tuple[str, str, float]] = []
    skip = set(skip)
    named = meta.get("derived_from") if isinstance(meta, dict) else None
    named = [named] if isinstance(named, str) else [i for i in named or () if isinstance(i, str)]
    if named:
        marks = ",".join("?" * len(named))
        for r in c.execute(f"SELECT id FROM memories WHERE id IN ({marks}) AND scope=? AND id<>?",
                           [*named, scope, new_id]):
            edges.append((r[0], DERIVED, 1.0))
    if kind not in _SKIP_KINDS:
        terms = T.term_set(content)
        # A correction may leave only the new fact in this scope. Avoid ranking
        # its retired versions in FTS, without dropping explicit edges above.
        if _can_depend(content, terms) and (not skip or c.execute(
            "SELECT 1 FROM memories WHERE scope=? AND superseded_by IS NULL"
            " AND deleted_at IS NULL AND id<>? LIMIT 1", [scope, new_id]
        ).fetchone()):
            toks = list(dict.fromkeys(T.tokens(content)))[:12]
            fq = " OR ".join('"' + t.replace('"', '""') + '"' for t in toks)
            try:
                rows = c.execute(
                    "SELECT m.id, m.content FROM memories_fts JOIN memories m ON m.rowid=memories_fts.rowid"
                    " WHERE memories_fts MATCH ? AND m.scope=? AND m.id<>?"
                    f" AND m.kind NOT IN ('episode', 'candidate') AND {active}"
                    " ORDER BY bm25(memories_fts) LIMIT 12", [fq, scope, new_id, *active_params]).fetchall()
            except sqlite3.OperationalError:
                rows = []
            have = {dst for dst, _, _ in edges}
            for r in rows:
                if r[0] not in skip and r[0] not in have and _matches_basis(r[1], content, terms):
                    edges.append((r[0], DEPENDS, 0.8))
    if not edges:
        return []
    c.execute(EDGES_DDL)
    c.execute(EDGES_INDEX)
    c.executemany("INSERT OR IGNORE INTO memory_edges(src, dst, kind, weight, created_at) VALUES (?,?,?,?,?)",
                  [(new_id, dst, k, w, now) for dst, k, w in edges])
    return [dst for dst, _, _ in edges]


def _chunks(ids: Sequence[str], n: int = 400):
    for i in range(0, len(ids), n):
        yield ids[i:i + n]


def _retired_by(rows: Iterable, now: float, q: Query) -> dict[str, str]:
    """basis id -> what retired it at ``now``: the superseding id, the correction id, or 'retracted'."""
    out: dict[str, str] = {}
    fixes: dict[str, str] = {}
    for mid, sup_by, sup_at, del_at, meta in rows:
        if sup_by and (sup_at is None or sup_at <= now):
            out[mid] = sup_by
        elif del_at is not None and del_at <= now:
            out[mid] = "retracted"
        elif meta and "corrected_by" in meta:
            fix = json.loads(meta).get("corrected_by")
            if isinstance(fix, list):
                fix = next((f for f in fix if isinstance(f, str)), None)
            if isinstance(fix, str):
                fixes[mid] = fix
    if fixes:
        live = set()
        for chunk in _chunks(list(set(fixes.values()))):
            live.update(r[0] for r in q(
                f"SELECT id FROM memories WHERE id IN ({','.join('?' * len(chunk))}) AND created_at <= ?"
                " AND (deleted_at IS NULL OR deleted_at > ?)", [*chunk, now, now]))
        out.update((mid, fix) for mid, fix in fixes.items() if fix in live)
    return out


def doubts(q: Query, ids: Sequence[str], now: float, hops: int = 2) -> dict[str, tuple[float, str, int, str]]:
    """id -> (doubt, basis id, hops, retired by) for ids resting on a basis retired at ``now``.

    Doubt is the product of edge weights along the path, halved per extra hop."""
    out: dict[str, tuple[float, str, int, str]] = {}
    frontier: dict[str, list[tuple[str, float]]] = {mid: [(mid, 1.0)] for mid in ids}
    seen = set(ids)
    for hop in range(1, hops + 1):
        if not frontier:
            break
        rows = []
        for chunk in _chunks(list(frontier)):
            rows += q("SELECT e.src, e.dst, e.weight, m.superseded_by, m.superseded_at, m.deleted_at, m.meta"
                      " FROM memory_edges e JOIN memories m ON m.id=e.dst"
                      f" WHERE e.src IN ({','.join('?' * len(chunk))}) AND m.created_at <= ?", [*chunk, now])
        retired = _retired_by({(r[1], r[3], r[4], r[5], r[6]) for r in rows}, now, q)
        nxt: dict[str, list[tuple[str, float]]] = {}
        for src, dst, weight, *_ in rows:
            for origin, path in frontier[src]:
                p = path * float(weight)
                if dst in retired and retired[dst] == origin:
                    continue  # the memory that retired the basis does not doubt itself
                if dst in retired:
                    d = p * 0.5 ** (hop - 1)
                    if d > out.get(origin, (0.0,))[0]:
                        out[origin] = (round(d, 6), dst, hop, retired[dst])
                elif dst not in seen or hop < hops:
                    nxt.setdefault(dst, []).append((origin, p))
        seen.update(nxt)
        frontier = nxt
    return out


def neighbours(q: Query, ids: Sequence[str], where: str, params: Sequence[Any], gap_s: float,
               hub: int, edges: bool) -> dict[str, dict[str, float]]:
    """id -> {readable neighbour id: edge weight} over the three evidence relations."""
    out: dict[str, dict[str, float]] = {mid: {} for mid in ids}
    if not ids:
        return out

    def add(a: str, b: str, wt: float) -> None:
        if a != b and a in out and wt > out[a].get(b, 0.0):
            out[a][b] = wt

    rows = []
    for chunk in _chunks(list(ids)):
        rows += q(f"SELECT id, scope, kind, created_at, rowid,"
                  f" IFNULL(CAST(json_extract(meta, '$.session_id') AS TEXT), '') FROM memories"
                  f" WHERE id IN ({','.join('?' * len(chunk))})", chunk)
    for mid, scope, kind, created, rowid, sid in rows:
        if kind != "episode":
            continue
        for cmp, order, lo, hi in ((">", "ASC", created, created + gap_s), ("<", "DESC", created - gap_s, created)):
            hit = q("SELECT m.id FROM memories m WHERE m.kind='episode' AND m.scope=?"
                    " AND m.created_at BETWEEN ? AND ? AND m.id<>?"
                    f" AND (m.created_at {cmp} ? OR m.rowid {cmp} ?)"
                    " AND IFNULL(CAST(json_extract(m.meta, '$.session_id') AS TEXT), '') = ?"
                    f" AND {where} ORDER BY m.created_at {order}, m.rowid {order} LIMIT 1",
                    [scope, lo, hi, mid, created, rowid, sid, *params])
            if hit:
                add(mid, hit[0][0], 1.0)
    keys: dict[str, list[str]] = {}
    for chunk in _chunks(list(ids)):
        for mid, key in q("SELECT memory_id, entity_key FROM memory_entities"
                          f" WHERE memory_id IN ({','.join('?' * len(chunk))})", chunk):
            keys.setdefault(key, []).append(mid)
    if keys:
        found = list(keys)
        degree = {r[0]: r[1] for r in q(
            f"SELECT entity_key, count(*) FROM memory_entities WHERE entity_key IN ({','.join('?' * len(found))})"
            " GROUP BY entity_key", found)}
        usable = [k for k in found if 2 <= degree.get(k, 0) <= hub]
        if usable:
            linked = q("SELECT me.memory_id, me.entity_key FROM memories m CROSS JOIN memory_entities me"
                       f" ON me.memory_id=m.id WHERE +me.entity_key IN ({','.join('?' * len(usable))})"
                       f" AND {where}", [*usable, *params])
            for other, key in linked:
                wt = 1.0 / (1.0 + degree[key] ** 0.5)
                for mid in keys[key]:
                    add(mid, other, wt)
    if edges:
        for chunk in _chunks(list(ids)):
            marks = ",".join("?" * len(chunk))
            for a, b, wt in q("SELECT e.src, e.dst, e.weight FROM memory_edges e JOIN memories m"
                              f" ON m.id=CASE WHEN e.src IN ({marks}) THEN e.dst ELSE e.src END"
                              f" WHERE (e.src IN ({marks}) OR e.dst IN ({marks})) AND {where}",
                              [*chunk, *chunk, *chunk, *params]):
                add(a, b, float(wt))
                add(b, a, float(wt))
    return out


def propagate(q: Query, seeds: dict[str, float], where: str, params: Sequence[Any], *, strength: float,
              alpha: float = 0.5, n_seeds: int = 20, gap_s: float = 3600.0, hub: int = 24,
              deadline: float | None = None) -> dict[str, float] | None:
    """Two-step truncated Personalized PageRank from the best ``n_seeds`` scores.

    Returns new scores for every touched id (seed score plus ``strength`` x top score x normalised
    propagated mass), or None when nothing propagates or ``deadline`` (perf_counter) passes."""
    top = sorted(seeds.items(), key=lambda kv: -kv[1])[:n_seeds]
    top = [(mid, sc) for mid, sc in top if sc > 0]
    if not top or strength <= 0:
        return None
    edges = has_edges(q)
    total = sum(sc for _, sc in top)
    p = {mid: sc / total for mid, sc in top}
    adj = neighbours(q, list(p), where, params, gap_s, hub, edges)
    if deadline is not None and time.perf_counter() > deadline:
        return None
    step1: dict[str, float] = {}
    for u, mass in p.items():
        out = adj.get(u) or {}
        norm = sum(out.values())
        for v, wt in out.items():
            step1[v] = step1.get(v, 0.0) + mass * wt / norm
    if not step1:
        return None
    frontier = sorted((v for v in step1 if v not in adj), key=lambda v: -step1[v])[:n_seeds]
    adj.update(neighbours(q, frontier, where, params, gap_s, hub, edges))
    if deadline is not None and time.perf_counter() > deadline:
        return None
    step2: dict[str, float] = {}
    for u, mass in step1.items():
        out = adj.get(u) or {}
        norm = sum(out.values())
        for v, wt in out.items():
            step2[v] = step2.get(v, 0.0) + mass * wt / norm
    gained = {v: alpha * (1 - alpha) * step1.get(v, 0.0) + alpha * (1 - alpha) ** 2 * step2.get(v, 0.0)
              for v in set(step1) | set(step2)}
    peak = max(gained.values(), default=0.0)
    if peak <= 0:
        return None
    best = top[0][1]
    return {v: seeds.get(v, 0.0) + strength * best * g / peak for v, g in gained.items()}
