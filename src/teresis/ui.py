"""Local memory inspector: `teresis ui` (stdlib only, binds to 127.0.0.1).

Read-mostly single-page app over the same SQLite file every agent uses: browse scopes,
search with the real recall engine, open a memory to see its versions and entities, and
pin / edit / forget without touching sqlite3 by hand.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import importlib.resources
import json
import math
import os
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from . import __version__
from . import lessons as _lessons
from . import review as _review
from .diff import word_diff_html
from .http import _MAX_BODY, _is_loopback, browser_allowed, json_content_type
from .text import error_text
from .store import MemoryStore, RevisionConflict

_STUDIO = importlib.resources.files(__package__) / "studio"
_SCRIPT = (_STUDIO / "studio.js").read_text(encoding="utf-8")
_SCRIPT_HASH = base64.b64encode(hashlib.sha256(_SCRIPT.encode()).digest()).decode()
_INDEX = ((_STUDIO / "index.html").read_text(encoding="utf-8")
          .replace("{{style}}", (_STUDIO / "studio.css").read_text(encoding="utf-8"))
          .replace("{{script}}", _SCRIPT))
_ASSETS = {
    "teresis-mark.svg": "image/svg+xml", "teresis-lockup.svg": "image/svg+xml",
    "backdrop-day-640.webp": "image/webp", "still-faq-640.webp": "image/webp",
    "allo.woff2": "font/woff2", "fragment-mono.woff2": "font/woff2",
    "cormorant-garamond.woff2": "font/woff2", "cormorant-garamond-italic.woff2": "font/woff2",
}


def _json_memory(m) -> dict[str, Any]:
    return m.to_dict(compact=True) if hasattr(m, "to_dict") else dict(m)


# Request fields of the wrong type raise ValueError, which the POST handler answers with HTTP 400.
def _content(value: Any) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ValueError("content must be a string")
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


def make_handler(store: MemoryStore, token: str | None = None):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"teresis-ui/{__version__}"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet by default
            if os.environ.get("TERESIS_UI_VERBOSE"):
                super().log_message(fmt, *args)

        # -- helpers ------------------------------------------------------
        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "private, max-age=3600" if ctype in _ASSETS.values() else "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if ctype.startswith("text/html"):
                self.send_header("Content-Security-Policy",
                                 f"default-src 'self'; script-src 'sha256-{_SCRIPT_HASH}'; style-src 'self' 'unsafe-inline'; "
                                 "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data: Any, code: int = 200) -> None:
            self._send(code, json.dumps(data, default=str).encode(), "application/json; charset=utf-8")

        def _error(self, code: int, msg: str) -> None:
            self._json({"error": msg}, code)

        def _authorized(self) -> bool:
            if not token:
                return True
            header = self.headers.get("Authorization", "")
            return hmac.compare_digest(header.removeprefix("Bearer ").strip().encode(), token.encode())

        def _body(self) -> dict[str, Any]:
            try:
                n = max(0, int(self.headers.get("Content-Length") or 0))
                raw = self.rfile.read(n) if n else b"{}"
                data = json.loads(raw or b"{}")
                return data if isinstance(data, dict) else {}
            except (ValueError, json.JSONDecodeError):
                return {}

        # -- routes -------------------------------------------------------
        def do_GET(self) -> None:  # noqa: N802
            if not browser_allowed(self.headers):
                return self._error(403, "loopback clients only")
            path = urlparse(self.path).path
            if path.startswith("/api/") and not self._authorized():
                return self._error(401, "missing or bad TERESIS_UI_TOKEN")
            try:
                if path in ("/", "/index.html"):
                    self._send(200, _INDEX.encode(), "text/html; charset=utf-8")
                elif path.startswith("/studio/") and (asset := path.removeprefix("/studio/")) in _ASSETS:
                    self._send(200, (_STUDIO / asset).read_bytes(), _ASSETS[asset])
                elif path == "/api/stats":
                    self._json({**store.stats(), "review": len(_review.queue(store)), "version": __version__})
                elif path == "/api/review":
                    qs = parse_qs(urlparse(self.path).query)
                    limit = max(0, min(int((qs.get("limit") or ["500"])[0]), 500))
                    self._json(_review.queue(store)[:limit])
                elif path == "/api/conflicts":
                    qs = parse_qs(urlparse(self.path).query)
                    scope = (qs.get("scope") or [None])[0]
                    limit = max(0, min(int((qs.get("limit") or ["500"])[0]), 500))
                    self._json(store.conflicts(scope or None, limit=limit))
                elif path == "/api/blocks":
                    qs = parse_qs(urlparse(self.path).query)
                    scope = (qs.get("scope") or [None])[0]
                    self._json({"blocks": store.list_blocks(scope or None)})
                elif path == "/api/timeline":
                    qs = parse_qs(urlparse(self.path).query)
                    scope = (qs.get("scope") or [None])[0]
                    limit = max(1, min(int((qs.get("limit") or ["100"])[0]), 500))
                    where = ["m.deleted_at IS NULL"]
                    params_tl: list[Any] = []
                    if scope:
                        where.append("m.scope = ?")
                        params_tl.append(scope)
                    rows_tl = store._q(
                        f"SELECT * FROM memories m WHERE {' AND '.join(where)}"
                        " ORDER BY m.created_at DESC, m.id DESC LIMIT ?",
                        [*params_tl, limit],
                    )
                    from .store import Memory
                    self._json({"events": [_json_memory(Memory.from_row(r)) for r in rows_tl]})
                elif path == "/api/graph":
                    qs = parse_qs(urlparse(self.path).query)
                    scope = (qs.get("scope") or [None])[0]
                    q = (qs.get("q") or [""])[0].strip().lower()
                    limit = max(1, min(int((qs.get("limit") or ["50"])[0]), 200))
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
                    rows = store._q(
                        "SELECT scope, count(*) AS n FROM memories WHERE deleted_at IS NULL"
                        " GROUP BY scope ORDER BY n DESC"
                    )
                    self._json([dict(r) for r in rows])
                elif path == "/api/memories":
                    qs = parse_qs(urlparse(self.path).query)
                    scope = (qs.get("scope") or [None])[0]
                    kind = (qs.get("kind") or [None])[0]
                    limit = max(0, min(int((qs.get("limit") or ["100"])[0]), 500))
                    where = ["m.deleted_at IS NULL"]
                    params: list[Any] = []
                    if scope:
                        where.append("m.scope = ?")
                        params.append(scope)
                    if kind:
                        where.append("m.kind = ?")
                        params.append(kind)
                    rows = store._q(
                        f"SELECT * FROM memories m WHERE {' AND '.join(where)}"
                        f" ORDER BY m.pinned DESC, m.updated_at DESC LIMIT ?",
                        [*params, limit],
                    )
                    from .store import Memory

                    self._json([_json_memory(Memory.from_row(r)) for r in rows])
                elif path.startswith("/api/memories/"):
                    self._memory_detail(unquote(path.rsplit("/", 1)[-1]))
                elif path == "/api/recall":
                    qs = parse_qs(urlparse(self.path).query)
                    q = (qs.get("q") or [""])[0]
                    scope = (qs.get("scope") or [None])[0]
                    kind = (qs.get("kind") or [None])[0]
                    limit = min(int((qs.get("limit") or ["25"])[0]), 100)
                    mems = store.recall(
                        q, scope=scope or None, k=limit, kinds=[kind] if kind else None, touch=False
                    )
                    self._json([_json_memory(m) for m in mems])
                elif path == "/api/entities":
                    qs = parse_qs(urlparse(self.path).query)
                    limit = min(int((qs.get("limit") or ["50"])[0]), 200)
                    scope = (qs.get("scope") or [None])[0]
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
            if not browser_allowed(self.headers):
                return self._error(403, "loopback clients only")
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
            path = urlparse(self.path).path
            body = self._body()
            try:
                if path.startswith("/api/memories/") and path.endswith("/promote"):
                    mid = unquote(path[len("/api/memories/"):-len("/promote")])
                    mem = store.get(mid)
                    if mem is None or mem.retired:
                        return self._error(404, "no active memory")
                    if mid not in {row["id"] for row in _review.queue(store)}:
                        return self._error(409, "memory is not awaiting review")
                    try:
                        promoted = _review.promote(store, mid, by="ui-review",
                                                    expected_revision=body.get("expected_revision"))
                    except KeyError as exc:
                        return self._error(404, error_text(exc))
                    if promoted is None:
                        return self._error(404, "no active memory")
                    return self._json(promoted.to_dict(compact=True))
                if path in ("/api/conflicts/keep", "/api/conflicts/dismiss"):
                    keep, other = str(body.get("keep") or ""), str(body.get("other") or "")
                    action = "dismiss" if path.endswith("/dismiss") else "keep"
                    try:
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
                    res = store.update(mid, pinned=bool(body.get("pinned", True)))
                    return self._json(res.to_dict())
                if path.startswith("/api/memories/") and path.endswith("/forget"):
                    mid = unquote(path[len("/api/memories/"):-len("/forget")])
                    removed = store.forget(mid, hard=bool(body.get("hard")),
                                           expected_revision=body.get("expected_revision"))
                    if not removed:
                        return self._error(404, f"no memory {mid!r}")
                    return self._json({"removed": removed})
                if path.startswith("/api/memories/"):
                    mid = unquote(path[len("/api/memories/"):])
                    content = _content(body.get("content"))
                    changes: dict[str, Any] = {}  # only what the request names; null means unchanged
                    if body.get("importance") is not None:
                        changes["importance"] = _importance(body["importance"])
                    if body.get("pinned") is not None:
                        changes["pinned"] = bool(body["pinned"])
                    if body.get("tags") is not None:
                        changes["tags"] = _tags(body["tags"])
                    cur = store.get(mid) if content is not None else None
                    if cur is not None and content.strip() != _lessons.summary(cur.content, cur.kind, cur.meta):
                        changes["meta"] = {"origin": "user-explicit-tool", "trust": "human"}
                    res = store.update(mid, content, **changes)
                    return self._json(res.to_dict())
                if path == "/api/memories":
                    importance = body.get("importance")
                    tags = body.get("tags")
                    res = store.remember(
                        _content(body.get("content")) or "",
                        scope=body.get("scope") or "global",
                        kind=body.get("kind") or "fact",
                        key=body.get("key") or None,
                        importance=0.5 if importance is None else _importance(importance),
                        pinned=bool(body.get("pinned")),
                        tags=() if tags is None else _tags(tags),
                        meta={"origin": "user-explicit-tool", "trust": "human"},
                    )
                    return self._json(res.to_dict())
                self._error(404, "not found")
            except RevisionConflict:
                self._error(409, "memory changed since it was reviewed")
            except (KeyError, ValueError) as exc:
                self._error(400, error_text(exc))
            except Exception as exc:
                self._error(500, error_text(exc))

        def _memory_detail(self, mid: str) -> None:
            mem = store.get(mid)
            if mem is None:
                return self._error(404, "no such memory")
            versions = store.history(mid)
            history = [_json_memory(version) for version in versions]
            for row, older, newer in zip(history[1:], versions, versions[1:]):
                row["diff_html"] = word_diff_html(older.content, newer.content)
            self._json({
                "memory": mem.to_dict(compact=True),
                "entities": store.entities_for(mid),
                "history": history,
            })

    return Handler


def serve(store: MemoryStore, *, host: str = "127.0.0.1", port: int = 7878, open_browser: bool = True) -> None:
    """Serve the inspector until interrupted."""
    token = os.environ.get("TERESIS_UI_TOKEN") or None
    if not _is_loopback(host) and not token:
        raise ValueError("refusing to bind non-loopback host without TERESIS_UI_TOKEN")
    httpd = ThreadingHTTPServer((host, port), make_handler(store, token))
    url = f"http://{host}:{httpd.server_address[1]}/"
    print(f"teresis ui on {url}  (db: {store.path})", flush=True)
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
