"""Local memory inspector: `teresis ui` (stdlib only, binds to 127.0.0.1).

The same owner-only interface can inspect a SQLite workspace or one trusted
native journal. Only load the corresponding storage modules.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import importlib.resources
import json
import math
import os
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, unquote, urlparse

from . import __version__, lessons as _lessons
from .diff import word_diff_html
from .http_guard import _MAX_BODY, _is_loopback, browser_allowed, json_content_type
from .secrets import redact_secrets
from .text import error_text

if TYPE_CHECKING:
    from .journal_memory import JournalMemory
    from .store import Memory, MemoryStore

_STUDIO = importlib.resources.files(__package__) / "studio"
_SCRIPT = "\n".join((_STUDIO / name).read_text(encoding="utf-8")
                    for name in ("studio.js", "editor.js", "goals.js", "views.js"))
_SCRIPT_HASH = base64.b64encode(hashlib.sha256(_SCRIPT.encode()).digest()).decode()
_STYLE = (_STUDIO / "studio.css").read_text(encoding="utf-8")
_STYLE_HASH = base64.b64encode(hashlib.sha256(_STYLE.encode()).digest()).decode()
_INDEX = ((_STUDIO / "index.html").read_text(encoding="utf-8")
          .replace("{{style}}", _STYLE).replace("{{script}}", _SCRIPT))
_ASSETS = {
    "teresis-mark.svg": "image/svg+xml", "teresis-lockup.svg": "image/svg+xml",
    "backdrop-day-640.webp": "image/webp",
    "allo.woff2": "font/woff2", "fragment-mono.woff2": "font/woff2",
    "cormorant-garamond.woff2": "font/woff2", "cormorant-garamond-italic.woff2": "font/woff2",
}


class _Conflict(Exception):
    """The inspector must refresh its view before retrying this action."""


def _memory_rows(store: MemoryStore, memories: list[Memory]) -> list[dict[str, Any]]:
    """Match receipt statuses with one clock and one support query for the entire page."""
    from . import blocks, decisions, provenance

    now = store._read_time()
    states = decisions.live_states(store, {m.scope for m in memories}, now=now, subjects=[m.id for m in memories])
    rows = []
    for m in memories:
        if m.deleted_at is not None:
            status = "forgotten"
        elif m.superseded_by is not None:
            status = "superseded"
        elif m.expires_at is not None and m.expires_at <= now:
            status = "expired"
        elif provenance.is_candidate(m.kind):
            status = "candidate"
        elif states.get(m.id) is False:
            status = "needs_recheck"
        else:
            status = "current"
        row = dict(m.to_dict(compact=True), revision=m.revision, status=status)
        if blocks.is_block(m):
            row["block"] = {"name": m.key[6:], "max_chars": blocks.budget(m.meta)}
        rows.append(row)
    return rows


def _query(raw: str) -> dict[str, str]:
    fields = parse_qs(raw, keep_blank_values=True)
    if "client" in fields or "client_id" in fields:
        raise ValueError("the local inspector does not accept a client identity")
    for name in ("scope", "id"):
        if len(fields.get(name, ())) > 1:
            raise ValueError(f"expected one {name}")
    return {key: values[0] for key, values in fields.items() if values[0]}


def _only_fields(data, *names):
    if data.keys() - set(names):
        raise ValueError("unexpected request field")


def _project_read(store, path, qs):
    scope = qs.get("scope")
    if path == "/api/ask":
        from . import dismissals
        from .answers import ask

        _only_fields(qs, "scope", "q", "limit", "budget")
        if scope and scope.strip("/") != scope:
            raise ValueError("expected one exact scope")
        with store._snapshot() as conn:
            if not scope:
                active, params = store._active_sql()
                scope = [r[0] for r in conn.execute(
                    f"SELECT DISTINCT m.scope FROM memories m WHERE {active} ORDER BY m.scope", params)]
            result = ask(store, qs.get("q", ""), scope=scope, inherit=False,
                         limit=int(qs.get("limit", 5)), budget_tokens=int(qs.get("budget", 800)))
            ids = {mid for pair in result["conflicts"] for mid in pair["ids"]}
            reviewed = {mid: store.get(mid) for mid in ids}
            for pair in result["conflicts"]:
                a, b = pair["ids"]
                pair["ask_token"] = dismissals.review_token(reviewed[a], reviewed[b])
            return result

    from . import brief

    project = store.project(scope)
    if path == "/api/goals":
        _only_fields(qs, "scope", "id")
        gid = qs.get("id")
        with store._snapshot():
            return {"goal": project.goal("show", id=gid), **project.goal("review", id=gid),
                    "queue": project.goal("queue", id=gid),
                    "history": project.goal("history", id=gid, latest=True, limit=12)}
    if qs.get("brief", "0") not in ("0", "1"):
        raise ValueError("brief must be 0 or 1")
    if path == "/api/changes":
        _only_fields(qs, "scope", "name", "limit", "offset", "brief")
        result = project.changes(qs.get("name"), limit=int(qs.get("limit", 20)), offset=int(qs.get("offset", 0)))
        render = brief.changes_markdown
    else:
        _only_fields(qs, "scope", "since", "limit", "brief")
        with store._snapshot():
            result = {**project.resume(since=qs.get("since"), limit=int(qs.get("limit", 5))), **project.checkpoints()}
        render = brief.resume_markdown
    if qs.get("brief") == "1":
        result["markdown"] = render(result)
    return result


def _sessions_read(store, qs):
    from . import sessions as _sess

    _only_fields(qs, "scope", "q", "ref", "before", "after", "limit")  # scope ignored: owner reads all
    _sess.refresh(store)
    limit = max(1, min(int(qs.get("limit", 20)), 50))
    with store._snapshot() as conn:
        installed = _sess._installed(conn)
    if not installed:
        return {"installed": False, "sessions": [], "hits": []}
    if qs.get("ref"):
        window = lambda v: max(0, min(int(v), 5000))
        return {**_sess.show(store, qs["ref"], before=window(qs.get("before", 3)),
                             after=window(qs.get("after", 3))), "installed": True}
    if qs.get("q", "").strip():
        return {"installed": True,
                "hits": _sess.search(store, qs["q"], limit=limit)}
    return {"installed": True, "sessions": _sess.recent(store, limit=limit)}


def _project_post(store, path, body):
    from . import restore

    project = store.project(body.get("scope"))
    if path == "/api/citations":
        from .citation_input import parse

        _only_fields(body, "scope", "text")
        return project.check_citations(parse(body.get("text")))
    operation = body.get("operation")
    if path == "/api/goals":
        if operation not in ("create", "edit", "pause", "activate", "close", "link", "transfer",
                             "progress", "steer", "choice", "learn", "approve", "reject", "revoke", "exclude",
                             "publish", "revert", "dismiss", "preview"):
            raise ValueError("unsupported Studio goal operation")
        return project.goal(operation, **{k: v for k, v in body.items() if k not in ("operation", "scope")})
    if path == "/api/checkpoints":
        _only_fields(body, "operation", "scope", "name")
        if operation == "save":
            return project.checkpoint(body.get("name"))
        if operation == "drop":
            return project.drop_checkpoint(body.get("name"))
        raise ValueError("choose save or drop")

    mid = body.get("id")
    if operation == "preview":
        _only_fields(body, "operation", "scope", "id")
        return project.preview_restore(mid)
    _only_fields(body, "operation", "scope", "id", "token")
    if operation != "apply":
        raise ValueError("choose preview or apply")
    token = body.get("token")
    if not isinstance(token, str) or not token:
        raise ValueError("apply requires a preview token")
    try:
        return project.restore(mid, token)
    except ValueError as exc:
        if str(exc) in (restore._STALE, restore._UNAVAILABLE):
            raise _Conflict(restore._STALE) from exc
        raise


def _version_rows(store, mid, window=None):
    from . import predecessors

    if window is not None and not 1 <= window <= 50:
        raise ValueError("window must be between 1 and 50")
    path = store.history(mid, window=window + 1 if window else None) if mid else []
    if not path:
        return [], None, None
    merges = predecessors.merge_counts(store, (m.id for m in path))
    center = next(i for i, m in enumerate(path) if m.id == mid)
    start = max(0, center - window) if window else 0
    end = min(len(path), center + window + 1) if window else len(path)
    older = path[start - 1].id if start else None
    newer = path[end].id if end < len(path) else None
    # A merge has several histories. Show the chosen path up to it, never
    # present an arbitrary input as the only earlier value of the result.
    for i in range(start, center + 1):
        if path[i].id in merges:
            start, older = i, None
    rows = _memory_rows(store, path[start:end])
    for row in rows:
        if row["id"] in merges:
            row["parent_count"] = merges[row["id"]]
    return rows, older, newer


def _browse(store, qs, limit, offset, *, timeline=False):
    from .store import Memory

    order = "m.created_at DESC" if timeline else "m.pinned DESC, m.updated_at DESC"
    with store._snapshot() as conn:
        where, params = store._active_sql() if qs.get("active") == "1" else ("m.deleted_at IS NULL", [])
        # ix_mem_timeline starts with scope and omits superseded rows. Studio
        # includes history, so check for it in the same snapshot as the page.
        if (timeline and qs.get("scope") and qs.get("active") != "1"
                and not qs.get("kind") and not qs.get("q", "").strip()):
            if not conn.execute("SELECT 1 FROM memories WHERE superseded_by IS NOT NULL LIMIT 1").fetchone():
                where += " AND m.superseded_by IS NULL"
        for field in ("scope", "kind"):
            if qs.get(field):
                where += f" AND m.{field} = ?"
                params.append(qs[field])
        if q := qs.get("q", "").strip():
            where += (" AND (instr(lower(m.content), lower(?)) OR instr(lower(m.key), lower(?))"
                      " OR instr(lower(m.id), lower(?)))")
            params.extend([q, q, q])
        rows = conn.execute(
            f"SELECT * FROM memories m WHERE {where} ORDER BY {order}, m.id DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        )
        items = _memory_rows(store, [Memory.from_row(r) for r in rows])
        total = None
        if qs.get("page") == "1":
            total = conn.execute(f"SELECT count(*) FROM memories m WHERE {where}", params).fetchone()[0]
    return items, total


def _list_items(store, path, qs):
    from . import dismissals, review as _review

    browse = path in ("/api/memories", "/api/timeline")
    limit = max(0, min(int(qs.get("limit", 100 if browse else 500)), 500))
    offset = int(qs.get("offset", 0))
    if not 0 <= offset < 2**63:
        raise ValueError("offset must be a nonnegative integer")
    scope, kind = qs.get("scope"), qs.get("kind")
    q = qs.get("q", "").strip().casefold()

    def found(*values):
        return not q or any(q in value.casefold() for value in values if isinstance(value, str))

    if browse:
        timeline = path == "/api/timeline"
        if timeline and qs.get("page") != "1":
            events, _ = _browse(store, qs, max(1, limit), offset, timeline=True)
            return {"events": events}
        items, total = _browse(store, qs, limit, offset, timeline=timeline)
    elif path == "/api/review":
        with store._snapshot():
            queue = _review.queue(store, allowed=(lambda s: s == scope) if scope else None)
        rows = [r for r in queue if (not kind or kind in (r["kind"], r["intended_kind"]))
                and found(r["content"], r["id"], r["scope"], r["source"], r["intended_kind"],
                          *(value for _, value in r.get("lesson_fields", ())))]
        items, total = rows[offset:offset + limit], len(rows)
    else:
        def matches(m):
            return (not kind or kind == m.kind) and found(
                _lessons.summary(m.content, m.kind, m.meta), m.id, m.scope, m.key, m.kind, *m.tags)

        with store._snapshot():
            options = dict(limit=limit, offset=offset, matches=matches if q or kind else None)
            state = qs.get("state", "open")
            if state == "kept":
                kept, total = dismissals.page(store, scope, **options)
                pairs = [({"dismissed_at": p.dismissed_at, "token": p.token}, p.newer, p.older) for p in kept]
            elif state == "open":
                active, total = store.conflict_page(scope, **options)
                pairs = [({"similarity": score}, a, b) for score, a, b in active]
            else:
                raise ValueError("expected open or kept")
            members = {m.id: m for _, newer, older in pairs for m in (newer, older)}
            shown = {r["id"]: r for r in _memory_rows(store, list(members.values()))}
            items = [{**fields, "newer": shown[newer.id], "older": shown[older.id]}
                     for fields, newer, older in pairs]
    if qs.get("page") != "1":
        return items
    end = offset + len(items)
    more = end < total and limit > 0
    return {"items": items, "total": total, "more": more, "next_offset": end if more else None}


# Request fields of the wrong type raise ValueError, which the POST handler answers with HTTP 400.
def _string(value: Any, name: str) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value


def _importance(value: Any) -> float:
    try:
        out = float(value)
    except (TypeError, OverflowError):
        raise ValueError("importance must be a number") from None
    if not math.isfinite(out):
        raise ValueError("importance must be a finite number")
    return min(1.0, max(0.0, out))


def _tags(value: Any) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
        raise ValueError("tags must be a list of strings")
    return value


def _save_block(store, body):
    _only_fields(body, "scope", "name", "content", "max_chars", "append", "expect_new", "expected_revision")
    scope = _string(body.get("scope"), "scope")
    if not scope or scope.strip("/") != scope:
        raise ValueError("choose one exact scope")
    expected = _string(body.get("expected_revision"), "expected_revision")
    creating = body.get("expect_new", False)
    if not creating and (not expected or not expected.strip()):
        raise ValueError("provide the revision to edit or choose a new name")
    if creating and "expected_revision" in body:
        raise ValueError("use either expect_new or expected_revision")
    saved = store.set_block(
        body.get("name"), body.get("content"), scope=scope, max_chars=body.get("max_chars"),
        append=body.get("append", False), expect_new=creating, expected_revision=expected,
        meta={"origin": "user-explicit-tool", "trust": "human"},
    )
    return {"block": saved}


def _create_memory(store, body):
    expect_new = body.get("expect_new", False)
    if not isinstance(expect_new, bool):
        raise ValueError("expect_new must be a boolean")
    content = _string(body.get("content"), "content") or ""
    scope = (_string(body.get("scope"), "scope") or "").strip("/") or "global"
    key = _string(body.get("key"), "key") or None
    if key and key.startswith("block."):
        raise ValueError("open Blocks to create a named block")
    options = dict(
        scope=scope, key=key, kind=_string(body.get("kind"), "kind") or "fact",
        importance=0.5 if body.get("importance") is None else _importance(body["importance"]),
        pinned=bool(body.get("pinned")), tags=() if body.get("tags") is None else _tags(body["tags"]),
        meta={"origin": "user-explicit-tool", "trust": "human"},
    )
    if not expect_new:
        return store.remember(content, **options)
    store.project(scope)  # Conditional creates must be addressable from Resume.
    # Check the same normalized scope and scrubbed key remember() will write.
    with store.transaction() as conn:
        active, params = store._active_sql()
        if key and conn.execute(f"SELECT 1 FROM memories m WHERE m.scope=? AND m.key=? AND {active} LIMIT 1",
                                [scope, redact_secrets(key)[0], *params]).fetchone():
            raise _Conflict("this key is already in use in this scope")
        result = store.remember(content, **options)
        if result.replaced:
            raise _Conflict("this would replace an existing memory. Edit that memory or choose a different key")
        if result.status == "duplicate":
            raise _Conflict("this memory already exists. Find it in Browse to make changes")
        return result


def _update_memory(store, mid, body, *, pin=False):
    from . import blocks

    expected = _string(body.get("expected_revision"), "expected_revision")
    changes: dict[str, Any] = {}
    content = None
    if pin:
        changes["pinned"] = bool(body.get("pinned", True))
    else:
        content = _string(body.get("content"), "content")
        if body.get("importance") is not None:
            changes["importance"] = _importance(body["importance"])
        if body.get("pinned") is not None:
            changes["pinned"] = bool(body["pinned"])
        if body.get("tags") is not None:
            changes["tags"] = _tags(body["tags"])
    current = store.get(mid)
    if current and blocks.is_block(current):
        raise ValueError("use Edit block to change this pinned memory")
    if expected is not None and (current is None or current.retired or
                                 (current.expires_at is not None and current.expires_at <= store.clock())):
        raise _Conflict("this memory is no longer active")
    if (content is not None and current is not None
            and content.strip() != _lessons.summary(current.content, current.kind, current.meta)):
        changes["meta"] = {"origin": "user-explicit-tool", "trust": "human"}
    try:
        return store.update(mid, content, expected_revision=expected, **changes)
    except KeyError as exc:
        if expected is not None:
            raise _Conflict("this memory is no longer active") from exc
        raise


def make_handler(store: MemoryStore | JournalMemory, token: str | None = None, *, demo: bool = False):
    native = getattr(store, "native_journal", False)
    if native:
        from . import ui_agent
        from .journal_memory import JournalConflict

        conflicts = (JournalConflict,)
        stale = ()
    else:
        from . import blocks, checkpoints, clients, dismissals, provenance, review as _review
        from .receipt import receipt
        from .store import AmbiguousKey, RevisionConflict

        conflicts = (_Conflict, AmbiguousKey, blocks.BlockConflict)
        stale = (RevisionConflict,)

    class Handler(BaseHTTPRequestHandler):
        server_version = f"teresis-ui/{__version__}"
        protocol_version = "HTTP/1.1"
        # Send the journal body promptly even while the client is acknowledging headers.
        disable_nagle_algorithm = native

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet by default
            if os.environ.get("TERESIS_UI_VERBOSE"):
                super().log_message(fmt, *args)

        # -- helpers ------------------------------------------------------
        def _send(self, code: int, body: bytes, ctype: str, *, compress: bool = False) -> None:
            # Only opt in for large scope lists. Browsers advertise gzip as a bare token.
            vary = compress and len(body) >= 4096
            encoded = vary and "gzip" in {
                item.strip().lower() for item in self.headers.get("Accept-Encoding", "").split(",")
            }
            if encoded:
                body = gzip.compress(body, compresslevel=1)
            self.send_response(code)
            if vary:
                self.send_header("Vary", "Accept-Encoding")
            if encoded:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "private, max-age=3600" if ctype in _ASSETS.values() else "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if self.command == "POST" and code >= 400:
                # The early guards can refuse a request before consuming the body.
                self.send_header("Connection", "close")
            if ctype.startswith("text/html"):
                self.send_header("Content-Security-Policy",
                                 f"default-src 'self'; script-src 'sha256-{_SCRIPT_HASH}'; style-src 'sha256-{_STYLE_HASH}'; "
                                 "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data: Any, code: int = 200, *, compress: bool = False) -> None:
            self._send(code, json.dumps(data, default=str).encode(), "application/json; charset=utf-8",
                       compress=compress)

        def _error(self, code: int, msg: str) -> None:
            self._json({"error": msg}, code)

        def _authorized(self) -> bool:
            if not token:
                return True
            header = self.headers.get("Authorization", "")
            return hmac.compare_digest(header.removeprefix("Bearer ").strip().encode(), token.encode())

        def _local(self) -> bool:
            origin = self.headers.get("Origin")
            return browser_allowed(self.headers) and (
                not origin or origin.casefold() == f"http://{self.headers['Host']}".casefold())

        def _body(self, length: int) -> dict[str, Any]:
            try:
                data = json.loads(self.rfile.read(length) if length else b"{}")
            except (ValueError, RecursionError):
                raise ValueError("expected a JSON object") from None
            if not isinstance(data, dict):
                raise ValueError("expected a JSON object")
            return data

        # -- routes -------------------------------------------------------
        def do_GET(self) -> None:  # noqa: N802
            if not self._local():
                return self._error(403, "same-origin loopback clients only")
            url = urlparse(self.path)
            path = url.path
            if path.startswith("/api/") and not self._authorized():
                return self._error(401, "missing or bad TERESIS_UI_TOKEN")
            try:
                qs = _query(url.query) if path.startswith("/api/") else {}
                scope = qs.get("scope")
                if path in ("/", "/index.html"):
                    html = _INDEX.replace("<body>", '<body data-journal="true">', 1) if native else _INDEX
                    self._send(200, html.encode(), "text/html; charset=utf-8")
                elif path.startswith("/studio/") and (asset := path.removeprefix("/studio/")) in _ASSETS:
                    self._send(200, (_STUDIO / asset).read_bytes(), _ASSETS[asset])
                elif native:
                    result = ui_agent.read(store, path, qs)
                    if result is None:
                        return self._error(404, "not found")
                    self._json(result)
                elif path == "/api/stats":
                    self._json({**store.stats(), "review": len(_review.queue(store)), "version": __version__, "demo": demo})
                elif path in ("/api/resume", "/api/changes", "/api/ask", "/api/goals"):
                    self._json(_project_read(store, path, qs))
                elif path in ("/api/memories", "/api/timeline", "/api/review", "/api/conflicts"):
                    self._json(_list_items(store, path, qs))
                elif path == "/api/sessions":
                    self._json(_sessions_read(store, qs))
                elif path == "/api/blocks":
                    self._json({"blocks": store.list_blocks(scope)})
                elif path == "/api/graph":
                    q = qs.get("q", "").strip().lower()
                    limit = max(1, min(int(qs.get("limit", 50)), 200))
                    active, aparams = store._active_sql("m")
                    scope_sql, sparams = store._scope_filter(scope or None, bool(scope))
                    explicit_expr = "max(me.explicit)" if store._link_explicit else "0"
                    if q:
                        like = f"%{q}%"
                        ent_rows = store._q(
                            f"SELECT e.key, e.name, e.kind, {explicit_expr} AS explicit, count(me.memory_id) AS mentions, count(me.memory_id) AS memories"
                            " FROM entities e JOIN memory_entities me ON me.entity_key=e.key"
                            f" JOIN memories m ON m.id=me.memory_id WHERE {active} AND {scope_sql}"
                            " AND (lower(e.name) LIKE ? OR lower(e.key) LIKE ? OR lower(m.content) LIKE ?)"
                            " GROUP BY e.key ORDER BY memories DESC, e.key LIMIT ?",
                            [*aparams, *sparams, like, like, like, limit],
                        )
                    else:
                        ent_rows = store._q(
                            f"SELECT e.key, e.name, e.kind, {explicit_expr} AS explicit, count(me.memory_id) AS mentions, count(me.memory_id) AS memories"
                            " FROM entities e JOIN memory_entities me ON me.entity_key=e.key"
                            f" JOIN memories m ON m.id=me.memory_id WHERE {active} AND {scope_sql}"
                            " GROUP BY e.key ORDER BY memories DESC, e.key LIMIT ?",
                            [*aparams, *sparams, limit],
                        )
                    ents = [dict(r) for r in ent_rows]
                    rels = store.relations(scope or None, inherit=bool(scope), limit=500 if q else limit)
                    if q:
                        rels = [r for r in rels if q in f"{r['subject']} {r['predicate']} {r['object']}".lower()][:limit]
                    self._json({"entities": ents, "relations": rels})
                elif path == "/api/scopes":
                    with store._snapshot() as conn:
                        counts = dict(conn.execute(
                            "SELECT scope, count(*) AS n FROM memories WHERE deleted_at IS NULL"
                            " GROUP BY scope ORDER BY n DESC, scope"))
                        for name in checkpoints.saved_scopes(store):
                            counts.setdefault(name, 0)
                        from . import goals
                        if goals.installed(conn):
                            for row in conn.execute("SELECT DISTINCT scope FROM goals WHERE status!='closed'"):
                                counts.setdefault(row[0], 0)
                    choices = [{"scope": name, "n": n} for name, n in counts.items()]
                    for choice in choices:
                        if not clients.is_project_scope(choice["scope"]):
                            choice["resumable"] = False
                    self._json(choices, compress=True)
                elif path == "/api/predecessors":
                    _only_fields(qs, "id", "scope", "limit", "offset")
                    offset = int(qs.get("offset", 0))
                    try:
                        with store._snapshot():
                            rows, total = store.predecessors(qs.get("id"), scope=scope,
                                                            limit=int(qs.get("limit", 20)), offset=offset)
                            items = _memory_rows(store, rows)
                    except KeyError:
                        return self._error(404, "no such memory")
                    end = offset + len(items)
                    self._json({"items": items, "total": total, "more": end < total,
                                "next_offset": end if end < total else None})
                elif path.startswith("/api/memories/"):
                    window = int(qs["window"]) if "window" in qs else None
                    self._memory_detail(unquote(path.rsplit("/", 1)[-1]), window)
                elif path == "/api/recall":
                    kind = qs.get("kind")
                    limit = min(int(qs.get("limit", 25)), 100)
                    with store._snapshot():
                        mems = store.recall(qs.get("q", ""), scope=scope, k=limit,
                                            kinds=[kind] if kind else None, touch=False)
                        result = _memory_rows(store, mems)
                    self._json(result)
                elif path == "/api/entities":
                    limit = min(int(qs.get("limit", 50)), 200)
                    if scope:
                        rows = store._q(
                            "SELECT e.key, e.name, e.kind, e.explicit, count(me.memory_id) AS mentions, count(me.memory_id) AS memories"
                            " FROM entities e JOIN memory_entities me ON me.entity_key=e.key"
                            " JOIN memories m ON m.id=me.memory_id"
                            " WHERE m.scope = ? AND m.deleted_at IS NULL"
                            " GROUP BY e.key ORDER BY memories DESC, e.key LIMIT ?",
                            [scope, limit],
                        )
                        self._json([dict(r) for r in rows])
                    else:
                        self._json(store.top_entities(limit=limit))
                else:
                    self._error(404, "not found")
            except Exception as exc:  # keep the UI alive on a bad query
                self._error(400, error_text(exc))

        def do_POST(self) -> None:  # noqa: N802
            if not self._local():
                return self._error(403, "same-origin loopback clients only")
            if not self._authorized():
                return self._error(401, "missing or bad TERESIS_UI_TOKEN")
            if not json_content_type(self.headers):
                return self._error(415, "Content-Type must be application/json")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._error(400, "bad Content-Length")
            if length < 0:
                return self._error(400, "bad Content-Length")
            if length > _MAX_BODY:
                return self._error(413, "body too large")
            url = urlparse(self.path)
            path = url.path
            try:
                body = self._body(length)
                if native:
                    if url.query:
                        raise ValueError("put the request fields in the JSON body")
                    result = ui_agent.write(store, path, body)
                    if result is None:
                        return self._error(404, "not found")
                    return self._json(result)
                if path == "/api/sessions/index":
                    if url.query:
                        raise ValueError("put the request fields in the JSON body")
                    _only_fields(body)
                    if demo:
                        raise PermissionError("the practice project already has sample sessions")
                    from . import sessions as _sess
                    return self._json(_sess.sync(store))
                if path in ("/api/checkpoints", "/api/restore", "/api/citations", "/api/blocks", "/api/goals"):
                    if url.query:
                        raise ValueError("put the request fields in the JSON body")
                    if path == "/api/blocks":
                        return self._json(_save_block(store, body))
                    return self._json(_project_post(store, path, body))
                if path.startswith("/api/memories/") and path.endswith("/promote"):
                    mid = unquote(path[len("/api/memories/"):-len("/promote")])
                    try:
                        revision = _string(body.get("expected_revision"), "expected_revision")
                        with store.transaction():
                            mem = store.get(mid)
                            if mem is None or mem.retired:
                                raise KeyError("no active memory")
                            if not provenance.needs_review(mem.kind, mem.meta, mem.source):
                                raise _Conflict("memory is not awaiting review")
                            promoted = _review.promote(store, mid, by="ui-review", expected_revision=revision)
                    except KeyError as exc:
                        return self._error(404, error_text(exc))
                    return self._json(_memory_rows(store, [promoted])[0])
                if path == "/api/conflicts/reopen":
                    if url.query:
                        raise ValueError("put the request fields in the JSON body")
                    _only_fields(body, "a", "b", "token")
                    if not dismissals.reopen(store, body.get("a"), body.get("b"), body.get("token")):
                        raise _Conflict("This pair changed. Refresh the kept pairs before reopening.")
                    return self._json({"reopened": True})
                if path in ("/api/conflicts/keep", "/api/conflicts/dismiss"):
                    keep, other = str(body.get("keep") or ""), str(body.get("other") or "")
                    action = "dismiss" if path.endswith("/dismiss") else "keep"
                    expected = [_string(body.get(field), field)
                                for field in ("expected_keep_revision", "expected_other_revision")]
                    try:
                        with store.transaction():
                            reviewed = []
                            for mid, revision in zip((keep, other), expected):
                                if revision is None and "ask_token" not in body:
                                    continue
                                mem = store.get(mid)
                                if (mem is None or mem.retired or mem.revision != revision
                                        or (mem.expires_at is not None and mem.expires_at <= store.clock())):
                                    raise _Conflict("memory changed, reload conflicts")
                                reviewed.append(mem)
                            if "ask_token" in body:
                                from .answers import still_competing

                                if (body["ask_token"] != dismissals.review_token(*reviewed)
                                        or not still_competing(store, *reviewed)):
                                    raise _Conflict("These sources changed. Ask again before choosing.")
                            elif action == "keep" and any(expected) and store.conflict_dismissed(keep, other):
                                raise _Conflict("this pair was already dismissed. Refresh the conflict list")
                            res = store.resolve_conflict(keep, other, action=action)
                    except KeyError as exc:
                        return self._error(404, str(exc).strip("'\""))
                    except ValueError as exc:
                        msg = str(exc)
                        return self._error(409 if "different scopes" in msg else 404, msg)
                    if action == "dismiss":
                        return self._json({"dismissed": res["dismissed"]})
                    if not res["changed"]:
                        return self._error(409, "memory changed; reload conflicts")
                    return self._json({"kept": keep, "superseded": other})
                if path.startswith("/api/memories/") and path.endswith("/pin"):
                    mid = unquote(path[len("/api/memories/"):-len("/pin")])
                    return self._json(_update_memory(store, mid, body, pin=True).to_dict())
                if path.startswith("/api/memories/") and path.endswith("/forget"):
                    mid = unquote(path[len("/api/memories/"):-len("/forget")])
                    removed = store.forget(mid, hard=bool(body.get("hard")),
                                           expected_revision=body.get("expected_revision"))
                    if not removed:
                        return self._error(404, f"no memory {mid!r}")
                    return self._json({"removed": removed})
                if path.startswith("/api/memories/"):
                    mid = unquote(path[len("/api/memories/"):])
                    return self._json(_update_memory(store, mid, body).to_dict())
                if path == "/api/memories":
                    return self._json(_create_memory(store, body).to_dict())
                self._error(404, "not found")
            except conflicts as exc:
                self._error(409, str(exc))
            except stale:
                self._error(409, "memory changed since it was reviewed")
            except PermissionError as exc:
                self._error(403, error_text(exc))
            except (KeyError, ValueError) as exc:
                self._error(400, error_text(exc))
            except Exception as exc:
                self._error(500, error_text(exc))

        def _memory_detail(self, mid: str, window: int | None) -> None:
            with store._snapshot():
                history, older_id, newer_id = _version_rows(store, mid, window)
                if history:
                    memory = next(r.copy() for r in history if r["id"] == mid)
                    entities = store.entities_for(mid)
                    try:
                        why = receipt(store, mid)
                    except (OSError, ValueError, OverflowError):
                        # An imported timestamp can fall outside the platform's calendar range.
                        why = None
            if not history:
                return self._error(404, "no such memory")
            for older, newer in zip(history, history[1:]):
                if "parent_count" not in newer:
                    # The compact projection strips the indexed lesson procedure from both sides.
                    newer["diff_html"] = word_diff_html(older["content"], newer["content"])
            self._json({"memory": memory, "entities": entities, "history": history, "receipt": why,
                        "older_id": older_id, "newer_id": newer_id})

    return Handler


def serve(store: MemoryStore | JournalMemory, *, host: str = "127.0.0.1", port: int = 7878,
          open_browser: bool = True, demo: bool = False) -> None:
    """Serve the inspector until interrupted."""
    token = os.environ.get("TERESIS_UI_TOKEN") or None
    if not _is_loopback(host) and not token:
        raise ValueError("refusing to bind non-loopback host without TERESIS_UI_TOKEN")
    httpd = ThreadingHTTPServer((host, port), make_handler(store, token, demo=demo))
    url = f"http://{host}:{httpd.server_address[1]}/"
    print(f"teresis ui on {url}  (db: {store.path})", flush=True)
    if demo:
        print("Practice project. Changes disappear when Studio closes.", flush=True)
    waiting = 0
    if not getattr(store, "native_journal", False):
        from . import review as _review

        _review.prepare_index(store)
        waiting = len(_review.queue(store))
    if waiting:
        noun = "memory" if waiting == 1 else "memories"
        print(f"{waiting} {noun} awaiting review — open the Review lane", flush=True)
    if token:
        print("TERESIS_UI_TOKEN is set: the API needs `Authorization: Bearer <token>`", flush=True)
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
