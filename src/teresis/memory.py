"""One stored memory: its record type, revision checksum, and write results."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from typing import Any, Sequence

from . import lessons, provenance


def claim_hash_of(value: Any) -> str | None:
    """A peer's or backup's ``claim_hash``, only when it is the opaque 32-hex form (never text)."""
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) else None


# Meta fields that describe one write (who, where, from what file). A new version written by
# someone else (its meta names a new ``origin``) does not inherit them from the version it replaces.
_WRITE_PROVENANCE = frozenset({"origin", "trust", "agent", "author", "platform", "profile", "source_file",
                               "session_id", "promoted_by", "message_id", "turn_id",
                               "peer_origin", "peer_trust"})


def revision_of(memory_id: str, scope: str, kind: str, key: str | None, content: str, tags: Any,
                pinned: Any, superseded_by: str | None, deleted_at: float | None, *,
                importance: float | None = None, provenance: Sequence[Any] | None = None,
                round_importance: bool = False, expiry_author: tuple[float | None, Any] | None = None,
                lesson: dict[str, Any] | None = None, proposal: tuple[Any, ...] | None = None) -> str:
    """Stable checksum revision of one memory row (see ``Memory.revision``).

    The older formats are kept so a revision saved by an earlier release, e.g. in an exported vault
    note, can still be recognised (see ``Memory.legacy_revisions``): without ``importance`` and
    ``provenance`` (first), with ``round_importance`` (second), and without ``expiry_author``
    (third)."""
    tag_list = tags.split() if isinstance(tags, str) else list(tags or ())
    parts: list[Any] = [memory_id, scope, kind, key or "", content, sorted(tag_list), bool(pinned),
                        superseded_by or "", deleted_at is not None]
    if importance is not None or provenance is not None:
        imp = float(importance if importance is not None else 0.5)
        # Values that round to 4 places hash exactly as before; any finer change still counts.
        parts += [round(imp, 4) if round_importance or round(imp, 4) == imp else imp.hex(),
                  [str(p or "") for p in (provenance or ())]]
    if expiry_author is not None:
        expires_at, author = expiry_author
        parts += [None if expires_at is None else float(expires_at), str(author or "")]
    if lesson:
        parts.append(sorted(lesson.items()))
    if proposal is not None:
        parts.append(["proposal", *proposal])
    raw = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# SELECT * on the current memories table. Check column names before
# positional decoding so older schemas and partial projections still work.
_ROW_COLUMNS = [
    "id", "scope", "kind", "key", "content", "tags", "meta", "source", "importance", "pinned", "content_hash",
    "created_at", "updated_at", "accessed_at", "access_count", "expires_at", "superseded_by", "superseded_at", "deleted_at",
]


@dataclass
class Memory:
    id: str
    scope: str
    kind: str
    content: str
    key: str | None = None
    tags: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    source: str | None = None
    importance: float = 0.5
    pinned: bool = False
    created_at: float = 0.0
    updated_at: float = 0.0
    accessed_at: float | None = None
    access_count: int = 0
    expires_at: float | None = None
    superseded_by: str | None = None
    superseded_at: float | None = None
    deleted_at: float | None = None
    score: float | None = None
    why: dict[str, Any] | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Memory":
        if isinstance(row, sqlite3.Row) and row.keys() == _ROW_COLUMNS:
            (mid, scope, kind, key, content, tags, meta, source, importance, pinned, _, created, updated,
             accessed, count, expires, superseded, replaced, deleted) = row
            return cls(mid, scope, kind, content, key, (tags or "").split(),
                       {} if not meta or meta == "{}" else json.loads(meta),
                       source, importance, bool(pinned), created, updated, accessed, count,
                       expires, superseded, replaced, deleted)
        d = dict(row)
        d.pop("content_hash", None)
        d.pop("rowid", None)
        d["tags"] = [t for t in (d.get("tags") or "").split() if t]
        d["meta"] = json.loads(d.get("meta") or "{}")
        d["pinned"] = bool(d.get("pinned"))
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

    @property
    def retired(self) -> bool:
        """Replaced or deleted. Expiry is evaluated separately at the requested time."""
        return self.superseded_by is not None or self.deleted_at is not None

    @property
    def agent(self) -> str | None:
        """The agent that wrote this version (``meta.agent``), when it was recorded."""
        value = (self.meta or {}).get("agent") if isinstance(self.meta, dict) else None
        return str(value) if value else None

    def _revision(self, *, covered: bool = True, **extra: Any) -> str:
        meta = self.meta if isinstance(self.meta, dict) else {}
        if covered:
            # A merge clamps human provenance to the import tier but keeps the writer's claim as
            # peer_origin/peer_trust. The claim is what the version was written with, so it is
            # what the checksum covers: every copy of one version then hashes identically on
            # every machine, and a tombstone naming it still lands (see sync._merge_meta).
            # Key presence, never truthiness: a merge records an explicit null when the writer
            # made no claim at all, and that absence of a claim is exactly what the writer's own
            # checksum covered.
            extra.update(importance=self.importance,
                         provenance=(meta["peer_origin"] if "peer_origin" in meta else meta.get("origin"),
                                     meta["peer_trust"] if "peer_trust" in meta else meta.get("trust"),
                                     meta.get("agent")))
        return revision_of(self.id, self.scope, self.kind, self.key, self.content, self.tags,
                           self.pinned, self.superseded_by, self.deleted_at, **extra)

    @property
    def revision(self) -> str:
        """Checksum of what a writer can change (text, slot, tags, pin, importance, provenance,
        author, expiry, lifecycle and the pending approval).

        Recall bookkeeping (access counts, last access) does not change it, so two agents that
        read the same version see the same revision, and any real change gives a new one."""
        return self._content_revision(self._proposal())

    def _proposal(self) -> tuple[Any, ...] | None:
        # Old auto-extracted records can be proposed in their final kind. Their
        # source alone is attribution, not an edit to the statement or its effects.
        if self.kind != provenance.CANDIDATE_KIND and provenance.is_promoted(self.meta):
            return None
        proposal = provenance.proposal(self.kind, self.meta)
        return None if proposal == (self.kind, None, None) else proposal

    def _content_revision(self, proposal: tuple[Any, ...] | None = None) -> str:
        meta = self.meta if isinstance(self.meta, dict) else {}
        fields = lessons.fields(self.kind, meta)
        if fields:
            fields = {**fields, lessons.SEARCH_PROJECTION: meta.get(lessons.SEARCH_PROJECTION) is True}
        return self._revision(expiry_author=(self.expires_at, meta.get("author")), lesson=fields, proposal=proposal)

    @property
    def legacy_revision(self) -> str:
        """The revision as computed before importance and provenance were covered."""
        return self._revision(covered=False)

    @property
    def legacy_revisions(self) -> tuple[str, ...]:
        """This row's revision in every earlier format, oldest first: without importance and
        provenance; with importance rounded to 4 places; with exact importance. Structured lessons
        and pending proposals also recognize versions from before their fields were included."""
        hashes = [self.legacy_revision, self._revision(round_importance=True), self._revision()]
        if lessons.fields(self.kind, self.meta):
            hashes.append(self._revision(expiry_author=(self.expires_at, self.meta.get("author"))))
        if self._proposal() is not None:
            hashes.append(self._content_revision())
        return tuple(dict.fromkeys(hashes))

    def to_dict(self, compact: bool = False) -> dict[str, Any]:
        d = asdict(self)
        if compact:
            # Export keeps ownership and approval state. Reader replies get public provenance.
            from .strength import public_meta
            d["content"] = lessons.summary(self.content, self.kind, self.meta)
            if getattr(self, "_needs_recheck", False):
                d["needs_recheck"] = True
            d["meta"] = public_meta(d.get("meta"))
            if isinstance(d["meta"], dict):
                for name in ("embedding_owner", "local_review", "local_review_successor"):
                    d["meta"].pop(name, None)
            if lessons.lesson_kind(self.kind, self.meta) == "lesson" and isinstance(d["meta"], dict):
                d["meta"].pop(lessons.SEARCH_PROJECTION, None)
                if fields := lessons.fields(self.kind, self.meta):
                    d["meta"]["lesson"] = lessons.display_fields(
                        fields, active=self.kind != "candidate" and not self.retired)
            d = {k: v for k, v in d.items() if v not in (None, [], {}, False, 0)
                 or k == "importance" or (v is not None and k in ("deleted_at", "superseded_at", "expires_at"))}
        return d


class RevisionConflict(ValueError):
    """A write named an ``expected_revision`` that is no longer the memory's current one."""

    def __init__(self, memory_id: str, current: str | None, expected: str, superseded_by: str | None = None):
        self.memory_id, self.current, self.expected, self.superseded_by = memory_id, current, expected, superseded_by
        if current is None:
            msg = f"memory {memory_id} no longer exists; nothing changed"
        else:
            msg = (f"memory {memory_id} changed since you read it: current revision is {current}, "
                   f"you sent {expected}; nothing changed")
            if superseded_by:
                msg += f" (it was replaced by {superseded_by})"
        super().__init__(msg + ". Recall it again before retrying.")


