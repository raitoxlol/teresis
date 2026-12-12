"""Immediate previous versions, including every input to a merge."""
from __future__ import annotations

import json
from typing import Callable, Iterable

from .store import Memory, MemoryStore


# Filter on p.superseded_by so SQLite can seek via ix_mem_superseded when
# available. Expiry does not erase a historical version.
_LINKS = """FROM memories t
    JOIN memories p ON p.superseded_by=t.id AND p.scope=t.scope
    WHERE t.deleted_at IS NULL AND p.deleted_at IS NULL AND p.id<>t.id"""
_ORDER = " ORDER BY p.superseded_at DESC, p.created_at DESC, p.id"


def page(store: MemoryStore, memory_id: str, *, limit: int = 20, offset: int = 0,
         allowed: Callable[[str], bool] | None = None, scope: str | None = None) -> tuple[list[Memory], int]:
    """Return a page and total of direct predecessors in the target's exact scope."""
    if not isinstance(memory_id, str) or not memory_id.strip():
        raise ValueError("expected a memory ID")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer from 1 to 100")
    if type(offset) is not int or not 0 <= offset < 2**63:
        raise ValueError("offset must be a nonnegative integer")

    with store._snapshot() as conn:
        target = conn.execute("SELECT scope FROM memories WHERE id=? AND deleted_at IS NULL",
                              (memory_id,)).fetchone()
        if (target is None or (scope is not None and scope != target[0])
                or (allowed is not None and not allowed(target[0]))):
            raise KeyError("no such memory")

        links = _LINKS + " AND p.superseded_by=?"
        total = conn.execute("SELECT count(*) " + links, (memory_id,)).fetchone()[0]
        if offset >= total:
            return [], total
        # Sort row IDs before loading text, even when skipping a large offset.
        selected = "SELECT p.rowid " + links + _ORDER + " LIMIT ? OFFSET ?"
        rows = conn.execute(f"SELECT p.* FROM memories p WHERE p.rowid IN ({selected})" + _ORDER,
                            (memory_id, limit, offset))
        return [Memory.from_row(row) for row in rows], total


def merge_counts(store: MemoryStore, memory_ids: Iterable[str]) -> dict[str, int]:
    """Recognize a merge from all its inputs, but count only those on the direct history page."""
    query = """SELECT p.superseded_by,
               sum(p.scope=t.scope AND p.deleted_at IS NULL AND t.deleted_at IS NULL AND p.id<>t.id)
        FROM memories p JOIN memories t ON t.id=p.superseded_by
        WHERE p.superseded_by IN (SELECT value FROM json_each(?))
        GROUP BY p.superseded_by HAVING count(*)>1"""
    with store._snapshot() as conn:
        return dict(conn.execute(query, (json.dumps(list(memory_ids)),)))
