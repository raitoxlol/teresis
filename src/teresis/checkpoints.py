"""Private, local comparisons of the visible memories in one exact scope.

The caller binds the client and checks grants in the enclosing transaction.
A checkpoint keeps only IDs and checksums. A purge removes even those, leaving
the header's original size to account for unavailable memories anonymously.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter
from itertools import chain, islice, zip_longest
from typing import TYPE_CHECKING

from . import clients, lessons, rendering, secrets
from .facts import ScopeFacts, eligible_record, safe_label
from .memory import Memory
from .schema import _CONTEXT_KIND, _execute_schema
from .store import _corrections

if TYPE_CHECKING:
    from .project import Project

_STAGE_LIMIT = 65_536
_RESUME_TAIL = 64
_ITEM_BUDGET = 18_000  # leave space for the checkpoint and totals in tool replies
_encode = json.JSONEncoder(ensure_ascii=False).encode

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
    return hashlib.sha256(_encode(data).encode()).digest()[:16]


def preview(memory: Memory) -> dict:
    """A single-line summary of a caller-approved row, without lesson procedures or metadata."""
    content = lessons.summary(memory.content, memory.kind, memory.meta)
    content = rendering.prompt_text(secrets.redact_secrets(content)[0])
    return {"id": memory.id, "revision": memory.revision,
            "kind": safe_label(memory.kind, 40), "key": safe_label(memory.key, 96) if memory.key else None,
            "pinned": memory.pinned, "content": rendering.trim(content, 240),
            "created_at": memory.created_at}


class _Projection(ScopeFacts):
    def _linked_tasks(self):
        # A linked offer belongs in the guarded work list. Repeating it as an ordinary
        # fact can reintroduce a paused or superseded instruction on another page.
        from . import goals
        c = self.store._conn
        linked = set()
        # Avoid visiting every goal in the scope when no tasks have been linked.
        if goals.installed(c) and c.execute("SELECT 1 FROM goal_tasks LIMIT 1").fetchone():
            linked = {r[0] for r in c.execute(
                "SELECT t.task FROM goals g JOIN goal_tasks t ON t.goal=g.id WHERE g.scope=?", (self.scope,)
            )}
        return linked

    def _rows(self, recent):
        linked = self._linked_tasks()
        for row in self._ordered(recent):
            if row["id"] not in linked:
                yield row

    def _ordered(self, recent):
        conn = self.store._conn
        active = "m.superseded_by IS NULL AND m.deleted_at IS NULL AND (m.expires_at IS NULL OR m.expires_at>?)"
        # The browse index skips entire conversations. Only probe on overflow,
        # and use index fields so dense scopes don't load dozens of extra bodies.
        tail = []
        for row in self.store._ordered_rows(conn, [self.scope], active, [self.now], prompt_only=True):
            if not recent or row["pinned"]:
                yield row
                continue
            if len(tail) == recent and recent < _RESUME_TAIL:
                # Expired rows can only steer us to the timeline sooner.
                large = conn.execute(
                    f"SELECT 1 FROM memories WHERE scope=? AND {_CONTEXT_KIND}=1 AND pinned=0 "
                    "AND superseded_by IS NULL AND deleted_at IS NULL "
                    "ORDER BY importance DESC, updated_at DESC, rowid LIMIT 1 OFFSET ?",
                    (self.scope, _RESUME_TAIL)).fetchone()
                if not large:
                    recent = _RESUME_TAIL
            if len(tail) == recent:
                yield from conn.execute(
                    f"SELECT * FROM memories m WHERE m.scope=? AND {active} AND m.pinned=0 "
                    "AND m.kind NOT IN ('episode','candidate') ORDER BY m.created_at DESC, m.rowid",
                    (self.scope, self.now))
                return
            tail.append(row)
        yield from sorted(tail, key=lambda row: (-row["created_at"], row["rowid"]))

    def _visible(self, m):
        # Heuristic corrections suppress old facts only while the correction is visible.
        return self.allows(m) and not self._corrected(m)

    def _corrected(self, m):
        return any((fix := self.linked(mid)) and not fix.retired for mid in _corrections(m))

    def highlights(self, limit):
        for row in self._rows(limit):
            if self._visible(m := Memory.from_row(row)):
                yield preview(m)

    def members(self, before=None):
        for row in self._rows(0):
            mid = row["id"]
            if self.support(mid) is False:
                continue
            digest = _digest(row)
            raw = row["meta"]
            meta = json.loads(raw) if raw and raw != "{}" else {}
            # The digest certifies the content scan, never current capture eligibility.
            if before and before.get(mid) == digest:
                if not eligible_record(row["kind"], row["source"], meta):
                    continue
                if not meta.get("corrected_by"):
                    yield mid, digest
                    continue
            # Only disclosure fields are needed. Full records are loaded for the requested page.
            m = Memory(mid, self.scope, row["kind"], row["content"], source=row["source"], meta=meta)
            if self._visible(m):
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
                link = self.linked(mid)
                if link is None or link.superseded_by is None:
                    break
                mid = link.superseded_by
            end = mid if mid in current else resolved.get(mid)
            counts[end] += 1
            for mid in path:
                resolved[mid] = end
        return counts


class BriefFacts(_Projection):
    """Select a short return visit from one grant-checked snapshot, without a checkpoint."""

    def visible_subject(self, mid):
        # The inbox and decision queue have already checked liveness and scope.
        # Unsupported subjects may appear by ID only, never as standing advice.
        m = self.store.get(mid)
        return m is not None and m.scope == self.scope and self.disclosable(m) and not self._corrected(m)

    def _previous(self, m, excluded, item):
        # Only compare one directly replaced value. Never jump across a gap,
        # pick a side of a merge or bring an obsolete task back into the brief.
        parents, total = self.store.predecessors(m.id, scope=self.scope, limit=1)
        if total != 1:
            return None
        old = parents[0]
        if (old.id in excluded or old.kind not in ("fact", "decision", "preference", "event")
                or old.key != m.key or (old.expires_at is not None and old.expires_at <= self.now)
                or not self._visible(old)):
            return None
        before = preview(old)
        return before if before["content"] != item["content"] else None

    def select(self, limit):
        conn = self.store._conn
        excluded = self._linked_tasks()
        # An approved task and an offer beyond the inbox page are both still
        # memories. Neither may reappear as a fresh to-do or standing decision.
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='handoffs'").fetchone():
            excluded.update(r[0] for r in conn.execute(
                "SELECT h.task_id FROM handoffs h CROSS JOIN memories m ON m.id=h.task_id WHERE m.scope=?",
                (self.scope,)))

        groups = {name: [] for name in ("todo", "changed", "decision", "done", "context")}
        # Look beyond the pinned/recent page for explicit work and revisions.
        # Skip ordinary bodies in SQL. Read the scope's retained links once,
        # including on older read-only databases without ix_mem_superseded.
        rows = conn.execute("""
            SELECT m.id, m.kind FROM memories m WHERE m.scope=? AND m.superseded_by IS NULL
              AND m.deleted_at IS NULL AND (m.expires_at IS NULL OR m.expires_at>?)
              AND (m.kind IN ('todo','done','decision') OR
                   (m.kind IN ('fact','preference','event') AND m.id IN (
                       SELECT superseded_by FROM memories WHERE scope=? AND superseded_by IS NOT NULL
                       AND deleted_at IS NULL AND (expires_at IS NULL OR expires_at>?))))
            ORDER BY m.created_at DESC, m.rowid DESC
        """, (self.scope, self.now, self.scope, self.now))
        for mid, kind in rows:
            compare = kind not in ("todo", "done")
            need_change = compare and len(groups["changed"]) <= limit
            need_kind = kind in groups and len(groups[kind]) <= limit
            if mid in excluded or not (need_change or need_kind):
                continue
            m = self.linked(mid)
            if not m or self._corrected(m):
                continue
            item = preview(m)
            old = self._previous(m, excluded, item) if compare else None
            group = kind
            if old:
                item["outdated"] = old
                group = "changed"
            if group in groups and len(groups[group]) <= limit:
                groups[group].append(dict(item, section=group))
                excluded.add(mid)

        for row in self._ordered(limit):
            if row["id"] in excluded or row["kind"] in ("todo", "done", "decision"):
                continue
            if self._visible(m := Memory.from_row(row)):
                item = preview(m)
                # Overflow revisions must not jump ahead of newer pairs by
                # taking a background slot without their earlier value.
                if (len(groups["changed"]) > limit and m.kind in ("fact", "preference", "event")
                        and self._previous(m, excluded, item)):
                    continue
                groups["context"].append(dict(item, section="context"))
                if len(groups["context"]) > limit:
                    break

        # Give each category a place before filling spare slots with a second
        # item. Preserve the selected order inside each category.
        selected = [item for batch in zip_longest(*groups.values()) for item in batch if item]
        return selected[:limit], len(selected) > limit


def save(project: Project, name: str) -> dict:
    """Let other WAL writers work during the scan. Acquire the writer before publishing."""
    _validate_name(name)
    staged = {}
    # Check before entering. Even a lazy schema upgrade can lose the writer race.
    # A nested savepoint cannot replay its caller's transaction.
    if not project.store._in_write():
        try:
            with project._access(write=True, deferred=True):
                return _save(project, name, stage=staged)
        except sqlite3.OperationalError as exc:
            # SQLite refuses to upgrade a stale snapshot. Python 3.10 lacks error codes.
            code = getattr(exc, "sqlite_errorname", None)
            busy = code in ("SQLITE_BUSY", "SQLITE_BUSY_SNAPSHOT") if code else str(exc) == "database is locked"
            if not busy:
                raise
    # Take the writer once, even under steady traffic. Repeat the grant check,
    # clock, name, capacity and membership reads. Only reuse exact content scans.
    with project._access(write=True):
        return _save(project, name, verified=staged)


def _save(project: Project, name: str, *, stage=None, verified=None):
    store, scope, actor = project.store, project.scope, _actor(project.client)
    conn = store._conn
    before = verified
    if _installed(conn):
        if row := _find(conn, actor, scope, name):
            return _header(row)
        count = conn.execute("SELECT count(*) FROM checkpoints WHERE client=? AND scope=?", (actor, scope))
        if count.fetchone()[0] >= 8:
            raise ValueError("this scope already has 8 checkpoints for this client. Drop one before saving another.")
        if not before:
            previous = conn.execute("SELECT id FROM checkpoints WHERE client=? AND scope=? ORDER BY id DESC LIMIT 1",
                                    (actor, scope)).fetchone()
            before = _members(conn, previous[0]) if previous else None
    view = _Projection(store, scope, bulk=True)
    members = view.members(before)
    if stage is not None:
        # Only stage IDs and digests. Stream the rest under the writer to cap extra memory.
        stage.update(islice(members, _STAGE_LIMIT))
        members = chain(stage.items(), members)
    _execute_schema(conn, _SCHEMA)
    cid = conn.execute("INSERT INTO checkpoints(client,scope,name,saved_at,size) VALUES(?,?,?,?,0)",
                       (actor, scope, name, view.now)).lastrowid
    size = conn.executemany("INSERT INTO checkpoint_members VALUES(?,?,?)",
                            ((cid, mid, digest) for mid, digest in members)).rowcount
    conn.execute("UPDATE checkpoints SET size=? WHERE id=?", (size, cid))
    return _header(_find(conn, actor, scope, name))


def saved_scopes(store, *, client=None) -> list[str]:
    """A checkpoint is still usable after the last memory in its scope is purged."""
    actor = _actor(client)
    with store._snapshot() as conn:
        if not _installed(conn):
            return []
        rows = conn.execute("SELECT DISTINCT scope FROM checkpoints WHERE client=? ORDER BY scope", (actor,))
        return [r[0] for r in rows]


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
        view = _Projection(store, scope, bulk=True)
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
