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
from typing import Any, Callable, Iterable, Iterator, Sequence

from . import lessons
from . import provenance as P
from .schema import _ACTIVE
from .store import DAY, Memory, MemoryStore, RevisionConflict
from .text import containment, polarity, same_order, term_seq, term_set

MIN_SESSIONS = 2
MIN_DAYS = 2

# Only provenance constants enter this SQL. Escapes can hide an origin, and
# malformed JSON must reach pending() just as it does in the full report.
_EXTRACT_SQL = ", ".join(f"'{source}'" for source in P.EXTRACT_SOURCES)
_REVIEW_SQL = (
    f"kind != 'episode' AND (kind = '{P.CANDIDATE_KIND}' OR source IN ({_EXTRACT_SQL})"
    f" OR (meta != '{{}}' AND (instr(meta, '{P.AUTO_CANDIDATE}') OR instr(meta, char(92))"
    " OR typeof(meta) != 'text' OR NOT json_valid(meta))))"
)


def prepare_index(store: MemoryStore) -> None:
    """Only Studio pays to build this optional index. Never wait for a writer."""
    with store._lock:
        store._ensure_fresh()
        conn = store._conn
        if store.read_only or conn.in_transaction:
            return
        timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        try:
            conn.execute("PRAGMA busy_timeout=0")
            conn.execute(f"CREATE INDEX IF NOT EXISTS ix_mem_review ON memories(scope) {_ACTIVE} AND {_REVIEW_SQL}")
        except sqlite3.OperationalError:
            pass  # The same query also works without the index.
        finally:
            conn.execute(f"PRAGMA busy_timeout={timeout}")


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


def scope_filter(store: MemoryStore, scope: str | Sequence[str] | None,
                 allowed: Callable[[str], bool] | None) -> tuple[str, list[str]]:
    """Restrict maintenance reads to exact, permitted scopes before fetching any content."""
    where, params = store._scope_filter(scope, False)
    if allowed is None:
        return where, params
    scopes = store._q(f"SELECT DISTINCT m.scope FROM memories m WHERE {where}", params)
    return "m.scope IN (SELECT value FROM json_each(?))", [json.dumps([r[0] for r in scopes if allowed(r[0])])]


def _active_rows(store: MemoryStore, *, include_episodes: bool,
                 allowed: Callable[[str], bool] | None = None) -> tuple[float, list[sqlite3.Row]]:
    """The provenance report counts episodes. Neither view needs episode text."""
    active, params = store._active_sql()
    now, = params
    if include_episodes:
        fields = "CASE WHEN kind != 'episode' THEN content END AS content"
    else:
        # Reviewers need the revision, including the key, tags, importance and pin.
        fields = "content, key, tags, importance, pinned"
        active += f" AND {_REVIEW_SQL}"
    if allowed is not None:
        where, scopes = scope_filter(store, None, allowed)
        active += f" AND {where}"
        params.extend(scopes)
    return now, store._q(
        f"SELECT id, scope, kind, source, meta, created_at, expires_at, {fields} FROM memories m"
        f" WHERE {active} ORDER BY m.created_at, m.rowid", params,
    )


def queue(store: MemoryStore, *, allowed: Callable[[str], bool] | None = None) -> list[dict[str, Any]]:
    """Active rows waiting for review: candidates plus old auto-extracted rows nobody promoted."""
    now, rows = _active_rows(store, include_episodes=False, allowed=allowed)
    return [describe(rec, now, details=True) for rec in pending(rows)]


def pending(rows: Iterable[sqlite3.Row]) -> Iterator[dict[str, Any]]:
    """Select unreviewed records from active rows in the caller's display order."""
    for row in rows:
        meta = json.loads(row["meta"] or "{}")
        if P.needs_review(row["kind"], meta, row["source"]):
            yield dict(row, meta=meta)


def describe(rec: dict[str, Any], now: float, *, details: bool = False) -> dict[str, Any]:
    meta = rec.get("meta") or {}
    kind = rec.get("kind") or ""
    origin = P.effective_origin(meta, rec.get("source"), kind)
    seen = meta.get("seen") or []
    created = rec.get("created_at")
    out = {
        "id": rec["id"],
        "scope": rec.get("scope"),
        "kind": rec.get("kind"),
        "intended_kind": P.proposal(kind, meta)[0],
        "origin": origin,
        "trust": P.trust_of(origin),
        "source": rec.get("source"),
        "age_days": round((now - created) / DAY, 1) if created is not None else 0.0,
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
        if mem is None or mem.retired or (mem.expires_at is not None and mem.expires_at <= store.clock()):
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
        kind, importance, old = P.proposal(mem.kind, mem.meta)
        if not isinstance(kind, str) or not kind.strip() or P.is_candidate(kind):
            raise ValueError("expected a standing memory kind")
        if importance is not None and (type(importance) not in (int, float) or not 0 <= importance <= 1):
            raise ValueError("proposed importance must be a number from 0 to 1")
        if old is not None and not isinstance(old, str):
            raise ValueError("expected the id of a memory to replace")
        if old == memory_id:
            raise ValueError("a proposal cannot replace itself")
        changes: dict[str, Any] = {
            "kind": kind, "expires_at": None,
            "importance": max(mem.importance, 0.6) if importance is None else float(importance),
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
        prior = store.get(old) if old else None
        # Only within one scope: a link recorded across scopes (by an older version) must not let a
        # profile candidate retire a row in a shared scope.
        if prior is not None and prior.scope == mem.scope:
            if store.supersede(prior.id, memory_id) and review_only:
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
