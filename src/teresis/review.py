"""Candidate quarantine: list, promote, reject, corroborate.

Auto-extracted claims are stored as kind ``candidate``. They are searchable by tool recall
and invisible to prefetch until promoted:

1. the user stated it in a human turn with a strong marker (done at capture time),
2. the same claim is seen in 2+ distinct sessions on 2+ distinct days, or
3. someone promotes it with ``teresis review promote``.

Unpromoted candidates expire (default 14 days) because they carry an ``expires_at``.
"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Iterable, Iterator

from . import provenance as P
from .store import DAY, Memory, MemoryStore
from .text import containment, polarity, same_order, term_seq, term_set

MIN_SESSIONS = 2
MIN_DAYS = 2


def day_of(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def numbered_terms(terms: Iterable[str]) -> frozenset[str]:
    """The versions, ports and other numbered terms two identical claims must share."""
    return frozenset(t for t in terms if any(ch.isdigit() for ch in t))


def claim_relation(a: str, b: str, *, min_overlap: float) -> str | None:
    """How claim ``a`` relates to claim ``b``.

    ``"same"``: the same statement in different words, with the same polarity and numbers.
    ``"renumbered"``: the same statement with different numbers (a changed port or version).
    ``None``: a different statement, including the same words with opposite polarity.
    ``min_overlap`` is the share of the non-numeric terms the two must have in common.
    """
    ta, tb = term_set(a), term_set(b)
    na, nb = numbered_terms(ta), numbered_terms(tb)
    if containment(ta - na, tb - nb) < min_overlap:
        return None
    if polarity(a) != polarity(b):
        return None
    if na == nb:
        return "same"
    return "renumbered" if na and nb else None


def same_claim(a: str, b: str) -> bool:
    """Same statement in different words, same polarity, same numbers."""
    sa, sb = a.removeprefix("User: "), b.removeprefix("User: ")
    ta, tb = term_set(sa), term_set(sb)
    if len(ta) < 2 or len(tb) < 2:
        return a.strip().casefold() == b.strip().casefold()
    if abs(len(ta) - len(tb)) > max(2, len(ta) // 3):
        return False
    return claim_relation(sa, sb, min_overlap=0.85) == "same"


def is_active(rec: dict[str, Any], now: float) -> bool:
    return (rec.get("deleted_at") is None and rec.get("superseded_by") is None
            and (rec.get("expires_at") is None or rec["expires_at"] > now))


def _active_rows(store: MemoryStore, *, include_episodes: bool) -> tuple[float, list[sqlite3.Row]]:
    """The provenance report counts episodes, but neither view needs episode text."""
    active, params = store._active_sql()
    now, = params
    if not include_episodes:
        active += " AND m.kind != 'episode'"
    return now, store._q(
        "SELECT id, scope, kind, source, meta, created_at, expires_at,"
        " CASE WHEN kind != 'episode' THEN content END AS content FROM memories m"
        f" WHERE {active} ORDER BY m.created_at, m.rowid", params,
    )


def queue(store: MemoryStore) -> list[dict[str, Any]]:
    """Active rows waiting for review: candidates plus old auto-extracted rows nobody promoted."""
    now, rows = _active_rows(store, include_episodes=False)
    return [describe(rec, now) for rec in pending(rows)]


def pending(rows: Iterable[sqlite3.Row]) -> Iterator[dict[str, Any]]:
    """Select unreviewed records from active rows in the caller's display order."""
    for row in rows:
        meta = json.loads(row["meta"] or "{}")
        if P.needs_review(row["kind"], meta, row["source"]):
            yield dict(row, meta=meta)


def describe(rec: dict[str, Any], now: float) -> dict[str, Any]:
    meta = rec.get("meta") or {}
    origin = P.effective_origin(meta, rec.get("source"), rec.get("kind") or "")
    seen = meta.get("seen") or []
    out = {
        "id": rec["id"],
        "scope": rec.get("scope"),
        "kind": rec.get("kind"),
        "intended_kind": meta.get("candidate_kind") or rec.get("kind"),
        "origin": origin,
        "trust": P.trust_of(origin),
        "source": rec.get("source"),
        "age_days": round((now - (rec.get("created_at") or now)) / DAY, 1),
        "sessions": len({s.get("s") for s in seen}),
        "days": len({s.get("d") for s in seen}),
        "legacy": not P.is_candidate(rec.get("kind") or ""),
        "content": rec.get("content"),
    }
    if rec.get("expires_at") is not None:
        out["days_to_expire"] = round((rec["expires_at"] - now) / DAY, 1)
    return out