def _check_revision(c: sqlite3.Connection, memory_id: str, expected: str | None) -> None:
    """Inside a write transaction: refuse when the row's revision is not ``expected``."""
    if expected is None:
        return
    row = c.execute("SELECT * FROM memories WHERE id=?", [memory_id]).fetchone()
    if row is None:
        raise RevisionConflict(memory_id, None, str(expected))
    cur = Memory.from_row(row)
    if cur.revision != str(expected):
        raise RevisionConflict(memory_id, cur.revision, str(expected), cur.superseded_by)


@dataclass
class RememberResult:
    id: str
    status: str  # created | duplicate | superseded | refined
    replaced: list[str] = field(default_factory=list)
    redacted: list[str] = field(default_factory=list)  # secret kinds scrubbed from content
    correction: str | None = None  # "port 4400 → 6600" when a parsed claim was corrected

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _record_memory(rec: dict[str, Any]) -> Memory | None:
    """Build a ``Memory`` view of an exported record, or None when it is too malformed."""
    try:
        tags, meta = rec.get("tags") or [], rec.get("meta") or {}
        if isinstance(meta, str):
            meta = json.loads(meta)
        importance = rec.get("importance")
        return Memory(
            id=str(rec.get("id") or ""), scope=str(rec.get("scope") or "global").strip("/") or "global",
            kind=rec.get("kind") or "fact", content=str(rec.get("content") or ""), key=rec.get("key"),
            tags=tags.split() if isinstance(tags, str) else list(tags), meta=meta,
            importance=0.5 if importance is None else float(importance), pinned=bool(rec.get("pinned")),
            expires_at=rec.get("expires_at"), superseded_by=rec.get("superseded_by"),
            deleted_at=rec.get("deleted_at"),
        )
    except (TypeError, ValueError, AttributeError):
        return None


def _record_matches_revisions(rec: dict[str, Any], revs: frozenset[str],
                              rbounds: dict[str, float], fallback_bound: float) -> bool:
    """True when ``rec`` matches a current revision hash unconditionally, or a legacy hash within its bound."""
    if not revs:
        return False
    mem = _record_memory(rec)
    if mem is None:
        return False
    if mem.revision in revs:
        return True
    try:
        upd = float(rec.get("updated_at") or rec.get("created_at") or 0)
    except (TypeError, ValueError):
        upd = 0.0
    return any(h in revs and upd <= rbounds.get(h, fallback_bound) for h in mem.legacy_revisions)
