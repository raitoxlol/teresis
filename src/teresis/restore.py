"""Review a retained ancestor, then write its text as a new version.

The caller checks grants in the enclosing snapshot or write transaction. The
token detects a changed plan and confers no access to the selected scope.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass
from typing import Any

from . import clients, hermes_capture, lessons, provenance, rendering, secrets, threats
from .store import Memory, MemoryStore

_UNAVAILABLE = "no restorable older version in this scope"
_STALE = "the restore preview is stale or invalid. Preview again before applying"
_MAX_CHARS = 4000


@dataclass(frozen=True)
class _Plan:
    source: Memory
    current: Memory
    expires_at: float | None
    token: str


def _safe_label(value: str) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= _MAX_CHARS
            and rendering.prompt_label(value) == value and not threats.first_threat(value)
            and not provenance.wrapper_shaped(value))


def _eligible(m: Memory, now: float) -> bool:
    if m.deleted_at is not None or m.kind == "episode" or not isinstance(m.meta, dict):
        return False
    if m.expires_at is not None:
        if not isinstance(m.expires_at, (float, int)) or not math.isfinite(m.expires_at) or m.expires_at <= now:
            return False
    if (m.source == hermes_capture.NATIVE or "capture_id" in m.meta or "native_digest" in m.meta
            or provenance.requires_review(m.meta, m.source) or "local_review_successor" in m.meta
            or (m.kind == "lesson" and "lesson" in m.meta) or m.meta.get(lessons.SEARCH_PROJECTION)
            or (m.key or "").startswith("block.")):
        return False
    return (0 < len(m.content) <= _MAX_CHARS and not m.content.isspace() and not secrets.contains_secret(m.content)
            and provenance.injectable(m.kind, m.content, m.meta, m.source)[0])


def _check_subjects(conn: sqlite3.Connection, ids: set[str]) -> None:
    # Support sources may change. A contract on a subject would be lost on a fresh ID.
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table, field in (("handoffs", "task_id"), ("decision_terms", "subject"),
                         ("hermes_native_refs", "memory_id")):
        if table in tables and conn.execute(
            f"SELECT 1 FROM {table} WHERE {field} IN (SELECT value FROM json_each(?)) LIMIT 1",
            (json.dumps(list(ids)),),
        ).fetchone():
            raise ValueError(_UNAVAILABLE)


def _plan(store: MemoryStore, conn: sqlite3.Connection, scope: str, source_id: str) -> _Plan:
    if not isinstance(scope, str) or len(scope) > _MAX_CHARS or clients.clean_scope(scope) != scope:
        raise ValueError("expected one exact scope")
    if not _safe_label(source_id):
        raise ValueError("expected an older memory ID")

    now = store.clock()
    seen: set[str] = set()
    digest = hashlib.sha256(b"teresis:restore:v1")
    source = None
    expires_at = None
    mid = source_id
    while True:
        row = conn.execute("SELECT * FROM memories WHERE id=? AND scope=?", (mid, scope)).fetchone()
        if row is None or mid in seen:
            raise ValueError(_UNAVAILABLE)
        seen.add(mid)
        current = Memory.from_row(row)
        if source is None:
            source = current
        if current.key != source.key or not _eligible(current, now):
            raise ValueError(_UNAVAILABLE)
        if current.expires_at is not None and (expires_at is None or current.expires_at < expires_at):
            expires_at = current.expires_at

        # A portable revision deliberately omits local attribution, e.g. client and source.
        controls = {k: v for k, v in vars(current).items() if k not in ("accessed_at", "access_count")}
        digest.update(json.dumps(controls, sort_keys=True, separators=(",", ":")).encode())
        if current.superseded_by is None:
            break
        mid = current.superseded_by
        if conn.execute("SELECT 1 FROM memories WHERE superseded_by=? AND id<>? LIMIT 1",
                        (mid, current.id)).fetchone():
            raise ValueError(_UNAVAILABLE)

    if current.id == source.id or source.content != source.content.strip():
        raise ValueError(_UNAVAILABLE)
    if (not _safe_label(current.id) or not _safe_label(current.kind) or secrets.contains_secret(current.kind)
            or (current.key is not None and (not _safe_label(current.key) or secrets.contains_secret(current.key)))
            or any(secrets.contains_secret(tag) for tag in current.tags)
            or not isinstance(current.importance, (int, float)) or not 0 <= current.importance <= 1):
        raise ValueError(_UNAVAILABLE)
    if current.key and conn.execute(
        "SELECT 1 FROM memories WHERE scope=? AND key=? AND id<>? AND superseded_by IS NULL "
        "AND deleted_at IS NULL AND (expires_at IS NULL OR expires_at>?) LIMIT 1",
        (scope, current.key, current.id, now),
    ).fetchone():
        raise ValueError(_UNAVAILABLE)
    if any(s == scope for _, s in store._review_marks(conn, seen)):
        raise ValueError(_UNAVAILABLE)
    _check_subjects(conn, seen)
    return _Plan(source, current, expires_at, digest.hexdigest())


def preview(store: MemoryStore, scope: str, source_id: str) -> dict[str, Any]:
    """Show the two full texts only after validating the entire path between them."""
    def version(m: Memory) -> dict[str, str]:
        return {"id": m.id, "revision": m.revision, "content": m.content}

    with store._snapshot() as conn:
        plan = _plan(store, conn, scope, source_id)
        return {"scope": scope, "source": version(plan.source), "current": version(plan.current),
                "key": plan.current.key, "kind": plan.current.kind, "expires_at": plan.expires_at,
                "token": plan.token}


def apply(store: MemoryStore, scope: str, source_id: str, token: str, *, client: str | None = None,
          agent: str | None = None, origin: str = provenance.USER_TOOL) -> dict[str, Any]:
    """Recheck under the writer lock. Copy only the selected text and current slot controls."""
    with store.transaction() as conn:
        plan = _plan(store, conn, scope, source_id)
        if not isinstance(token, str) or token != plan.token:
            raise ValueError(_STALE)
        if origin not in (provenance.USER_TOOL, provenance.ASSISTANT_TOOL):
            raise ValueError("restore requires an explicit tool write")
        head = plan.current
        meta = {"origin": origin, "trust": provenance.trust_of(origin)}
        if client:
            meta["client"] = client
        if agent:
            meta["agent"] = agent
        try:
            result = store.remember(
                plan.source.content, scope=scope, key=head.key, kind=head.kind, tags=head.tags,
                importance=head.importance, pinned=head.pinned, source="teresis:restore", meta=meta,
                replaces=head.id, _expires_at=plan.expires_at, _expires_specified=True,
            )
        except KeyError:  # The head expired during the write.
            raise ValueError(_STALE) from None
        saved = store.get(result.id)
        # In-place edits and imports preserve case and duplicate tags. remember normalizes them.
        if saved and saved.tags != head.tags:
            store.update(saved.id, tags=head.tags)
            saved = store.get(result.id)
        if (saved is None or result.replaced != [head.id] or saved.key != head.key
                or saved.content != plan.source.content
                or (plan.expires_at is not None and plan.expires_at <= store.clock())):
            raise ValueError(_STALE)
        return {"id": saved.id, "revision": saved.revision, "source_id": source_id,
                "replaced_id": head.id, "scope": scope, "expires_at": saved.expires_at}
