"""Exact-scope memory worktrees, stored in the same SQLite file as main."""

from __future__ import annotations

import hashlib
import heapq
import json
import logging
import re
import sqlite3
import uuid
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import claims, graph
from .clients import is_project_scope
from .hermes_capture import NATIVE
from .memory import Memory, RememberResult
from .schema import _execute_schema
from .text import same_fact

log = logging.getLogger("teresis")

if TYPE_CHECKING:
    from .store import MemoryStore

_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._/-]{0,63}")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_branches (
    scope TEXT NOT NULL, name TEXT NOT NULL, parent TEXT NOT NULL,
    base TEXT NOT NULL, head TEXT NOT NULL, merged INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(scope, name)
);
CREATE TABLE IF NOT EXISTS memory_branch_merges (
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, target TEXT NOT NULL,
    undo TEXT NOT NULL, after_digest TEXT NOT NULL
);
"""
_ACCESS = {"accessed_at", "access_count"}
_EDGES = "_evidence_edges"


def _installed(c):
    return c.execute("SELECT 1 FROM sqlite_master WHERE name='memory_branches' AND type='table'").fetchone()


def purge_forgotten(c: sqlite3.Connection, ids: list[str]) -> None:
    """Drop snapshots and undo records that would otherwise retain forgotten text."""
    if not ids or not _installed(c):
        return
    keys = json.dumps(ids)
    c.execute("""
        WITH RECURSIVE stale(scope, name) AS (
            SELECT scope, name FROM memory_branches b
            WHERE EXISTS (SELECT 1 FROM json_each(b.base) WHERE key IN (SELECT value FROM json_each(?)))
               OR EXISTS (SELECT 1 FROM json_each(b.head) WHERE key IN (SELECT value FROM json_each(?)))
            UNION
            SELECT b.scope, b.name FROM memory_branches b JOIN stale s ON b.scope=s.scope AND b.parent=s.name
        )
        DELETE FROM memory_branches WHERE (scope, name) IN (SELECT scope, name FROM stale)
    """, (keys, keys))
    c.execute("""
        DELETE FROM memory_branch_merges AS m
        WHERE EXISTS (SELECT 1 FROM json_each(m.undo) WHERE key IN (SELECT value FROM json_each(?)))
           OR EXISTS (SELECT 1 FROM json_each(m.undo) AS row, json_each(row.value, '$._evidence_edges') AS edge
                      WHERE json_extract(edge.value, '$[0]') IN (SELECT value FROM json_each(?)))
           OR (m.target != 'main' AND NOT EXISTS (
               SELECT 1 FROM memory_branches b WHERE b.scope=m.scope AND b.name=m.target))
    """, (keys, keys))


def _name(value: str, *, main: bool = True) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value) or (not main and value == "main"):
        raise ValueError("invalid branch name (main is reserved)")
    return value


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _semantic(row):
    return {k: v for k, v in row.items() if k not in _ACCESS and k != _EDGES} if row is not None else None


def _digest(rows):
    body = json.dumps({i: _semantic(r) for i, r in rows.items()}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()


def _delta(before, after):
    return {i: after.get(i) for i in dict.fromkeys((*before, *after))
            if _semantic(before.get(i)) != _semantic(after.get(i))}


def _strip_edges(rows, withdrawn):
    changed = False
    for row in rows.values():
        if row is None or _EDGES not in row:
            continue
        previous = row[_EDGES]
        remaining = [edge for edge in previous if edge[0] not in withdrawn]
        if len(remaining) != len(previous):
            changed = True
            if remaining:
                row[_EDGES] = remaining
            else:
                del row[_EDGES]
    return changed


def _restore_rows(rows, undo):
    return {mid: row for mid, row in {**rows, **undo}.items() if row is not None}


def _rows(c, scope):
    rows = {r["id"]: dict(r) for r in c.execute(
        "SELECT * FROM memories WHERE scope=? AND kind!='candidate' AND source IS NOT ? ORDER BY rowid",
        (scope, NATIVE))}
    if graph.has_edges(lambda sql, params: c.execute(sql, params).fetchall()):
        for src, dst, kind, weight, created_at in c.execute(
            "SELECT e.src, e.dst, e.kind, e.weight, e.created_at FROM memories m"
            " JOIN memory_edges e ON e.src=m.id WHERE m.scope=? ORDER BY e.dst, e.kind",
            (scope,),
        ):
            if src in rows and dst in rows:
                rows[src].setdefault(_EDGES, []).append([dst, kind, weight, created_at])
    return rows


def _insert(c, row):
    cols = tuple(k for k in row if k != _EDGES)
    c.execute(f"INSERT INTO memories({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
              tuple(row[k] for k in cols))


def _insert_edges(c, rows):
    edges = [(mid, *edge) for mid, row in rows.items() if row is not None for edge in row.get(_EDGES, ())]
    if edges:
        c.execute(graph.EDGES_DDL)
        c.execute(graph.EDGES_INDEX)
        c.executemany("INSERT INTO memory_edges(src, dst, kind, weight, created_at) VALUES (?,?,?,?,?)", edges)


def _active(row, now):
    return (row["deleted_at"] is None and row["superseded_by"] is None and row["kind"] != "candidate"
            and (row["expires_at"] is None or row["expires_at"] > now))


@dataclass(frozen=True)
class RecallProbe:
    query: str
    expected_id: str
    k: int = 8

    def __post_init__(self):
        if not isinstance(self.query, str) or not self.query.strip() or len(self.query) > 2000:
            raise ValueError("probe query must contain 1–2000 characters")
        if not isinstance(self.expected_id, str) or not self.expected_id or len(self.expected_id) > 128:
            raise ValueError("probe expected_id must contain 1–128 characters")
        if type(self.k) is not int or not 1 <= self.k <= 100:
            raise ValueError("probe k must be an integer from 1 to 100")


class MemoryBranches:
    """A branch namespace in one exact scope. Branches isolate writes, not access permissions."""

    def __init__(self, store: MemoryStore, scope: str):
        if not is_project_scope(scope):
            raise ValueError("branching requires one exact scope")
        self.store = store
        self.scope = scope

    def _branch(self, c, name, *, writable=False):
        row = None
        if _installed(c):
            row = c.execute("SELECT * FROM memory_branches WHERE scope=? AND name=?", (self.scope, name)).fetchone()
        if row is None:
            raise ValueError(f"unknown branch: {name}")
        if writable and row["merged"]:
            raise ValueError(f"branch already merged: {name}")
        return row

    def _head(self, c, name, *, writable=False):
        if name == "main":
            return _rows(c, self.scope)
        return json.loads(self._branch(c, name, writable=writable)["head"])

    def _save(self, c, name, rows):
        c.execute("UPDATE memory_branches SET head=? WHERE scope=? AND name=?", (_dump(rows), self.scope, name))

    def list(self) -> list[dict]:
        with self.store._snapshot() as c:
            branches = c.execute("SELECT name, parent, merged FROM memory_branches WHERE scope=? ORDER BY name",
                                 (self.scope,)).fetchall() if _installed(c) else ()
            return [{"name": "main", "parent": None, "merged": False},
                    *(dict(name=r["name"], parent=r["parent"], merged=bool(r["merged"])) for r in branches)]

    def fork(self, name: str, *, parent: str = "main") -> dict:
        _name(name, main=False)
        _name(parent)
        with self.store.transaction() as c:
            _execute_schema(c, _SCHEMA)
            if c.execute("SELECT 1 FROM memory_branches WHERE scope=? AND name=?", (self.scope, name)).fetchone():
                raise ValueError(f"branch already exists: {name}")
            if parent == "main":
                snap = _dump(_rows(c, self.scope))
            else:
                snap = self._branch(c, parent, writable=True)["head"]
            c.execute("INSERT INTO memory_branches(scope, name, parent, base, head) VALUES (?,?,?,?,?)",
                      (self.scope, name, parent, snap, snap))
        return {"name": name, "parent": parent, "merged": False}

    def delete(self, name: str) -> None:
        _name(name, main=False)
        with self.store.transaction() as c:
            self._branch(c, name)
            if c.execute("SELECT 1 FROM memory_branches WHERE scope=? AND parent=?", (self.scope, name)).fetchone():
                raise ValueError("delete child branches first")
            c.execute("DELETE FROM memory_branch_merges WHERE scope=? AND target=?", (self.scope, name))
            c.execute("DELETE FROM memory_branches WHERE scope=? AND name=?", (self.scope, name))
            self.store._pending_scrub = True

    @contextmanager
    def _worktree(self, rows, now):
        from .store import MemoryStore

        with MemoryStore(":memory:", embedder=None, reranker=None, weights=self.store.w, clock=lambda: now) as work:
            with work.transaction() as c:
                for r in rows.values():
                    _insert(c, r)
                _insert_edges(c, rows)
            yield work

    def remember(self, name: str, content: str, *, key: str | None = None, kind: str = "fact",
                 tags: Iterable[str] = (), importance: float = 0.5, pinned: bool = False,
                 ttl_days: float | None = None, replaces: str | None = None) -> RememberResult:
        """Stage a normal remember (including supersession) without embeddings or reranking."""
        _name(name, main=False)
        if kind == "candidate" or (key or "").startswith("block."):
            raise ValueError("use the normal review or block commands for this write")
        with self.store.transaction() as c:
            rows = self._head(c, name, writable=True)
            if replaces and (replaces not in rows or rows[replaces]["kind"] == "candidate"
                             or (rows[replaces]["key"] or "").startswith("block.")):
                raise ValueError("replacement is not a writable branch memory")
            with self._worktree(rows, self.store.clock()) as work:
                result = work.remember(content, scope=self.scope, key=key, kind=kind, tags=tags,
                                       importance=importance, pinned=pinned, ttl_days=ttl_days, replaces=replaces)
                head = _rows(work._conn, self.scope)
                if any((r["key"] or "").startswith("block.") or r["kind"] == "candidate"
                       for r in _delta(rows, head).values()):
                    raise ValueError("use the normal review or block commands for this write")
                self._save(c, name, head)
        return result

    def recall(self, name: str, query: str = "", *, k: int = 8) -> list[Memory]:
        _name(name)
        if type(k) is not int or not 1 <= k <= 100:
            raise ValueError("recall k must be an integer from 1 to 100")
        with self.store._snapshot() as c:
            rows = self._head(c, name)
            now = self.store._read_time()
        if isinstance(query, str) and not query.strip():
            # Worktree rowids follow head order, which nsmallest preserves on ties.
            visible = (r for r in rows.values()
                       if r["scope"] == self.scope and r["source"] != NATIVE and _active(r, now))
            try:
                best = heapq.nsmallest(k, visible, key=lambda r: (-r["pinned"], -r["importance"], -r["updated_at"]))
                return [Memory.from_row(r) for r in best]
            except (KeyError, TypeError):
                # Let SQLite apply column defaults and type conversions to irregular snapshots.
                pass
        with self._worktree(rows, now) as work:
            return self._recall(work, query, k)

    def _recall(self, work, query, k):
        return work.recall(query, scope=self.scope, inherit=False, lexical_only=True, touch=False,
                           expand_entities=False, k=k)

    def diff(self, name: str) -> dict:
        """Report changes against the frozen fork point (not the parent's moving head)."""
        _name(name, main=False)
        with self.store._snapshot() as c:
            branch = self._branch(c, name)
            # fork() stores the same serialized snapshot in both columns.
            if branch["base"] == branch["head"]:
                return {"name": name, "parent": branch["parent"], "changes": []}
            base, head = json.loads(branch["base"]), json.loads(branch["head"])
        return {"name": name, "parent": branch["parent"],
                "changes": [{"id": i, "before": Memory.from_row(base[i]).to_dict(compact=True) if i in base else None,
                             "after": Memory.from_row(r).to_dict(compact=True) if r is not None else None}
                            for i, r in _delta(base, head).items()]}

    @staticmethod
    def _contradictions(target, delta, now):
        active = [r for r in target.values() if _active(r, now)]
        for i, incoming in delta.items():
            if incoming is None or not _active(incoming, now):
                continue
            for other in active:
                if other["id"] == i:
                    continue
                if ((incoming["key"] and incoming["key"] == other["key"])
                        or (incoming["kind"] == other["kind"] and claims.relation(
                            other["content"], incoming["content"], allow_cue_relaxation=False) == "correct")):
                    if not same_fact(other["content"], incoming["content"]):
                        yield {"incoming_id": i, "target_id": other["id"]}

    def _regressions(self, target, proposed, probes, now):
        def ranks(rows):
            with self._worktree(rows, now) as work:
                for p in probes:
                    ids = [m.id for m in self._recall(work, p.query, p.k)]
                    yield ids.index(p.expected_id) + 1 if p.expected_id in ids else None

        before, after = list(ranks(target)), list(ranks(proposed))
        return [{"probe": i, "expected_id": p.expected_id, "before": a, "after": b}
                for i, (p, a, b) in enumerate(zip(probes, before, after))
                if a is None or b is None or b > a]

    def merge(self, name: str, *, probes: Iterable[RecallProbe] = ()) -> dict:
        """Merge into the fork parent; blockers leave both the target and source unchanged."""
        _name(name, main=False)
        probes = tuple(probes)
        if len(probes) > 50 or any(not isinstance(p, RecallProbe) for p in probes):
            raise ValueError("merge accepts up to 50 RecallProbe objects")
        with self.store.transaction() as c:
            branch = self._branch(c, name, writable=True)
            if c.execute("SELECT 1 FROM memory_branches WHERE scope=? AND parent=? AND merged=0",
                         (self.scope, name)).fetchone():
                raise ValueError("merge or delete open child branches first")
            parent = branch["parent"]
            base, head = json.loads(branch["base"]), json.loads(branch["head"])
            target = self._head(c, parent, writable=True)
            delta = _delta(base, head)
            now = float(self.store.clock())
            conflicts = list(self._contradictions(target, delta, now))
            if conflicts:
                return {"status": "blocked", "reason": "contradiction", "conflicts": conflicts}
            stale = [i for i in delta if _semantic(target.get(i)) != _semantic(base.get(i))]
            stale.extend(sorted({dst for i, row in delta.items() if i not in target
                                 for dst, *_ in row.get(_EDGES, ()) if dst not in target and dst not in delta}))
            if parent == "main":
                stale.extend(sorted(self.store._tombstoned(c, (i for i in delta if i not in base and i not in stale))))
            if stale:
                return {"status": "blocked", "reason": "diverged", "ids": stale}
            occupied = {r["key"]: i for i, r in target.items()
                        if r["key"] and _active(delta.get(i, r), now)}
            duplicate_keys = [{"incoming_id": i, "target_id": occupied[r["key"]]}
                              for i, r in delta.items()
                              if i not in target and r["key"] in occupied and _active(r, now)]
            if duplicate_keys:
                return {"status": "blocked", "reason": "duplicate_key", "conflicts": duplicate_keys}
            if parent == "main":
                for i, row in delta.items():
                    prior = target.get(i)
                    row = delta[i] = dict(row)
                    if prior is None:
                        row.update(created_at=now, updated_at=now)
                        if _EDGES in row:
                            row[_EDGES] = [[dst, kind, weight, now] for dst, kind, weight, _ in row[_EDGES]]
                    else:
                        row.update({k: prior[k] for k in _ACCESS})
                        row["updated_at"] = max(now, prior["updated_at"] + 0.001)
                    if row["superseded_by"] and (prior is None or row["superseded_by"] != prior["superseded_by"]):
                        row["superseded_at"] = now
            proposed = {**target, **delta}
            if probes and (regressions := self._regressions(target, proposed, probes, now)):
                return {"status": "blocked", "reason": "recall_regression", "regressions": regressions}
            merge_id = uuid.uuid4().hex
            if parent == "main":
                self._apply_main(c, delta, target)
            else:
                self._save(c, parent, proposed)
            undo = {i: target.get(i) for i in delta}
            c.execute("INSERT INTO memory_branch_merges VALUES (?,?,?,?,?)",
                      (merge_id, self.scope, parent, _dump(undo), _digest(proposed)))
            c.execute("UPDATE memory_branches SET merged=1 WHERE scope=? AND name=?", (self.scope, name))
        if parent == "main" and self.store.embedder is not None:
            try:
                self._index_published(row for mid, row in delta.items() if mid not in target)
            except Exception as exc:
                log.warning("could not index published branch memories after merge %s: %s", merge_id, exc)
        return {"status": "merged", "merge_id": merge_id, "target": parent, "changed": len(delta)}

    def _index_published(self, rows):
        from .store import _session_id

        store = self.store
        if (encoder := store.embedder) is None:
            return
        for row in rows:
            mid = row["id"]
            sid = _session_id(json.loads(row["meta"])) if row["kind"] == "episode" else None

            def document():
                active, params = store._active_sql()
                found = store._q(
                    f"SELECT m.content FROM memories m WHERE m.id=? AND m.scope=? AND m.kind=?"
                    f" AND m.created_at=? AND m.meta=? AND {active}",
                    [mid, self.scope, row["kind"], row["created_at"], row["meta"], *params],
                )
                if not found or found[0]["content"] != row["content"]:
                    return None
                if sid is not None:
                    return store._episode_embedding_text(row["content"], self.scope, sid, row["created_at"],
                                                         memory_id=mid)
                return row["content"]

            with store._snapshot():
                text = document()
            if text is None or store.embedder is not encoder:
                continue
            vec = store._embed_one(text)
            if vec:
                with store.transaction() as c:
                    if document() == text and store.embedder is encoder:
                        c.execute("INSERT OR IGNORE INTO vectors(memory_id, model, vec) VALUES (?, ?, ?)",
                                  (mid, encoder.name, vec))

    def _apply_main(self, c, changes, current):
        for i, r in changes.items():
            if r is None:
                continue
            if i not in current:
                _insert(c, r)
                self.store._link_entities(c, i, r["content"], r["created_at"])
                self.store._link_relations(c, i, self.scope, r["kind"], r["content"],
                                           json.loads(r["meta"]), r["source"], r["created_at"])
            else:
                fields = [k for k in r if k not in _ACCESS and k != _EDGES and r[k] != current[i][k]]
                if fields:
                    if any(r[field] and field in fields for field in ("superseded_by", "deleted_at")):
                        self.store._invalidate_episode_successors(c, [i])
                    c.execute(f"UPDATE memories SET {', '.join(k + '=?' for k in fields)} WHERE id=?",
                              [*(r[k] for k in fields), i])
        _insert_edges(c, {i: row for i, row in changes.items() if i not in current})

    def _withdraw(self, c, inserted, undo, published):
        """Remove rolled-back rows from snapshots without deleting unrelated branch work."""
        withdrawn = set(inserted)
        ids = _dump(inserted)
        snapshots = c.execute("""
            SELECT name, base, head FROM memory_branches b WHERE scope=? AND (
                EXISTS (SELECT 1 FROM json_each(b.base) WHERE key IN (SELECT value FROM json_each(?)))
                OR EXISTS (SELECT 1 FROM json_each(b.head) WHERE key IN (SELECT value FROM json_each(?))))
        """, (self.scope, ids, ids)).fetchall()
        for branch in snapshots:
            base, head = json.loads(branch["base"]), json.loads(branch["head"])
            original_head = {mid: dict(row) for mid, row in head.items()}
            remaining_digest = _digest({mid: row for mid, row in head.items() if mid not in withdrawn})
            for rows in (base, head):
                for mid, before in undo.items():
                    row = rows.get(mid)
                    if before is None or row is None or row["superseded_by"] not in withdrawn:
                        continue
                    successor = row["superseded_by"]
                    superseded_at = row["superseded_at"]
                    seen = {mid}
                    while successor in withdrawn and successor in rows and successor not in seen:
                        seen.add(successor)
                        link = rows[successor]
                        successor, superseded_at = link["superseded_by"], link["superseded_at"]
                    row.update({k: v for k, v in _semantic(before).items() if row[k] == published[mid][k]})
                    if successor in rows and successor not in withdrawn and successor not in seen:
                        row.update(superseded_by=successor, superseded_at=superseded_at,
                                   updated_at=max(row["updated_at"], superseded_at or 0))
                    else:
                        row.update(superseded_by=before["superseded_by"], superseded_at=before["superseded_at"])
                for mid in withdrawn:
                    rows.pop(mid, None)
                _strip_edges(rows, withdrawn)
            c.execute("UPDATE memory_branches SET base=?, head=? WHERE scope=? AND name=?",
                      (_dump(base), _dump(head), self.scope, branch["name"]))
            if _digest(head) == remaining_digest:
                self._rebase_nested_undo(c, branch["name"], original_head, withdrawn)
        for merge in c.execute("SELECT id, undo FROM memory_branch_merges WHERE scope=? AND target!='main'",
                               (self.scope,)).fetchall():
            saved = json.loads(merge["undo"])
            if _strip_edges(saved, withdrawn):
                c.execute("UPDATE memory_branch_merges SET undo=? WHERE id=?", (_dump(saved), merge["id"]))

    def _rebase_nested_undo(self, c, target, rows, withdrawn):
        merges = c.execute("SELECT id, undo, after_digest FROM memory_branch_merges"
                           " WHERE scope=? AND target=? ORDER BY rowid DESC", (self.scope, target)).fetchall()
        digest = _digest(rows)
        for merge in merges:
            if merge["after_digest"] != digest:
                continue
            undo = json.loads(merge["undo"])
            if withdrawn.intersection(undo) or any(row and row["superseded_by"] in withdrawn
                                                   for row in undo.values()):
                break
            rebased = _digest({mid: row for mid, row in rows.items() if mid not in withdrawn})
            c.execute("UPDATE memory_branch_merges SET after_digest=? WHERE id=?", (rebased, merge["id"]))
            rows = _restore_rows(rows, undo)
            digest = _digest(rows)

    def rollback(self, merge_id: str) -> dict:
        """Undo a merge only while the target's exact scope has not changed since it."""
        with self.store.transaction() as c:
            merge = c.execute("SELECT * FROM memory_branch_merges WHERE scope=? AND id=?",
                              (self.scope, merge_id)).fetchone() if _installed(c) else None
            if merge is None:
                raise ValueError("unknown merge id")
            target = merge["target"]
            rows = self._head(c, target, writable=True)
            if _digest(rows) != merge["after_digest"]:
                return {"status": "blocked", "reason": "diverged"}
            undo = json.loads(merge["undo"])
            if target == "main":
                self._apply_main(c, undo, rows)
                inserted = [i for i, row in undo.items() if row is None]
                if inserted:
                    self._withdraw(c, inserted, undo, rows)
                    self.store._hard_delete(c, inserted, cascade=False)
            else:
                self._save(c, target, _restore_rows(rows, undo))
            c.execute("DELETE FROM memory_branch_merges WHERE id=?", (merge_id,))
            self.store._pending_scrub = True
            return {"status": "rolled_back", "merge_id": merge_id, "target": target, "changed": len(undo)}
