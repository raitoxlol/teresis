"""Studio endpoints for one trusted native journal. Never open a SQLite workspace."""

from __future__ import annotations

import re

from . import __version__
from .diff import word_diff_html
from .journal_memory import JournalConflict, JournalMemory, UnsafeRecord
from .ui import _only_fields


def _row(record, *, current=True):
    mid = str(record.id)
    return {"id": mid, "revision": mid, "scope": "global", "key": record.key,
            "content": record.text, "inputs": record.inputs,
            "editable": not record.inputs and not record.key.startswith(("@relation/", "@hermes/")),
            "kind": "derived" if record.inputs else "memory", "status": "current" if current else "superseded"}


def _number(value, maximum=100):
    if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= maximum:
        raise ValueError(f"expected a number from 1 to {maximum}")
    return int(value)


def read(store: JournalMemory, path: str, query: dict):
    if query.get("scope", "global") != "global":
        raise ValueError("this journal only supports the global scope")
    if path in ("/api/stats", "/api/scopes"):
        _only_fields(query, "scope")
        _, total = store.browse(limit=0)
        if path == "/api/scopes":
            return [{"scope": "global", "n": total, "resumable": False}]
        return {"version": __version__, "active": total, "native_journal": True, "journal": store.path.name}
    if path == "/api/recall":
        _only_fields(query, "scope", "q", "limit")
        q = query.get("q", "").strip()
        if not q or len(q) > 2048:
            raise ValueError("enter a search of up to 2048 characters")
        return [_row(r) for r in store.recall(q, k=_number(query.get("limit", "25")), skip_unsafe=True)]
    if path == "/api/memories":
        _only_fields(query, "scope", "limit", "offset", "page", "active")
        if query.get("active", "1") != "1":
            raise ValueError("open a current memory to see its retained history")
        offset = int(query.get("offset", "0"))
        if not 0 <= offset < 2**63:
            raise ValueError("expected a nonnegative offset")
        records, total = store.browse(limit=_number(query.get("limit", "50")), offset=offset, mask_unsafe=True)
        items = [_row(r) if r is not None else {"status": "hidden"} for r in records]
        if query.get("page") != "1":
            return items
        end = offset + len(items)
        return {"items": items, "total": total, "more": end < total, "next_offset": end if end < total else None}
    match = re.fullmatch(r"/api/memories/([1-9][0-9]*)", path)
    if not match:
        return None
    _only_fields(query, "scope", "window")
    window = _number(query.get("window", "20"), 50)
    current = store.by_id(_number(match[1], 2**31 - 1))
    if current is None:
        return None
    try:
        versions = store.history(current.key, limit=window + 1)
    except UnsafeRecord:
        # Keep the current fact readable without reconstructing a misleading diff.
        if store.by_id(current.id) is None:
            return None
        return {"memory": _row(current), "history": [_row(current)], "history_hidden": True,
                "history_truncated": True,
                "entities": [], "receipt": None}
    if not versions or versions[0].id != current.id:
        return None  # Replaced between reads. Never combine two versions.
    rows = [_row(r, current=r.id == current.id) for r in reversed(versions[:window])]
    for older, newer in zip(rows, rows[1:]):
        newer["diff_html"] = word_diff_html(older["content"], newer["content"])
    return {"memory": _row(current), "history": rows, "history_truncated": len(versions) > window,
            "entities": [], "receipt": None}


def write(store: JournalMemory, path: str, body: dict):
    if body.get("scope", "global") != "global":
        raise ValueError("this journal only supports the global scope")
    if path == "/api/memories":
        _only_fields(body, "scope", "content", "key", "expect_new")
        key = body.get("key", "")
        if body.get("expect_new", True) is not True or not isinstance(key, str):
            raise ValueError("create a new key or edit an existing memory")
        if key.startswith("@hermes/"):
            raise ValueError("reserved for the Hermes memory tool")
        return _row(store.remember(_content(body), key=key))
    match = re.fullmatch(r"/api/memories/([1-9][0-9]*)(/forget)?", path)
    if not match:
        return None
    erase = bool(match[2])
    _only_fields(body, "scope", "expected_revision", *(() if erase else ("content",)))
    if body.get("expected_revision") != match[1]:
        raise ValueError("supply the displayed revision for this memory")
    mid = _number(match[1], 2**31 - 1)
    current = store.by_id(mid)
    if current is None:
        raise JournalConflict("This memory changed. Refresh the journal and try again.")
    if current.key.startswith("@hermes/"):
        raise ValueError("change this entry with the Hermes memory tool")
    if current.inputs or current.key.startswith("@relation/"):
        raise ValueError("manage this record with its sources")
    new_id = store.replace(current.key, None if erase else _content(body), expected_id=mid)
    return {"removed": True} if erase else {"id": str(new_id), "revision": str(new_id)}


def _content(body):
    text = body.get("content")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("enter nonempty memory text")
    return text
