"""Local owner review of conflict pairs marked "Keep both"."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from typing import Callable, Iterator

from .store import _LIVE_SQL, Memory, MemoryStore, _pair


@dataclass(frozen=True)
class Pair:
    newer: Memory
    older: Memory
    dismissed_at: float
    decision_id: str | None = None

    @property
    def token(self) -> str:
        """Bind the decision to both current versions, independently of display order."""
        return review_token(self.newer, self.older, event=(float(self.dismissed_at).hex(), self.decision_id))


def review_token(left: Memory, right: Memory, *, event=None) -> str:
    """Bind local attribution and conflict links omitted from portable revisions."""
    versions = [(m.id, m.revision, m.updated_at, m.source, m.meta)
                for m in sorted((left, right), key=lambda m: m.id)]
    fields = ["teresis:pair:v1", versions, event]
    return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# Drive both reads from the local decisions, including in a scope with many memories.
_VISIBLE = f"""FROM conflict_dismissals d
    CROSS JOIN memories x ON x.id=d.a
    CROSS JOIN memories y ON y.id=d.b AND y.scope=x.scope
    WHERE d.a<d.b AND x.kind!='episode' AND y.kind!='episode'
      AND {_LIVE_SQL.format(a='x')} AND {_LIVE_SQL.format(a='y')}"""


def _columns(conn):
    return {r[1] for r in conn.execute("PRAGMA table_info(conflict_dismissals)")}


def record(store: MemoryStore, id_a: str, id_b: str) -> bool:
    a, b = _pair(id_a, id_b)
    if a == b:
        raise ValueError("a conflict needs two different memories")
    with store.transaction() as conn:
        columns = _columns(conn)
        if not columns:
            conn.execute("""CREATE TABLE conflict_dismissals(
                a TEXT NOT NULL, b TEXT NOT NULL, dismissed_at REAL NOT NULL,
                decision_id TEXT, PRIMARY KEY (a, b))""")
        elif "decision_id" not in columns:
            conn.execute("ALTER TABLE conflict_dismissals ADD COLUMN decision_id TEXT")
        # A second dismissal can have the same clock reading and both original revisions.
        return conn.execute("""INSERT OR IGNORE INTO conflict_dismissals(a, b, dismissed_at, decision_id)
            VALUES (?, ?, ?, hex(randomblob(16)))""", (a, b, store.clock())).rowcount == 1


def _select(conn):
    columns = _columns(conn)
    if not columns:
        return None
    decision = "d.decision_id" if "decision_id" in columns else "NULL"
    return f"SELECT d.a, d.b, d.dismissed_at, {decision} "


def _visible(store, scope):
    if scope is not None and not isinstance(scope, str):
        raise ValueError("expected one exact scope")
    now = store._read_time()
    if scope:
        return _VISIBLE + " AND x.scope=?", [now, now, scope]
    return _VISIBLE, [now, now]


def _pairs(conn: sqlite3.Connection, rows: sqlite3.Cursor) -> Iterator[Pair]:
    # Only sort IDs and timestamps. Load the selected texts in bounded batches.
    while batch := rows.fetchmany(64):
        ids = {mid for a, b, _, _ in batch for mid in (a, b)}
        records = conn.execute(f"SELECT * FROM memories WHERE id IN ({','.join('?' * len(ids))})", list(ids))
        memories = {r["id"]: Memory.from_row(r) for r in records}
        for a, b, at, decision in batch:
            x, y = memories[a], memories[b]
            # Canonical ID order breaks ties in update time.
            if x.updated_at < y.updated_at:
                x, y = y, x
            yield Pair(x, y, at, decision)


def page(store: MemoryStore, scope: str | None = None, *, limit: int = 20, offset: int = 0,
         matches: Callable[[Memory], bool] | None = None) -> tuple[list[Pair], int]:
    """List the most recently dismissed live pairs and count matches on either side."""
    if type(limit) is not int or limit < 0 or type(offset) is not int or offset < 0:
        raise ValueError("limit and offset must be nonnegative integers")
    if matches is not None and not callable(matches):
        raise ValueError("matches must be a predicate")
    with store._snapshot() as conn:
        visible, params = _visible(store, scope)
        select = _select(conn)
        if not select:
            return [], 0
        query = select + visible + " ORDER BY d.dismissed_at DESC, d.a, d.b"
        if matches is None:
            total = conn.execute("SELECT count(*) " + visible, params).fetchone()[0]
            if not limit or offset >= total:
                return [], total
            rows = conn.execute(query + " LIMIT ? OFFSET ?", [*params, min(limit, total), offset])
            return list(_pairs(conn, rows)), total

        pairs, total = [], 0
        for pair in _pairs(conn, conn.execute(query, params)):
            if matches(pair.newer) or matches(pair.older):
                if offset <= total < offset + limit:
                    pairs.append(pair)
                total += 1
        return pairs, total


def reopen(store: MemoryStore, id_a: str, id_b: str, token: str, *, scope: str | None = None) -> bool:
    """Remove just the reviewed decision if both memories and the dismissal still match."""
    if id_a == id_b or any(not isinstance(mid, str) or not mid.strip() for mid in (id_a, id_b)):
        raise ValueError("a conflict needs two different memory IDs")
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token):
        raise ValueError("expected a dismissal token")
    a, b = _pair(id_a, id_b)
    with store.transaction() as conn:
        visible, params = _visible(store, scope)
        select = _select(conn)
        if not select:
            return False
        rows = conn.execute(select + visible + " AND d.a=? AND d.b=?", [*params, a, b])
        current = next(_pairs(conn, rows), None)
        if current is None or current.token != token:
            return False
        return conn.execute("DELETE FROM conflict_dismissals WHERE a=? AND b=?", (a, b)).rowcount == 1
