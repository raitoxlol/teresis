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
import time
from typing import Any, Callable, Iterable

from . import lessons
from . import provenance as P
from .store import DAY, Memory, MemoryStore, RevisionConflict
from .text import containment, polarity, same_order, term_seq, term_set

MIN_SESSIONS = 2
MIN_DAYS = 2


def day_of(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def _has_digit(term: str) -> bool:
    return any(ch.isdigit() for ch in term)


def claim_relation(a: str, b: str, *, min_overlap: float) -> str | None:
    """How claim ``a`` relates to claim ``b``.

    ``"same"``: the same statement in different words, with the same polarity and numbers.
    ``"renumbered"``: the same statement with different numbers (a changed port or version).
    ``None``: a different statement, including the same words with opposite polarity.
    ``min_overlap`` is the share of the non-numeric terms the two must have in common.
    """
    ta, tb = term_set(a), term_set(b)
    if containment({t for t in ta if not _has_digit(t)}, {t for t in tb if not _has_digit(t)}) < min_overlap:
        return None
    if polarity(a) != polarity(b):
        return None
    na, nb = {t for t in ta if _has_digit(t)}, {t for t in tb if _has_digit(t)}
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
    return (not rec.get("deleted_at") and not rec.get("superseded_by")
            and (rec.get("expires_at") is None or rec["expires_at"] > now))


def queue(store: MemoryStore, *, allowed: Callable[[str], bool] | None = None) -> list[dict[str, Any]]:
    """Active rows waiting for review: candidates plus old auto-extracted rows nobody promoted."""
    now = store.clock()
    rows = []
    for rec in store.export():
        if allowed is not None and not allowed(rec["scope"]):
            continue
        if is_active(rec, now) and P.needs_review(rec.get("kind") or "", rec.get("meta"), rec.get("source")):
            rows.append(describe(rec, now, details=True))
    return rows


def describe(rec: dict[str, Any], now: float, *, details: bool = False) -> dict[str, Any]:
    meta = rec.get("meta") or {}
    kind = rec.get("kind") or ""
    origin = P.effective_origin(meta, rec.get("source"), kind)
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
        "content": lessons.summary(rec.get("content"), kind, meta),
    }
    if details:
        out["revision"] = Memory(**rec).revision
        if lesson := lessons.fields(kind, meta):
            out["lesson"] = lesson
            out["lesson_fields"] = lessons.lines(lesson)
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


def requires_review(mem: Memory) -> bool:
    """Learned at session end: only a person reviewing may approve it, whatever happened since."""
    return P.requires_review(mem.meta, mem.source)


def promote(store: MemoryStore, memory_id: str, by: str = "review", *,
            allowed: Callable[[str], bool] | None = None, expected_revision: str | None = None) -> Memory:
    """Turn a candidate (or unreviewed auto row) into a standing memory. Raises KeyError if not active,
    PermissionError when a review-only candidate would be approved by anything but a reviewer."""
    # Read and write in one transaction: a concurrent writer (e.g. Hermes stamping the owner) cannot
    # slip in between, and promotion, its embedding job and supersession land together or not at all.
    with store._write() as c:
        mem = store.get(memory_id)
        if mem is None or not is_active(mem.to_dict(), store.clock()):
            raise KeyError(f"no active memory {memory_id!r}")
        if allowed is not None and not allowed(mem.scope):
            raise PermissionError("proposal is outside this client's write grants")
        if expected_revision is not None and mem.revision != expected_revision:
            raise RevisionConflict(mem.id, mem.revision, expected_revision)
        review_only = requires_review(mem)
        if by not in P.REVIEWERS and review_only:
            raise PermissionError(f"{memory_id} needs review before it is promoted")
        if review_only and P.local_review(mem.meta) and not P.is_candidate(mem.kind):
            return mem
        kind = mem.meta.get("candidate_kind") or (mem.kind if not P.is_candidate(mem.kind) else "fact")
        changes: dict[str, Any] = {
            "kind": kind, "expires_at": None,
            "importance": float(mem.meta.get("candidate_importance") or max(mem.importance, 0.6)),
            "tags": [t for t in mem.tags if t != "candidate"],
            "meta": {"promoted_by": by, "promoted_at": store.clock()},
        }
        if review_only:
            changes["meta"]["local_review"] = {
                "importance": mem.importance, "expires_at": mem.expires_at,
                "revision": mem.revision, "updated_at": mem.updated_at,
            }
        store.update(memory_id, **changes)
        if review_only:
            # Approval has its own local timestamp. It does not advance the proposal on the wire.
            c.execute("UPDATE memories SET updated_at=? WHERE id=?", [mem.updated_at, mem.id])
        owner = mem.meta.get("embedding_owner")
        if isinstance(owner, str) and owner:
            # Approval may run without the profile's embedder (standalone CLI): the owning Hermes
            # profile embeds the row on its next start.
            store.queue_embedding(memory_id, owner)
        old = mem.meta.get("supersedes")
        prior = store.get(old) if old else None
        # Only within one scope: a link recorded across scopes (by an older version) must not let a
        # profile candidate retire a row in a shared scope.
        if prior is not None and prior.scope == mem.scope:
            if store.supersede(old, memory_id) and review_only:
                c.execute("UPDATE memories SET meta=?, updated_at=? WHERE id=?",
                          [json.dumps({**prior.meta, "local_review_successor": memory_id}), prior.updated_at, old])
    return store.get(memory_id)  # type: ignore[return-value]


