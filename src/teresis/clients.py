"""Owner-managed access for other agents' clients: who may read or write which scopes.

The owner registers a client id and grants it scopes from the CLI (``teresis clients``). A client
is held to its grants only when the launch says who it is, in configuration the owner writes:

- MCP over stdio: ``teresis serve --client <id>`` in that agent's MCP server entry.
- Hermes: ``plugins.teresis.client: <id>`` in that profile's config.

The MCP ``clientInfo.name`` and any ``agent`` argument are labels a client picks for itself; they
never select grants. Grants are read again on every tool call and hook, so a revoke applies to the
next call without a restart. A client id that is not registered, or has no grants left, can read
and write nothing.

Limits: this is enforcement at the Teresis entry points, inside one OS account. A process running
as the owner's OS user can still open the SQLite file directly or edit its own launch config;
Teresis cannot stop that. The local HTTP API has one shared token and no per-client identity, so
it is not covered. Grants live in local tables that sync and export do not carry.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cached_property
from typing import Any

_ID = re.compile(r"^[a-z0-9][a-z0-9._:/-]{0,63}$")
_SCOPE = re.compile(r"^[\w.@:-]+(?:/[\w.@:%-]+)*$")
ACCESS = ("read", "write")


class UnknownClient(PermissionError):
    pass


def clean_id(client: str) -> str:
    c = str(client or "").strip().lower()
    if not _ID.match(c):
        raise ValueError("client id: 1-64 chars of a-z, 0-9, . _ : / - (starting with a letter or digit)")
    return c


def clean_scope(scope: str) -> str:
    s = (str(scope or "").strip().strip("/") or "global")
    if not _SCOPE.match(s):
        raise ValueError(f"not a scope: {scope!r}")
    return s


def is_project_scope(scope: str) -> bool:
    """True for a single project path that needs no normalization."""
    return isinstance(scope, str) and len(scope) <= 512 and _SCOPE.fullmatch(scope) is not None


def _covers(granted: str, scope: str) -> bool:
    return scope == granted or scope.startswith(granted + "/")


@dataclass(frozen=True)
class Grants:
    """A snapshot of one client's grants. ``write`` implies read."""
    client: str
    read: tuple[str, ...] = ()
    write: tuple[str, ...] = ()
    known: bool = True

    @cached_property
    def _readable(self) -> frozenset[str]:
        return frozenset(self.write + self.read)

    def can_read(self, scope: Any) -> bool:
        if not isinstance(scope, str):
            return False
        s = scope.strip().strip("/") or "global"
        readable = self._readable
        # Avoid quadratic prefix copying for unusually long, deeply nested paths.
        if len(s) > 512:
            return any(_covers(g, s) for g in readable)
        while True:
            if s in readable:
                return True
            s, sep, _ = s.rpartition("/")
            if not sep:
                return False

    def can_write(self, scope: Any) -> bool:
        if not isinstance(scope, str):
            return False
        s = scope.strip().strip("/") or "global"
        return any(_covers(g, s) for g in self.write)

    @property
    def scopes(self) -> list[str]:
        """Granted scopes, writable ones first (the first is the default write scope)."""
        return list(dict.fromkeys((*self.write, *self.read)))


def _has_tables(store) -> bool:
    return bool(store._q("SELECT 1 FROM sqlite_master WHERE type='table' AND name='client_grants'"))


def _ensure(store) -> None:
    with store._write() as con:
        con.execute("CREATE TABLE IF NOT EXISTS clients (id TEXT PRIMARY KEY, created_at REAL NOT NULL, "
                    "note TEXT)")
        con.execute("CREATE TABLE IF NOT EXISTS client_grants (client TEXT NOT NULL, scope TEXT NOT NULL, "
                    "access TEXT NOT NULL CHECK (access IN ('read', 'write')), granted_at REAL NOT NULL, "
                    "PRIMARY KEY (client, scope))")


