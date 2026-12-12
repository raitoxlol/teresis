"""Private, local comparisons of the visible memories in one exact scope.

The caller binds the client and checks grants in the enclosing transaction.
A checkpoint keeps only IDs and checksums. A purge removes even those, leaving
the header's original size to account for unavailable memories anonymously.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from itertools import islice

from . import clients, decisions, hermes_capture, lessons, provenance, rendering, secrets, threats
from .memory import Memory
from .schema import _execute_schema
from .store import _corrections

_ITEM_BUDGET = 18_000  # leave space for the checkpoint and totals in tool replies

_SCHEMA = """
CREATE TABLE IF NOT EXISTS checkpoints (
    id INTEGER PRIMARY KEY, client TEXT NOT NULL, scope TEXT NOT NULL,
    name TEXT NOT NULL, saved_at REAL NOT NULL, size INTEGER NOT NULL,
    UNIQUE(client, scope, name)
);
CREATE TABLE IF NOT EXISTS checkpoint_members (
    checkpoint INTEGER NOT NULL REFERENCES checkpoints(id) ON DELETE CASCADE,
    memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    digest BLOB NOT NULL,
    PRIMARY KEY(checkpoint, memory_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS checkpoint_memory ON checkpoint_members(memory_id);
"""


def _actor(client):
    return "" if client is None else clients.clean_id(client)


def _validate_name(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}", name):
        raise ValueError("use 1-48 ASCII letters or digits for a checkpoint name, allowing . _ - after the first")


def _installed(conn):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='checkpoints'").fetchone()


def _find(conn, actor, scope, name):
    return conn.execute("SELECT * FROM checkpoints WHERE client=? AND scope=? AND name=?",
                        (actor, scope, name)).fetchone()


def _header(row):
    return {key: row[key] for key in ("name", "scope", "saved_at", "size")}


def _members(conn, checkpoint):
    return dict(conn.execute("SELECT memory_id,digest FROM checkpoint_members WHERE checkpoint=?", (checkpoint,)))


def _digest(row):
    # Include everything that affects visibility, even local metadata outside
    # the portable revision. Reading or touching a memory is not an edit.
    data = [row["id"], row["kind"], row["key"], row["content"], row["tags"], row["meta"], row["source"],
            row["importance"], row["pinned"], row["created_at"], row["expires_at"]]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).digest()[:16]


def _label(value, size):
    label = rendering.prompt_label(value)
    if threats.first_threat(label) or provenance.wrapper_shaped(label) or secrets.contains_secret(label):
        return ""
    return rendering.trim(label, size)


def preview(memory: Memory) -> dict:
    """A single-line summary of a caller-approved row, without lesson procedures or metadata."""
    content = lessons.summary(memory.content, memory.kind, memory.meta)
    content = rendering.prompt_text(secrets.redact_secrets(content)[0])
    return {"id": memory.id, "revision": memory.revision,
            "kind": _label(memory.kind, 40), "key": _label(memory.key, 96) if memory.key else None,
            "pinned": memory.pinned, "content": rendering.trim(content, 240),
            "created_at": memory.created_at}


class _Projection:
    """Apply the same clock, scope and disclosure checks to reads, saves and links."""

    def __init__(self, store, scope):
        self.store = store
        self.scope = scope
        self.now = store._read_time()
        self.states = decisions.live_states(store, [scope], now=self.now)

    def _safe(self, m):
        return (self.states.get(m.id) is not False and m.kind not in ("episode", "candidate")
                and m.source != hermes_capture.NATIVE and isinstance(m.meta, dict)
                and not m.meta.get("capture_id") and not m.meta.get("native_digest")
                and m.id and (re.fullmatch("[0-9a-f]{16}", m.id) or _label(m.id, 128) == m.id)
                and provenance.injectable(m.kind, m.content, m.meta, m.source)[0])

    def _link(self, mid):
        row = self.store._conn.execute(
            "SELECT * FROM memories WHERE scope=? AND id=? AND deleted_at IS NULL "
            "AND (expires_at IS NULL OR expires_at>?)", (self.scope, mid, self.now)).fetchone()
        if row and self._safe(memory := Memory.from_row(row)):
            return memory
        return None

    def _rows(self, recent):
        conn = self.store._conn
        active = "m.superseded_by IS NULL AND m.deleted_at IS NULL AND (m.expires_at IS NULL OR m.expires_at>?)"
        # The browse index skips entire conversations. When there are more
        # unpinned facts than fit in a resume, switch to the timeline index.
        tail = []
        for row in self.store._ordered_rows(conn, [self.scope], active, [self.now], prompt_only=True):
            if not recent or row["pinned"]:
                yield row
            elif len(tail) < recent:
                tail.append(row)
            else:
                yield from conn.execute(
                    f"SELECT * FROM memories m WHERE m.scope=? AND {active} AND m.pinned=0 "
                    "AND m.kind NOT IN ('episode','candidate') ORDER BY m.created_at DESC, m.rowid",
                    (self.scope, self.now))
                return
        yield from sorted(tail, key=lambda row: (-row["created_at"], row["rowid"]))

    def _visible(self, m):
        # Heuristic corrections suppress old facts only while the correction is visible.
        return self._safe(m) and not any((fix := self._link(mid)) and not fix.retired for mid in _corrections(m))

    def highlights(self, limit):
        for row in self._rows(limit):
            if self._visible(m := Memory.from_row(row)):
                yield preview(m)

    def members(self, before=None):
        for row in self._rows(0):
            mid = row["id"]
            if self.states.get(mid) is False:
                continue
            digest = _digest(row)
            # Unchanged members passed the content gate when saved. Lifecycle
            # and support are checked above. Corrections can arrive independently.
            if (before and before.get(mid) == digest
                    and not json.loads(row["meta"] or "{}").get("corrected_by")):
                yield mid, digest
            elif self._visible(Memory.from_row(row)):
                yield mid, digest

    def replacements(self, before, current):
        """Group saved predecessors at their visible endpoint, sharing tails and stopping at cycles."""
        resolved = {}
        counts = Counter()
        for start in before.keys() - current.keys():
            path = set()
            mid = start
            while mid not in current and mid not in resolved and mid not in path:
                path.add(mid)
                link = self._link(mid)
                if link is None or link.superseded_by is None:
                    break
                mid = link.superseded_by
            end = mid if mid in current else resolved.get(mid)
            counts[end] += 1
            for mid in path:
                resolved[mid] = end
        return counts


def save(store, scope, name, *, client=None) -> dict:
    """Save once. Retrying an existing name returns the original immutable checkpoint."""
    _validate_name(name)
    actor = _actor(client)
    with store.transaction() as conn:
        _execute_schema(conn, _SCHEMA)
        if row := _find(conn, actor, scope, name):
            return _header(row)
        count = conn.execute("SELECT count(*) FROM checkpoints WHERE client=? AND scope=?", (actor, scope))
        if count.fetchone()[0] >= 8:
            raise ValueError("this scope already has 8 checkpoints for this client. Drop one before saving another.")
        previous = conn.execute("SELECT id FROM checkpoints WHERE client=? AND scope=? ORDER BY id DESC LIMIT 1",
                                (actor, scope)).fetchone()
        before = _members(conn, previous[0]) if previous else None
        view = _Projection(store, scope)
        cid = conn.execute("INSERT INTO checkpoints(client,scope,name,saved_at,size) VALUES(?,?,?,?,0)",
                           (actor, scope, name, view.now)).lastrowid
        size = conn.executemany("INSERT INTO checkpoint_members VALUES(?,?,?)",
                                ((cid, mid, digest) for mid, digest in view.members(before))).rowcount
        conn.execute("UPDATE checkpoints SET size=? WHERE id=?", (size, cid))
        return _header(_find(conn, actor, scope, name))


def list_saved(store, scope, *, client=None) -> dict:
    actor = _actor(client)
    with store._snapshot() as conn:
        rows = conn.execute("SELECT * FROM checkpoints WHERE client=? AND scope=? ORDER BY id DESC",
                            (actor, scope)) if _installed(conn) else ()
        return {"checkpoints": [_header(row) for row in rows]}


def drop(store, scope, name, *, client=None) -> dict:
    _validate_name(name)
    actor = _actor(client)
    with store.transaction() as conn:
        removed = _installed(conn) and conn.execute("DELETE FROM checkpoints WHERE client=? AND scope=? AND name=?",
                                                    (actor, scope, name)).rowcount
        return {"removed": bool(removed)}


def _validate_limit(limit):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer from 1 to 100")


def highlights(store, scope, *, limit=6) -> list[dict]:
    """Pins followed by recent memories, without requiring a saved checkpoint."""
    _validate_limit(limit)
    with store._snapshot():
        return list(islice(_Projection(store, scope).highlights(limit), limit))


def changes(store, scope, name, *, client=None, limit=20, offset=0) -> dict:
    """Compare complete visible endpoints, then fetch only the page's text for display."""
    _validate_name(name)
    _validate_limit(limit)
    if type(offset) is not int or not 0 <= offset < 2**63:
        raise ValueError("offset must be a nonnegative integer")
    actor = _actor(client)
    with store._snapshot() as conn:
        mark = _installed(conn) and _find(conn, actor, scope, name)
        if not mark:
            raise ValueError("no such checkpoint in this scope for this client")
        before = _members(conn, mark["id"])
        view = _Projection(store, scope)
        current = dict(view.members(before))
        predecessors = view.replacements(before, current)
        counts = {"added": 0, "revised": 0, "edited": 0,
                  "unavailable": mark["size"] - len(before) + predecessors[None]}
        items = []
        total = used = 0
        for mid, digest in current.items():
            if predecessors[mid]:
                change = "revised"
            elif mid not in before:
                change = "added"
            elif digest != before[mid]:
                change = "edited"
            else:
                continue
            counts[change] += 1
            total += 1
            if total <= offset or len(items) >= limit or used >= _ITEM_BUDGET:
                continue
            item = dict(preview(store.get(mid)), change=change, predecessors=predecessors[mid])
            used += len(json.dumps(item, ensure_ascii=False)) + 2
            if used <= _ITEM_BUDGET:
                items.append(item)
        end = offset + len(items)
        return {"checkpoint": _header(mark), "items": items, "counts": counts,
                "more": end < total, "next_offset": end if end < total else None}