def corroborated(meta: dict[str, Any], *, min_sessions: int = MIN_SESSIONS, min_days: int = MIN_DAYS) -> bool:
    seen = meta.get("seen") or []
    return (len({s.get("s") for s in seen}) >= min_sessions and len({s.get("d") for s in seen}) >= min_days)


def add_sighting(meta: dict[str, Any], session_id: str, ts: float, *, cap: int = 20) -> dict[str, Any]:
    """Return meta with this (session, day) recorded once."""
    seen = list(meta.get("seen") or [])
    entry = {"s": session_id or "unknown", "d": day_of(ts)}
    if entry not in seen:
        seen.append(entry)
    return {**meta, "seen": seen[-cap:]}


def promote(store: MemoryStore, memory_id: str, by: str = "review") -> Memory:
    """Turn a candidate (or unreviewed auto row) into a standing memory. Raises KeyError if not active."""
    mem = store.get(memory_id)
    if mem is None or mem.retired:
        raise KeyError(f"no active memory {memory_id!r}")
    kind = mem.meta.get("candidate_kind") or (mem.kind if not P.is_candidate(mem.kind) else "fact")
    changes: dict[str, Any] = {
        "kind": kind, "expires_at": None,
        "importance": float(mem.meta.get("candidate_importance") or max(mem.importance, 0.6)),
        "tags": [t for t in mem.tags if t != "candidate"],
        "meta": {"promoted_by": by, "promoted_at": store.clock()},
    }
    store.update(memory_id, **changes)
    old = mem.meta.get("supersedes")
    prior = store.get(old) if old else None
    # Only within one scope: a link recorded across scopes (by an older version) must not let a
    # profile candidate retire a row in a shared scope.
    if prior is not None and prior.scope == mem.scope:
        store.supersede(old, memory_id)
    return store.get(memory_id)  # type: ignore[return-value]


def reject(store: MemoryStore, memory_id: str) -> int:
    """Soft-delete (history kept)."""
    return store.forget(memory_id)


def find_candidate(store: MemoryStore, content: str, scope: str) -> Memory | None:
    for m in store.recall("", scope=[scope], inherit=False, kinds=[P.CANDIDATE_KIND], k=200, touch=False):
        if same_claim(content, m.content) and same_order(term_seq(content), term_seq(m.content)):
            return m
    return None


def promote_many(store: MemoryStore, ids: Iterable[str], by: str = "review") -> list[str]:
    done = []
    for i in ids:
        promote(store, i, by)
        done.append(i)
    return done


def report(store: MemoryStore) -> dict[str, Any]:
    """Counts of active rows by origin and kind, the review queue, and rows with an untrusted origin."""
    now, rows = _active_rows(store, include_episodes=True)
    by_origin: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    queued: list[dict[str, Any]] = []
    untrusted: list[dict[str, Any]] = []
    for row in rows:
        kind, meta, source = row["kind"], json.loads(row["meta"] or "{}"), row["source"]
        origin = P.effective_origin(meta, source, kind)
        by_origin[origin] = by_origin.get(origin, 0) + 1
        by_kind[kind] = by_kind.get(kind, 0) + 1
        if P.needs_review(kind, meta, source):
            item = describe(dict(row, meta=meta), now)
            queued.append(item)
            if not P.is_candidate(kind):
                untrusted.append(item.copy())
        elif kind != "episode" and (origin == P.SYSTEM_TURN or source == "hermes:pre-compress"):
            untrusted.append(describe(dict(row, meta=meta), now))
    return {"active": sum(by_kind.values()), "by_origin": by_origin, "by_kind": by_kind,
            "candidates": sum(1 for q in queued if not q["legacy"]), "queue": queued,
            "untrusted": untrusted}