def load(store, client: str) -> Grants:
    """The client's current grants. Raises UnknownClient if the id is not registered."""
    c = clean_id(client)
    if not _has_tables(store) or not store._q("SELECT 1 FROM clients WHERE id=?", [c]):
        raise UnknownClient(f"client {c!r} is not registered; the owner adds it with: teresis clients grant {c} <scope>")
    rows = store._q("SELECT scope, access FROM client_grants WHERE client=? ORDER BY granted_at, scope", [c])
    return Grants(c, read=tuple(r["scope"] for r in rows if r["access"] == "read"),
                  write=tuple(r["scope"] for r in rows if r["access"] == "write"))


def load_or_deny(store, client: str) -> Grants:
    """Like ``load``, but an unknown client gets an empty snapshot (nothing allowed)."""
    try:
        return load(store, client)
    except UnknownClient:
        return Grants(str(client), known=False)


def grant(store, client: str, scope: str, *, write: bool = False, note: str | None = None) -> dict[str, Any]:
    """Register ``client`` if needed and give it read (or read+write) on ``scope`` and its children."""
    c, s = clean_id(client), clean_scope(scope)
    _ensure(store)
    now = store.clock()
    with store._write() as con:
        con.execute("INSERT INTO clients (id, created_at, note) VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                    "note=COALESCE(excluded.note, clients.note)", [c, now, note])
        con.execute("INSERT INTO client_grants (client, scope, access, granted_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(client, scope) DO UPDATE SET access=excluded.access, granted_at=excluded.granted_at",
                    [c, s, "write" if write else "read", now])
    return show(store, c)


def revoke(store, client: str, scope: str | None = None) -> int:
    """Remove one scope grant, or every grant when ``scope`` is None. The client stays registered,
    so a launch that names it gets nothing rather than falling back to unrestricted access."""
    c = clean_id(client)
    if not _has_tables(store):
        return 0
    with store._write() as con:
        if scope is None:
            return con.execute("DELETE FROM client_grants WHERE client=?", [c]).rowcount
        return con.execute("DELETE FROM client_grants WHERE client=? AND scope=?", [c, clean_scope(scope)]).rowcount


def remove(store, client: str) -> bool:
    """Forget the client and its grants. A launch that still names it is refused."""
    c = clean_id(client)
    if not _has_tables(store):
        return False
    with store._write() as con:
        con.execute("DELETE FROM client_grants WHERE client=?", [c])
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='checkpoints'").fetchone():
            con.execute("DELETE FROM checkpoints WHERE client=?", [c])
        return con.execute("DELETE FROM clients WHERE id=?", [c]).rowcount > 0


def list_clients(store) -> list[dict[str, Any]]:
    if not _has_tables(store):
        return []
    return [show(store, r["id"]) for r in store._q("SELECT id FROM clients ORDER BY id")]


def show(store, client: str) -> dict[str, Any]:
    """Grants, plus how many current memories this client wrote through an attested launch, by scope."""
    g = load(store, client)
    row = store._q("SELECT created_at, note FROM clients WHERE id=?", [g.client])[0]
    wrote = store._q("SELECT scope, count(*) n FROM memories WHERE json_extract(meta, '$.client') = ? "
                     "AND deleted_at IS NULL AND superseded_by IS NULL GROUP BY scope ORDER BY scope", [g.client])
    return {"client": g.client, "created_at": row["created_at"], "note": row["note"],
            "grants": [{"scope": s, "access": "write" if s in g.write else "read"} for s in g.scopes],
            "written": {r["scope"]: r["n"] for r in wrote}}


def fmt(info: dict[str, Any]) -> str:
    lines = [f"{info['client']}" + (f"  ({info['note']})" if info.get("note") else "")]
    if not info["grants"]:
        lines.append("  no grants: reads and writes nothing")
    for gr in info["grants"]:
        lines.append(f"  {gr['access']:<5} {gr['scope']}")
    if info["written"]:
        lines.append("  wrote: " + ", ".join(f"{s} ({n})" for s, n in info["written"].items()))
    return "\n".join(lines)