def reject(store: MemoryStore, memory_id: str, *, allowed: Callable[[str], bool] | None = None,
           expected_revision: str | None = None) -> int:
    """Soft-delete (history kept)."""
    with store._write():
        mem = store.get(memory_id)
        if mem is None:
            return 0
        if allowed is not None and not allowed(mem.scope):
            raise PermissionError("proposal is outside this client's write grants")
        return store.forget(memory_id, expected_revision=expected_revision)


def find_candidate(store: MemoryStore, content: str, scope: str) -> Memory | None:
    """The active candidate in ``scope`` that states the same claim. Checks every candidate:
    a capped search could miss an old, review-only one and let a repeat bypass review."""
    rows = store._q("SELECT * FROM memories WHERE scope=? AND kind=? AND deleted_at IS NULL "
                    "AND superseded_by IS NULL AND (expires_at IS NULL OR expires_at>?) "
                    "ORDER BY updated_at DESC", [scope, P.CANDIDATE_KIND, store.clock()])
    first = None
    for row in rows:
        m = Memory.from_row(row)
        if (m.source != P.CORRECTION_CANDIDATE_SOURCE and same_claim(content, m.content)
                and same_order(term_seq(content), term_seq(m.content))):
            if requires_review(m):
                return m  # a review-only copy wins over any unmarked duplicate
            first = first or m
    return first


def promote_many(store: MemoryStore, ids: Iterable[str], by: str = "review") -> list[str]:
    done = []
    for i in ids:
        promote(store, i, by)
        done.append(i)
    return done


def report(store: MemoryStore) -> dict[str, Any]:
    """Counts of active rows by origin and kind, the review queue, and rows with an untrusted origin."""
    now = store.clock()
    by_origin: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    queued: list[dict[str, Any]] = []
    untrusted: list[dict[str, Any]] = []
    for rec in store.export():
        if not is_active(rec, now):
            continue
        kind, meta, source = rec.get("kind") or "", rec.get("meta") or {}, rec.get("source")
        origin = P.effective_origin(meta, source, kind)
        by_origin[origin] = by_origin.get(origin, 0) + 1
        by_kind[kind] = by_kind.get(kind, 0) + 1
        if P.needs_review(kind, meta, source):
            queued.append(describe(rec, now))
            if not P.is_candidate(kind):
                untrusted.append(describe(rec, now))
        elif kind != "episode" and (origin == P.SYSTEM_TURN or source == "hermes:pre-compress"):
            untrusted.append(describe(rec, now))
    return {"active": sum(by_kind.values()), "by_origin": by_origin, "by_kind": by_kind,
            "candidates": sum(1 for q in queued if not q["legacy"]), "queue": queued,
            "untrusted": untrusted}
