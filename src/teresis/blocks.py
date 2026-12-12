"""Named pinned notes. Resolve the exact slot before and after slow embedding work."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Callable, Sequence

from . import hermes_capture, provenance, secrets, text, threats
from .memory import Memory

if TYPE_CHECKING:
    from .store import MemoryStore

DEFAULT_LIMIT = 1200
_MIN_LIMIT = 64
_MAX_LIMIT = 4000


class BlockConflict(ValueError):
    """The chosen block changed, or its name is already in use."""


def _name(value: str) -> str:
    if not isinstance(value, str) or not (name := re.sub(r"[^\w.-]+", "-", value.strip().lower()).strip("-.")):
        raise ValueError("block name must be non-empty")
    if secrets.contains_secret(value) or secrets.contains_secret(f"block.{name}"):
        raise ValueError("choose a block name without sensitive information")
    return name


def clean_scope(scope: str) -> str:
    if not isinstance(scope, str) or not scope.replace("/", "").strip():
        raise ValueError("expected a block scope")
    from .store import _BAD_SCOPE

    if _BAD_SCOPE.search(scope):
        raise ValueError("scope must not contain control characters, quotes or angle brackets")
    return scope.strip("/")


def is_block(m: Memory) -> bool:
    """A matching key by itself must never promote a managed or unreviewed record."""
    if (m.kind != "fact" or not m.pinned or not (m.key or "").startswith("block.")
            or m.source == hermes_capture.NATIVE or not isinstance(m.meta, dict)
            or "capture_id" in m.meta or "native_digest" in m.meta or "local_review_successor" in m.meta
            or provenance.requires_review(m.meta, m.source)):
        return False
    try:
        name = _name(m.key[6:])
    except ValueError:
        return False
    return m.key == f"block.{name}" and provenance.injectable(m.kind, m.content, m.meta, m.source)[0]


def check_length(content: str, limit: int) -> None:
    if len(content) > limit:
        raise ValueError(f"block is {len(content)} chars, exceeding max_chars={limit}")


def budget(meta: dict[str, Any]) -> int:
    """Read old budgets, including those written as strings."""
    try:
        return max(_MIN_LIMIT, min(_MAX_LIMIT, int(meta.get("max_chars") or DEFAULT_LIMIT)))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_LIMIT


def describe(m: Memory) -> dict[str, Any]:
    return {
        "name": m.key[6:], "scope": m.scope, "key": m.key, "id": m.id,
        "uri": f"memory://{m.scope}/{m.key}" if m.scope.split("/", 1)[0] != "id" else f"memory://id/{m.id}",
        "content": m.content, "chars": len(m.content), "tokens": text.estimate_tokens(m.content),
        "max_chars": budget(m.meta), "updated_at": m.updated_at, "revision": m.revision,
    }


def _record(store: MemoryStore, scope: str, name: str) -> Memory | None:
    # URI resolution tries shorter scopes for keys containing slashes. Both parts are known here.
    active, params = store._active_sql()
    rows = store._q(f"SELECT * FROM memories m WHERE m.scope=? AND m.key=? AND {active} LIMIT 2",
                    [scope, f"block.{name}", *params])
    if len(rows) > 1:
        raise BlockConflict("multiple active memories use this block key. Resolve the conflict first")
    return Memory.from_row(rows[0]) if rows else None


def check_slot(store: MemoryStore, scope: str, key: str, replaces: str | None) -> None:
    """A normal keyed write cannot silently take over an existing block or vice versa."""
    current = _record(store, scope, key[6:])
    if current and current.id != replaces:
        raise BlockConflict("this block key is in use. Edit the existing record or choose a new name")


def get(store: MemoryStore, name: str, scope: str, allowed: Callable[[str], bool] | None):
    scope = clean_scope(scope)
    if allowed is not None and not allowed(scope):
        return None
    current = _record(store, scope, _name(name))
    return describe(current) if current and is_block(current) else None


def listing(store: MemoryStore, scope: str | Sequence[str] | None, inherit: bool,
            allowed: Callable[[str], bool] | None):
    active, params = store._active_sql()
    where, scopes = store._scope_filter(scope, inherit)
    rows = store._q(
        f"SELECT * FROM memories m WHERE m.pinned=1 AND m.kind='fact' AND m.key GLOB 'block.*' AND {active} AND {where}"
        " ORDER BY m.scope, m.key, m.updated_at DESC", [*params, *scopes])
    return [describe(m) for m in map(Memory.from_row, rows)
            if (allowed is None or allowed(m.scope)) and is_block(m)]


def _target(store, scope, name, allowed, expected_revision, expect_new=False):
    if allowed is not None and not allowed(scope):
        raise PermissionError("no write grant for this block scope")
    current = _record(store, scope, name)
    if expect_new and current:
        raise BlockConflict("a block with that name already exists in this scope")
    if current and not is_block(current):
        raise BlockConflict("a different kind of memory uses this block key")
    if expected_revision is not None and (not current or current.revision != expected_revision):
        raise BlockConflict("the block changed since you read it. Open it again before saving")
    return current


def save(store: MemoryStore, name: str, content: str, *, scope: str, max_chars: int | None, append: bool,
         source: str | None, meta: dict[str, Any] | None, allowed: Callable[[str], bool] | None,
         expected_revision: str | None, expect_new: bool):
    scope, name = clean_scope(scope), _name(name)
    if type(expect_new) is not bool or type(append) is not bool:
        raise ValueError("expect_new and append must be booleans")
    if expect_new and expected_revision is not None:
        raise ValueError("use either expect_new or expected_revision")
    if max_chars is not None and (type(max_chars) is not int or not _MIN_LIMIT <= max_chars <= _MAX_LIMIT):
        raise ValueError(f"max_chars must be an integer from {_MIN_LIMIT} to {_MAX_LIMIT}")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("block content must be non-empty")
    with store._snapshot():
        current = _target(store, scope, name, allowed, expected_revision, expect_new)
        previous_limit = budget(current.meta) if current else DEFAULT_LIMIT
        limit = max_chars if max_chars is not None else previous_limit
        combined = f"{current.content}\n{content.strip()}".strip() if append and current else content.strip()
        if hit := threats.first_threat(content) or threats.first_threat(combined):
            raise ValueError(threats.rejection_message(hit))
        clean, _ = secrets.redact_secrets(combined)
        check_length(clean, limit)
        if current and clean == current.content and limit == previous_limit:
            return {**describe(current), "status": "duplicate"}

    # Never hold a writer lock while calling the model. The text passed to it is already scrubbed.
    vector = store._embed_one(clean)
    with store._write():
        before = current.revision if current else None
        live = _target(store, scope, name, allowed, before, expect_new=current is None)
        if live and budget(live.meta) != previous_limit:
            raise BlockConflict("the block budget changed since you read it. Open it again before saving")
        result = store.remember(
            combined, scope=scope, key=f"block.{name}", importance=1.0, pinned=True, source=source,
            meta={**(meta or {}), "block": name, "max_chars": limit}, tags=live.tags if live else (),
            replaces=live.id if live else None, _expected_revision=before, _prepared_embedding=(clean, vector),
        )
        saved = store.get(result.id)
        if not saved or not is_block(saved):
            raise ValueError("a block must be a pinned fact suitable for inclusion in context")
        return {**describe(saved), "status": result.status}


def delete(store: MemoryStore, name: str, scope: str, hard: bool,
           allowed: Callable[[str], bool] | None, expected_revision: str | None) -> int:
    scope, name = clean_scope(scope), _name(name)
    with store._write() as conn:
        current = _target(store, scope, name, allowed, expected_revision)
        if not hard:
            return store.forget(current.id, expected_revision=current.revision) if current else 0
        # Forgetting and reusing a name creates separate chains. Purge the named blocks,
        # including forgotten versions, without following a merge into a different key.
        rows = conn.execute("SELECT * FROM memories WHERE scope=? AND key=? AND pinned=1 AND kind='fact'",
                            (scope, f"block.{name}"))
        ids = [m.id for m in map(Memory.from_row, rows) if is_block(m)]
        if not ids:
            return 0
        count = store._hard_delete(conn, ids, cascade=False)
        if count:
            store._pending_scrub = True
        return count
