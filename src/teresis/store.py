"""The memory store: one SQLite file, safe for many concurrent agent processes."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
from urllib.parse import quote
import threading
import time
import uuid
from collections import Counter, OrderedDict
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Sequence

from . import embed as _embed
from . import entities as _entities
from . import provenance as _prov
from . import relations as _relations
from . import rendering as _rendering
from . import secrets as _secrets
from . import temporal as _temporal
from . import text as T

log = logging.getLogger("teresis")

SCHEMA_VERSION = 4
DAY = 86400.0
_PORTER_TOKENIZER = "tokenize='porter unicode61 remove_diacritics 2'"

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id            TEXT PRIMARY KEY,
    scope         TEXT NOT NULL,
    kind          TEXT NOT NULL DEFAULT 'fact',
    key           TEXT,
    content       TEXT NOT NULL,
    tags          TEXT NOT NULL DEFAULT '',
    meta          TEXT NOT NULL DEFAULT '{}',
    source        TEXT,
    importance    REAL NOT NULL DEFAULT 0.5,
    pinned        INTEGER NOT NULL DEFAULT 0,
    content_hash  TEXT NOT NULL,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL,
    accessed_at   REAL,
    access_count  INTEGER NOT NULL DEFAULT 0,
    expires_at    REAL,
    superseded_by TEXT,
    superseded_at REAL,
    deleted_at    REAL
);
CREATE INDEX IF NOT EXISTS ix_mem_scope_active ON memories(scope) WHERE superseded_by IS NULL AND deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS ix_mem_key ON memories(scope, key) WHERE key IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_mem_hash ON memories(scope, content_hash);
CREATE INDEX IF NOT EXISTS ix_mem_superseded ON memories(superseded_by, created_at) WHERE superseded_by IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_mem_episode_time ON memories(scope, created_at) WHERE kind='episode';

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    content, tags, key, content='memories', content_rowid='rowid',
    """ + _PORTER_TOKENIZER + """
);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_tri USING fts5(
    content, content='memories', content_rowid='rowid', tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS mem_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, content, tags, key) VALUES (new.rowid, new.content, new.tags, coalesce(new.key, ''));
    INSERT INTO memories_tri(rowid, content) VALUES (new.rowid, new.content);
END;
CREATE TRIGGER IF NOT EXISTS mem_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, content, tags, key) VALUES ('delete', old.rowid, old.content, old.tags, coalesce(old.key, ''));
    INSERT INTO memories_tri(memories_tri, rowid, content) VALUES ('delete', old.rowid, old.content);
END;
CREATE TRIGGER IF NOT EXISTS mem_au AFTER UPDATE OF content, tags, key ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, content, tags, key) VALUES ('delete', old.rowid, old.content, old.tags, coalesce(old.key, ''));
    INSERT INTO memories_tri(memories_tri, rowid, content) VALUES ('delete', old.rowid, old.content);
    INSERT INTO memories_fts(rowid, content, tags, key) VALUES (new.rowid, new.content, new.tags, coalesce(new.key, ''));
    INSERT INTO memories_tri(rowid, content) VALUES (new.rowid, new.content);
END;

CREATE TABLE IF NOT EXISTS vectors (
    memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
    model     TEXT NOT NULL,
    vec       BLOB NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_embeddings (
    memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
    owner     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS pending_embeddings_owner_memory ON pending_embeddings(owner, memory_id);
DROP INDEX IF EXISTS pending_embeddings_owner;

CREATE TABLE IF NOT EXISTS entities (
    key        TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'concept',
    explicit   INTEGER NOT NULL DEFAULT 0,
    mentions   INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_entities (
    memory_id  TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    entity_key TEXT NOT NULL REFERENCES entities(key) ON DELETE CASCADE,
    weight     REAL NOT NULL DEFAULT 1.0,
    explicit   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (memory_id, entity_key)
);
CREATE INDEX IF NOT EXISTS ix_me_entity ON memory_entities(entity_key);

CREATE TABLE IF NOT EXISTS relations (
    id          TEXT PRIMARY KEY,
    scope       TEXT NOT NULL,
    subject     TEXT NOT NULL,
    predicate   TEXT NOT NULL,
    object      TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    origin      TEXT NOT NULL DEFAULT 'rule-extract',
    created_at  REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS relations_unique ON relations(evidence_id, predicate, subject, object);
CREATE INDEX IF NOT EXISTS relations_scope_pred ON relations(scope, predicate);
"""


def _add_link_explicit(conn: sqlite3.Connection) -> bool:
    """Give a database created before ``memory_entities.explicit`` that column (no schema version
    bump: older builds ignore it). False when it cannot be added now (read-only or busy)."""
    try:
        conn.execute("ALTER TABLE memory_entities ADD COLUMN explicit INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError as exc:
        return "duplicate column" in str(exc).lower()
    return True


def claim_hash_of(value: Any) -> str | None:
    """A peer's or backup's ``claim_hash``, only when it is the opaque 32-hex form (never text)."""
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) else None


def _tomb_scopes(raw: Any) -> list[str]:
    """The scopes a tombstone names: one scope string, a list, or a JSON-encoded list."""
    if isinstance(raw, str) and raw.lstrip().startswith("["):
        try:
            raw = json.loads(raw)
        except ValueError:
            pass
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    return [s for s in (str(v).strip().strip("/") for v in items if v) if s]


def _scope_field(scopes: list[str]) -> str:
    """Tombstone ``scope`` value: a plain string for one scope (older readers), else a JSON list."""
    return scopes[0] if len(scopes) == 1 else json.dumps(scopes)


def _merged_scope(*raws: Any) -> str | None:
    """The tombstone ``scope`` value covering every scope any of ``raws`` names (None: none named)."""
    scopes = sorted({s for raw in raws for s in _tomb_scopes(raw)})
    return _scope_field(scopes) if scopes else None


def _revision_set(raw: Any) -> frozenset[str]:
    """Revision hashes from one string, a list, or the JSON list stored in ``tombstones.revisions``."""
    if isinstance(raw, str) and raw.lstrip().startswith("["):
        try:
            raw = json.loads(raw)
        except ValueError:
            return frozenset()
    items = [raw] if isinstance(raw, str) else raw if isinstance(raw, (list, tuple, set, frozenset)) else []
    return frozenset(v for v in items if isinstance(v, str) and v)


def _parse_scope_cutoffs(raw: Any, scope: Any = None, fallback_cut: float | None = None) -> dict[str, float]:
    """Per-scope cutoff map ``{scope_or_empty: float}``; ``{}`` means revision-only (no cutoff)."""
    if raw is not None:
        obj = raw
        if isinstance(raw, str):
            try:
                obj = json.loads(raw)
            except ValueError:
                obj = {}
        if isinstance(obj, dict):
            out: dict[str, float] = {}
            for k, v in obj.items():
                if v is None:
                    continue
                try:
                    out[str(k).strip().strip("/")] = float(v)
                except (TypeError, ValueError):
                    continue
            return out
        return {}
    if fallback_cut is None:
        return {}
    scopes = _tomb_scopes(scope)
    return {s: float(fallback_cut) for s in scopes} if scopes else {"": float(fallback_cut)}


def _cutoff_for_scope(cutoffs: dict[str, float], scope: str | None) -> float | None:
    """Cutoff that applies to ``scope`` from a per-scope map (unscoped ``""`` covers every scope)."""
    vals: list[float] = []
    if "" in cutoffs:
        vals.append(cutoffs[""])
    if scope:
        key = str(scope).strip().strip("/")
        if key in cutoffs:
            vals.append(cutoffs[key])
    return max(vals) if vals else None


def _parse_rev_bounds(raw: Any, revs: Iterable[str] = (), fallback_bound: float | None = None) -> dict[str, float]:
    """Per-revision legacy-match bound map ``{rev_hash: float}``."""
    out: dict[str, float] = {}
    if raw is not None:
        obj = raw
        if isinstance(raw, str):
            try:
                obj = json.loads(raw)
            except ValueError:
                obj = {}
        if isinstance(obj, dict):
            for k, v in obj.items():
                if not isinstance(k, str) or not k or v is None:
                    continue
                try:
                    out[k] = float(v)
                except (TypeError, ValueError):
                    continue
    if fallback_bound is not None:
        for h in revs:
            if h not in out:
                out[h] = float(fallback_bound)
    return out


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


def _record_revision(rec: dict[str, Any]) -> str | None:
    """``Memory.revision`` of an exported record, or None when it is too malformed to have one."""
    mem = _record_memory(rec)
    return mem.revision if mem is not None else None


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


def _pair(id_a: str, id_b: str) -> tuple[str, str]:
    """An unordered memory id pair in one stable order."""
    return (id_a, id_b) if id_a <= id_b else (id_b, id_a)


def _read_user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _newer_schema_error(found: int) -> sqlite3.DatabaseError:
    return sqlite3.DatabaseError(
        f"teresis database schema version {found} is newer than this build supports "
        f"(supported up to {SCHEMA_VERSION}); refusing to open to avoid downgrading it"
    )


def _ensure_openable(conn: sqlite3.Connection) -> int:
    """Refuse to open a store written by a newer teresis: proceeding would run
    this build's schema/DDL against it and silently relabel a newer file.
    Returns the stored schema version."""
    found = _read_user_version(conn)
    if found > SCHEMA_VERSION:
        raise _newer_schema_error(found)
    return found


def _execute_schema(conn: sqlite3.Connection, schema: str) -> None:
    """Run a multi-statement schema, splitting only on complete statements so
    trigger bodies (which contain their own semicolons) stay intact."""
    buf = ""
    for line in schema.splitlines():
        buf += line + "\n"
        if sqlite3.complete_statement(buf):
            conn.execute(buf)
            buf = ""
    if buf.strip():
        conn.execute(buf)


def default_db_path() -> Path:
    if env := os.environ.get("TERESIS_DB"):
        return Path(env).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(Path.home(), ".local", "share")
    return Path(base) / "teresis" / "memory.db"


def scope_chain(scope: str) -> list[str]:
    """'project/teresis/agent-a' -> ['project/teresis/agent-a', 'project/teresis', 'project', 'global']."""
    parts = [p for p in scope.strip("/").split("/") if p]
    chain = ["/".join(parts[:i]) for i in range(len(parts), 0, -1)]
    if "global" not in chain:
        chain.append("global")
    return chain


# An explicit correction: a correction word plus the thing it rejects ("..., not Vim").
_CORRECTION_MARK = re.compile(
    r"\b(?:actually|correction|corrected|update[ds]?|now|no longer|instead|switched|changed|moved|migrated)\b",
    re.I)
_REJECTS = re.compile(r"\b(?:not|instead of|rather than|no longer(?: uses?| on| in)?)\s+((?:[\w.+#-]+\s?){1,2})",
                      re.I)

# "We moved the deploy from Fly to Hetzner": a move verb, then the old value after "from".
_MOVED_FROM = re.compile(
    r"\b(?:moved|migrated|switched|changed|swapped|replaced|went)\b[^.;]{0,60}?\bfrom\s+((?:[\w.:+#-]+\s?){1,2}?)\s*"
    r"(?:to|for|with)\b", re.I)


# A question that asks for a time or date, and text that states one.
_ASKS_TIME = re.compile(r"(?:^|[.?!]\s*)(?:when|what time|what day|which day|how early|how late)\b", re.I)
_STATES_TIME = re.compile(
    r"\b\d{1,2}[:.]\d{2}\b|\b\d{1,2}\s?(?:am|pm)\b|\b(?:mon|tues|wednes|thurs|fri|satur|sun)days?\b"
    r"|\b(?:noon|midnight|morning|evening|tonight|tomorrow)\b|\b\d{4}-\d{2}-\d{2}\b"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b", re.I)


# Which rows are live "now" (the one bound value is the current time).
# The text ends with a question, ignoring a trailing bracketed note such as an image caption.
_ENDS_WITH_QUESTION = re.compile(r"\?[\s\"'\u201d)]*(?:\[[^\]]*\]\s*)?$")

_LIVE_SQL = ("{a}.superseded_by IS NULL AND {a}.deleted_at IS NULL "
             "AND ({a}.expires_at IS NULL OR {a}.expires_at > ?)")

# Bounds of the per-process recall caches.
_TERMS_MAX_ROWS = 16_384
_TERMS_MAX_CHARS = 16 << 20
_TERMS_MAX_TERMS = 400_000
_STATS_MAX = 64
_STATS_MAX_DF = 1024
_INDEX_TERMS_MAX = 1024
_INDEX_TERM_MAX_CHARS = 128
# Visible rows from which document counts say how common a word really is (see ``_idf``).
_ROBERTSON_MIN_ROWS = 100


@contextmanager
def _index_tokenizer():
    """Tokenize query terms and visible row fields exactly as the index does, off disk."""
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute(f"CREATE VIRTUAL TABLE q USING fts5(text, {_PORTER_TOKENIZER})")
        db.execute("CREATE VIRTUAL TABLE vocab USING fts5vocab(q, instance)")
        db.commit()

        def tokenize(texts: Sequence[str]) -> list[list[str]]:
            tokens: list[list[str]] = [[] for _ in texts]
            db.executemany("INSERT INTO q(rowid,text) VALUES (?,?)",
                           ((i, t) for i, t in enumerate(texts, 1) if t))
            for doc, word in db.execute("SELECT doc, term FROM vocab ORDER BY doc, offset"):
                tokens[doc - 1].append(word)
            db.rollback()  # each batch starts with an empty index
            return tokens

        yield tokenize


class _LazyIndexTokenizer:
    """Create the scratch FTS index only when a scan actually has uncached text."""

    def __init__(self) -> None:
        self._cm = None
        self._fn = None

    def __call__(self, texts: Sequence[str]) -> list[list[str]]:
        if self._fn is None:
            self._cm = _index_tokenizer()
            self._fn = self._cm.__enter__()
        return self._fn(texts)

    def close(self) -> None:
        if self._cm is not None:
            self._cm.__exit__(None, None, None)
            self._cm = self._fn = None


def _idf(total: int, df: int) -> float:
    """Always-positive weight of a word held by ``df`` of the ``total`` visible rows."""
    if total < _ROBERTSON_MIN_ROWS:
        # In a handful of rows that all say "billing service", those words still carry the question:
        # a flat weight that stays well above zero.
        return math.log(1 + (total + 1) / (df + 0.5))
    # Robertson: a word in half the rows or more says almost nothing, so it cannot drown a rare one.
    return max(0.01, math.log(max(1e-6, (total - df + 0.5) / (df + 0.5))))


class _TermCache:
    """LRU of stemmed word counts per (content, tags, key), so repeated queries do not split and
    stem every candidate again. Keyed by a digest; bounded by rows, source characters and terms.
    One scan never evicts its own rows: a corpus over the bounds keeps the part that fits, where
    plain LRU would miss on every row of every query."""

    def __init__(self) -> None:
        # digest -> [scan that last used it, field counts, source characters, terms]
        self._rows: OrderedDict[bytes, list[Any]] = OrderedDict()
        self._chars = self._terms = self._scan = 0

    def clear(self) -> None:
        self._rows.clear()
        self._chars = self._terms = 0

    def scan(self, rows: list[sqlite3.Row], tokenize):
        """Yield field counts in row order; batch cold fields in the scratch index."""
        self._scan += 1
        for start in range(0, len(rows), 32):
            order, ready, cold = [], {}, {}
            for r in rows[start:start + 32]:
                content, tags, key = r["content"] or "", r["tags"] or "", r["key"] or ""
                raw = f"{len(content)}:{len(tags)}:{content}{tags}{key}"
                digest = hashlib.blake2b(raw.encode("utf-8", "surrogatepass"), digest_size=16).digest()
                order.append(digest)
                if (hit := self._rows.get(digest)) is not None:
                    hit[0] = self._scan
                    self._rows.move_to_end(digest)
                    ready[digest] = hit[1]
                else:
                    cold[digest] = (content, tags, key)
            if cold:
                words = iter(tokenize([text for fields in cold.values() for text in fields]))
                for digest, fields in cold.items():
                    counts = tuple(Counter(next(words)) for _ in fields)
                    ready[digest] = (counts, sum(counts[0].values()))
                    self._cache(digest, ready[digest], sum(map(len, fields)), sum(map(len, counts)))
            yield from (ready[d] for d in order)

    def _cache(self, digest, out, chars, terms) -> None:
        if chars > _TERMS_MAX_CHARS or terms > _TERMS_MAX_TERMS:
            return
        while (len(self._rows) >= _TERMS_MAX_ROWS or self._chars + chars > _TERMS_MAX_CHARS
               or self._terms + terms > _TERMS_MAX_TERMS):
            oldest = next(iter(self._rows))
            if self._rows[oldest][0] == self._scan:
                return
            _, _, old_chars, old_terms = self._rows.pop(oldest)
            self._chars -= old_chars
            self._terms -= old_terms
        self._rows[digest] = [self._scan, out, chars, terms]
        self._chars += chars
        self._terms += terms


# Meta fields that describe one write (who, where, from what file). A new version written by
# someone else (its meta names a new ``origin``) does not inherit them from the version it replaces.
_WRITE_PROVENANCE = frozenset({"origin", "trust", "agent", "author", "platform", "profile", "source_file",
                               "session_id", "promoted_by", "message_id", "turn_id",
                               "peer_origin", "peer_trust"})


def revision_of(memory_id: str, scope: str, kind: str, key: str | None, content: str, tags: Any,
                pinned: Any, superseded_by: str | None, deleted_at: float | None, *,
                importance: float | None = None, provenance: Sequence[Any] | None = None,
                round_importance: bool = False, expiry_author: tuple[float | None, Any] | None = None) -> str:
    """Stable checksum revision of one memory row (see ``Memory.revision``).

    The older formats are kept so a revision saved by an earlier release, e.g. in an exported vault
    note, can still be recognised (see ``Memory.legacy_revisions``): without ``importance`` and
    ``provenance`` (first), with ``round_importance`` (second), and without ``expiry_author``
    (third)."""
    import hashlib

    tag_list = tags.split() if isinstance(tags, str) else list(tags or ())
    parts: list[Any] = [memory_id, scope, kind, key or "", content, sorted(tag_list), bool(pinned),
                        superseded_by or "", bool(deleted_at)]
    if importance is not None or provenance is not None:
        imp = float(importance if importance is not None else 0.5)
        # Values that round to 4 places hash exactly as before; any finer change still counts.
        parts += [round(imp, 4) if round_importance or round(imp, 4) == imp else imp.hex(),
                  [str(p or "") for p in (provenance or ())]]
    if expiry_author is not None:
        expires_at, author = expiry_author
        parts += [None if expires_at is None else float(expires_at), str(author or "")]
    raw = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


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
        d = dict(row)
        d.pop("content_hash", None)
        d.pop("rowid", None)
        d["tags"] = [t for t in (d.get("tags") or "").split() if t]
        d["meta"] = json.loads(d.get("meta") or "{}")
        d["pinned"] = bool(d.get("pinned"))
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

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
        author, expiry, lifecycle).

        Recall bookkeeping (access counts, last access) does not change it, so two agents that
        read the same version see the same revision, and any real change gives a new one."""
        meta = self.meta if isinstance(self.meta, dict) else {}
        return self._revision(expiry_author=(self.expires_at, meta.get("author")))

    @property
    def legacy_revision(self) -> str:
        """The revision as computed before importance and provenance were covered."""
        return self._revision(covered=False)

    @property
    def legacy_revisions(self) -> tuple[str, ...]:
        """This row's revision in every earlier format, oldest first: without importance and
        provenance; with importance rounded to 4 places; with exact importance. None of them
        covers expiry or author."""
        return tuple(dict.fromkeys((self.legacy_revision, self._revision(round_importance=True),
                                    self._revision())))

    def to_dict(self, compact: bool = False) -> dict[str, Any]:
        d = asdict(self)
        if compact:
            d = {k: v for k, v in d.items() if v not in (None, [], {}, False, 0) or k in ("importance",)}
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


@dataclass
class Weights:
    """Retrieval tuning. Defaults tuned on LongMemEval dev (n=80) and teresis.bench."""

    fts: float = 1.0
    trigram: float = 0.35
    vector: float = 2.0
    candidates: int = 60
    half_life_days: float = 30.0
    recency: float = 0.15  # max share of the score that recency can remove
    temporal: float = 0.25  # boost for memories inside a date/time window named in the query
    answer_type: float = 0.08  # boost for memories stating a time/date when the query asks "when"
    importance: float = 0.2  # importance scales score within [1 - w/2, 1 + w/2]
    access: float = 0.02
    pinned_boost: float = 1.05
    min_trigram_overlap: float = 0.5
    min_cosine: float = 0.0
    sub_query: float = 0.95  # scale for compound sub-query hits relative to the full query
    rerank: float = 0.65  # blend weight for optional cross-encoder reranker (0..1)
    rerank_pool: int = 25  # top first-stage candidates passed to optional reranker
    mmr: float = 0.0  # diversity penalty (0 = off): demotes near-copies of already-picked results
    entity_hop: float = 0.2  # scale for one entity-hop neighbours (0 = off)
    entity_min_mentions: int = 2  # inferred entity must appear in this many memories to be traversed
    neighbor: float = 0.8  # scale for the turns just before/after a matching episode (0 = off)
    neighbor_gap_s: float = 3600.0  # a neighbour turn must be this close in time (and in the same session)
    dup_jaccard: float = 0.9
    refine_containment: float = 0.9


class MemoryStore:
    def __init__(
        self,
        path: str | os.PathLike | None = None,
        *,
        embedder: _embed.Embedder | None | str = "env",
        reranker: _embed.Reranker | None | str = "env",
        weights: Weights | None = None,
        clock=time.time,
        busy_timeout: float = 30.0,
    ):
        self.path = Path(path) if path is not None else default_db_path()
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.embedder = _embed.from_env() if embedder == "env" else embedder
        self.reranker = _embed.reranker_from_env() if reranker == "env" else reranker
        self.w = weights or Weights()
        self._index_terms: OrderedDict[str, tuple[str, ...]] = OrderedDict()
        if (override := os.environ.get("TERESIS_WEIGHTS")) and weights is None:
            try:  # e.g. TERESIS_WEIGHTS={entity_hop: 0.25} for A/B benchmarking
                self.w = replace(self.w, **json.loads(override))
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                log.warning("ignoring bad TERESIS_WEIGHTS: %s", exc)
        self.clock = clock
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._pending_scrub = False
        self._wal_scrub_pending = False
        self._link_explicit = False  # memory_entities.explicit is known to exist
        self._snapshot_depth = 0  # inside _snapshot(): the connection must not be swapped
        self._term_cache = _TermCache()
        # (where, params, generation) -> ((visible rows, average length), {term: document count})
        self._stats_cache: OrderedDict[tuple, tuple[tuple[int, float], dict[str, int]]] = OrderedDict()
        self._touch_changes = 0  # access_count writes: they cannot change any cached statistic
        self._busy = max(0.0, float(busy_timeout))
        self.read_only = False
        self._ident: tuple[int, int] | None = None
        self._open()

    # ------------------------------------------------------------------ infra
    def _file_ident(self) -> tuple[int, int] | None:
        try:
            st = os.stat(self.path)
        except OSError:
            return None
        return (st.st_dev, st.st_ino)

    def _connect(self, *, immutable: bool = False) -> sqlite3.Connection:
        if immutable:
            uri = f"file:{quote(str(self.path))}?mode=ro&immutable=1"
            c = sqlite3.connect(uri, uri=True, isolation_level=None, check_same_thread=False, timeout=self._busy)
        else:
            c = sqlite3.connect(str(self.path), isolation_level=None, check_same_thread=False, timeout=self._busy)
        c.row_factory = sqlite3.Row
        return c

    def _open(self) -> None:
        """Open the database. A current-schema file takes no write lock, so a busy writer cannot stall
        startup, and a file or directory that cannot be written still serves recall (read-only).
        A file stamped by a newer teresis is refused before any pragma, DDL or stamp touches it,
        on every path (first open, read-only fallback, reopen after a replace)."""
        memory = str(self.path) == ":memory:"
        c = self._connect()
        try:
            version = _ensure_openable(c)  # reject a newer schema before any write/WAL/DDL
            if not memory:
                try:
                    c.execute("PRAGMA journal_mode=WAL")
                except sqlite3.OperationalError:
                    pass  # read-only file or directory: keep whatever mode it has
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA secure_delete=ON")  # deleted pages are zeroed, not just unlinked
            c.execute(f"PRAGMA busy_timeout={int(self._busy * 1000)}")
            if version != SCHEMA_VERSION:
                with self._lock:
                    c.execute("BEGIN IMMEDIATE")
                    try:
                        _ensure_openable(c)  # re-check under the same lock/transaction as DDL and stamp
                        _execute_schema(c, SCHEMA)
                        c.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                    except BaseException:
                        if c.in_transaction:
                            c.execute("ROLLBACK")
                        raise
                    c.execute("COMMIT")
            else:
                try:
                    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='ix_mem_superseded'").fetchone():
                        c.execute("CREATE INDEX IF NOT EXISTS ix_mem_superseded ON memories(superseded_by, created_at)"
                                  " WHERE superseded_by IS NOT NULL")
                    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='ix_mem_episode_time'").fetchone():
                        c.execute("CREATE INDEX IF NOT EXISTS ix_mem_episode_time ON memories(scope, created_at)"
                                  " WHERE kind='episode'")
                except sqlite3.OperationalError:
                    pass  # read-only or busy: the indexes are an optimisation only
                try:
                    c.execute("SELECT 1 FROM memories LIMIT 1").fetchall()  # also proves the file is readable here
                except sqlite3.OperationalError:
                    raise
                except sqlite3.DatabaseError as exc:  # damaged pages: stay up, every call reports the damage
                    log.warning("teresis database %s looks damaged (%s); continuing, run `teresis doctor`", self.path, exc)
            try:
                self._link_explicit = _add_link_explicit(c)
            except sqlite3.DatabaseError:  # damaged: reported above and by every call that reads it
                self._link_explicit = False
            self._conn = c
            self.read_only = False
        except sqlite3.OperationalError as exc:
            c.close()
            msg = str(exc).lower()
            if memory or not self.path.exists() or not ("readonly" in msg or "unable to open" in msg or "read-only" in msg):
                raise
            # The file exists but cannot be written (or its -shm cannot be created): serve reads only.
            ro = self._connect(immutable=True)
            try:
                found = _read_user_version(ro)
                if found <= SCHEMA_VERSION:
                    ro.execute("SELECT 1 FROM memories LIMIT 1").fetchall()
            except sqlite3.Error:
                ro.close()
                raise exc
            if found > SCHEMA_VERSION:  # read-only does not make a newer file safe to read
                ro.close()
                raise _newer_schema_error(found)
            log.warning("teresis database %s is not writable; recall works, writes are refused", self.path)
            try:
                self._link_explicit = any(r[1] == "explicit"
                                          for r in ro.execute("PRAGMA table_info(memory_entities)"))
            except sqlite3.DatabaseError:
                self._link_explicit = False
            self._conn = ro
            self.read_only = True
        except BaseException:
            c.close()
            raise
        self._stats_cache.clear()  # change counters restart with every connection
        self._touch_changes = 0
        self._ident = None if memory else self._file_ident()

    def _ensure_fresh(self) -> None:
        """Follow the path: if the file was deleted or replaced (restore, manual move), reopen it."""
        if self._ident is None or self.read_only or self._snapshot_depth:
            return
        if self._file_ident() != self._ident:
            log.warning("teresis database %s was removed or replaced; reopening", self.path)
            try:
                self._conn.close()
            except sqlite3.Error:
                pass
            self._open()

    def close(self) -> None:
        with self._lock:
            if self._wal_scrub_pending and not self.read_only:
                self._checkpoint_truncate()
            self._term_cache.clear()
            T.porter_stem.cache_clear()
            self._stats_cache.clear()
            self._conn.close()

    def __enter__(self) -> "MemoryStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """One write transaction; re-entrant, a nested use is a savepoint of the outer one."""
        with self._lock:
            if self.read_only:
                raise sqlite3.OperationalError("memory database is read-only (its file or directory is not writable)")
            nested = self._tx_depth > 0
            if not nested:
                self._ensure_fresh()
            sp = f"teresis_sp{self._tx_depth}"
            self._conn.execute(f"SAVEPOINT {sp}" if nested else "BEGIN IMMEDIATE")
            self._tx_depth += 1
            adding = False
            try:
                if not nested and not self._link_explicit:  # it could not be added on open
                    adding = _add_link_explicit(self._conn)
                yield self._conn
            except BaseException:
                self._tx_depth -= 1
                if nested:
                    self._conn.execute(f"ROLLBACK TO {sp}")
                    self._conn.execute(f"RELEASE {sp}")
                else:
                    self._conn.execute("ROLLBACK")
                    self._pending_scrub = False
                raise
            else:
                self._tx_depth -= 1
                self._conn.execute(f"RELEASE {sp}" if nested else "COMMIT")
                if adding:
                    self._link_explicit = True
                if not nested and self._pending_scrub:
                    self._pending_scrub = False
                    self._scrub_indexes()
                elif not nested and self._wal_scrub_pending:
                    self._checkpoint_truncate()

    transaction = _write
    atomic_write = _write

    @contextmanager
    def _snapshot(self) -> Iterator[None]:
        """Several reads of one database state (a read transaction, or a savepoint of the write
        transaction already open). Nothing inside may write."""
        with self._lock:
            if not self._tx_depth:
                self._ensure_fresh()
            self._conn.execute("SAVEPOINT teresis_read")
            self._snapshot_depth += 1
            try:
                yield
            finally:
                self._snapshot_depth -= 1
                if self._conn.in_transaction:  # a fatal error may already have ended it
                    self._conn.execute("RELEASE teresis_read")

    def _q(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            self._ensure_fresh()
            return self._conn.execute(sql, params).fetchall()

    def _active_sql(self, alias: str = "m", as_of: float | None = None) -> tuple[str, list[Any]]:
        if as_of is None:
            now = self.clock()
            return _LIVE_SQL.format(a=alias), [now]
        return (
            f"{alias}.created_at <= ? AND ({alias}.superseded_at IS NULL OR {alias}.superseded_at > ?) "
            f"AND ({alias}.deleted_at IS NULL OR {alias}.deleted_at > ?)",
            [as_of, as_of, as_of],
        )

    def _embed_one(self, content: str) -> bytes | None:
        if not self.embedder:
            return None
        try:
            return _embed.pack(self.embedder.embed([content])[0])
        except Exception as exc:  # never lose a memory because the embedder is down
            log.warning("embedding failed, storing without vector: %s", exc)
            return None

    # ------------------------------------------------------------------ write
    def remember(
        self,
        content: str,
        *,
        scope: str = "global",
        kind: str = "fact",
        key: str | None = None,
        tags: Iterable[str] = (),
        importance: float = 0.5,
        pinned: bool = False,
        ttl_days: float | None = None,
        source: str | None = None,
        meta: dict[str, Any] | None = None,
        replaces: str | None = None,
        scrub_secrets: bool = True,
        embedding_owner: str | None = None,
        _expires_at: float | None = None,
        _expires_specified: bool = False,
        _expected_revision: str | None = None,
        _any_scope: bool = False,
    ) -> RememberResult:
        """Store a memory. Dedupes exact/near repeats and supersedes stale values.

        * Same normalized content in scope -> reinforce the existing memory ("duplicate").
        * Same ``key`` in scope (e.g. ``user.editor``) -> old value is superseded, history kept.
        * Near-duplicate that the new text strictly refines -> old one superseded ("refined").
        * ``replaces=<id>`` -> explicit supersession.
        * ``scrub_secrets`` (default on) rewrites credential-looking spans to
          ``[REDACTED:<kind>]`` before anything is hashed, embedded or persisted, so raw
          secrets never reach SQLite or a remote embedder.
        """
        content = (content or "").strip()
        if not content:
            raise ValueError("content must be non-empty")
        redacted: list[str] = []
        if scrub_secrets:
            content, redacted = _secrets.redact_secrets(content)
            if redacted:
                log.warning("memory content contained %s; stored redacted", ", ".join(redacted))
        scope = scope.strip("/") or "global"
        importance = min(1.0, max(0.0, float(importance)))
        tag_str = " ".join(dict.fromkeys(t.strip().lower().replace(" ", "-") for t in tags if t.strip()))
        h = T.content_hash(content)
        now = self.clock()
        vec = None if embedding_owner else self._embed_one(content)
        active, active_params = self._active_sql("m")

        refined = False
        correction = None
        with self._write() as c:
            if replaces:
                _check_revision(c, replaces, _expected_revision)
            # Explicit corrections must supersede the target even when their text exists elsewhere.
            dup = None if replaces else c.execute(
                f"SELECT * FROM memories m WHERE scope=? AND content_hash=? AND {active}",
                [scope, h, *active_params],
            ).fetchone()
            if dup is None and kind not in ("episode", _prov.CANDIDATE_KIND) and not key and not replaces:
                claim_hit = self._claim_correction(c, content, scope, kind, active, active_params)
                if claim_hit is not None:
                    replaces = claim_hit["id"]
                    from . import claims as _claims
                    correction = _claims.describe(claim_hit["content"], content)
            if dup is None and not key and not replaces:
                near = self._near_duplicate(c, content, scope, kind, active, active_params)
                if near is not None and near[1] == "refine":
                    replaces, refined = near[0]["id"], True
                elif near is not None:
                    dup = near[0]
            if dup is not None and (not key or dup["key"] == key):
                if importance > float(dup["importance"] or 0) or int(pinned) > int(dup["pinned"] or 0):
                    c.execute(
                        "UPDATE memories SET access_count=access_count+1, updated_at=?, importance=max(importance, ?),"
                        " pinned=max(pinned, ?) WHERE id=?",
                        [now, importance, int(pinned), dup["id"]],
                    )
                else:  # pure reinforcement must not advance updated_at past a peer's tombstone cutoff
                    c.execute("UPDATE memories SET access_count=access_count+1, accessed_at=? WHERE id=?",
                              [now, dup["id"]])
                self._link_entities(c, dup["id"], content, now)
                self._link_relations(c, dup["id"], dup["scope"], dup["kind"], dup["content"],
                                     json.loads(dup["meta"] or "{}"), dup["source"], now)
                return RememberResult(dup["id"], "duplicate", redacted=redacted)

            new_id = uuid.uuid4().hex[:16]
            replaced: list[str] = []
            if key:
                rows = c.execute(
                    f"SELECT id, expires_at FROM memories m WHERE scope=? AND key=? AND {active}", [scope, key, *active_params]
                ).fetchall()
                replaced += [r["id"] for r in rows]
                # A correction to a timed slot must not silently extend retention.
                if ttl_days is None and not _expires_specified:
                    expiries = [r["expires_at"] for r in rows if r["expires_at"] is not None]
                    if expiries:
                        _expires_at = min(expiries)
                        _expires_specified = True
            if replaces:
                row = c.execute(f"SELECT id, expires_at FROM memories m WHERE id=? AND (scope=? OR ?) AND {active}",
                                [replaces, scope, int(bool(_any_scope)), *active_params]).fetchone()
                if row is None:
                    raise KeyError(f"no active memory {replaces!r}")
                if ttl_days is None and not _expires_specified and row["expires_at"] is not None:
                    _expires_at, _expires_specified = row["expires_at"], True
                replaced.append(row["id"])
            replaced = list(dict.fromkeys(replaced))

            c.execute(
                "INSERT INTO memories (id, scope, kind, key, content, tags, meta, source, importance, pinned,"
                " content_hash, created_at, updated_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    new_id, scope, kind, key, content, tag_str, json.dumps(meta or {}), source,
                    importance, int(pinned), h, now, now,
                    _expires_at if _expires_specified else (now + ttl_days * DAY if ttl_days else None),
                ],
            )
            for rid in replaced:
                c.execute(
                    "UPDATE memories SET superseded_by=?, superseded_at=?, updated_at=max(?, updated_at + 0.001)"
                    " WHERE id=?", [new_id, now, now, rid]
                )
            if vec is not None:
                c.execute(
                    "INSERT INTO vectors(memory_id, model, vec) VALUES (?,?,?)", [new_id, self.embedder.name, vec]
                )
            elif embedding_owner:
                c.execute("INSERT INTO pending_embeddings VALUES (?,?)", [new_id, embedding_owner])
            self._link_entities(c, new_id, content, now)
            self._link_relations(c, new_id, scope, kind, content, meta or {}, source, now)
            if not key and not replaced:
                self._link_correction(c, new_id, content, scope, active, active_params)
        status = "created" if not replaced else ("refined" if refined else "superseded")
        return RememberResult(new_id, status, replaced, redacted, correction)

    def _claim_correction(self, c, content, scope, kind, active, active_params):
        q = T.fts_query(content)
        rows = []
        if q:
            rows = c.execute(
                f"SELECT m.* FROM memories_fts f JOIN memories m ON m.rowid=f.rowid "
                f"WHERE memories_fts MATCH ? AND m.scope=? AND m.kind=? AND {active} "
                f"ORDER BY m.created_at DESC LIMIT 10",
                [q, scope, kind, *active_params],
            ).fetchall()
        if not rows:
            rows = c.execute(
                f"SELECT m.* FROM memories m WHERE scope=? AND kind=? AND {active} "
                f"ORDER BY created_at DESC LIMIT 10",
                [scope, kind, *active_params],
            ).fetchall()
        if not rows:
            return None
        from . import claims
        matches = []
        for row in rows:
            if claims.relation(row["content"], content) == "correct":
                strict = claims.relation(row["content"], content, allow_cue_relaxation=False) == "correct"
                matches.append((row, strict))
        if not matches:
            return None
        if len(matches) == 1:
            return matches[0][0]
        new_claim = claims.parse(content)
        overlapping = []
        if new_claim is not None:
            for row, strict in matches:
                old_claim = claims.parse(row["content"])
                if (old_claim is not None and old_claim.attribute == new_claim.attribute
                        and old_claim.frame & new_claim.frame):
                    overlapping.append((row, strict))
        if len(overlapping) == 1:
            chosen = overlapping[0][0]
            if all(not strict for row, strict in matches if row["id"] != chosen["id"]):
                return chosen
        return None

    def _link_correction(self, c, new_id, content, scope, active, active_params) -> list[str]:
        """Link an unkeyed correction to the statement it corrects (invalidate, never delete).

        "Actually my editor is Helix, not Vim" names what it rejects. An earlier active memory in
        the same scope that states the rejected term and shares another term with the correction
        gets ``meta.conflicts_with`` + ``meta.corrected_by`` (the new id), and the correction gets
        ``meta.conflicts_with`` (the old ids). Recall ranks a corrected statement below its
        correction; nothing is superseded or removed, so a wrong guess costs only rank."""
        if not _CORRECTION_MARK.search(content):
            return []
        from . import review as _review
        rejected = {T._stem(t) for m in _REJECTS.finditer(content) for t in T.tokens(m.group(1))}
        moves = list(_MOVED_FROM.finditer(content))
        rejected |= {T._stem(t) for m in moves for t in T.tokens(m.group(1))}
        if not rejected:
            return []
        new_terms = T.term_set(content)
        # "We moved the billing service from Fly to X": the subject is what precedes "from".
        verbs = {T._stem(t) for m in moves for t in T.tokens(m.group(0).split()[0])}
        subjects = [T.term_set(content[:m.start(1)]) - verbs - rejected for m in moves]
        rows = c.execute(
            f"SELECT m.* FROM memories m WHERE m.scope=? AND m.id<>? AND m.kind NOT IN ('episode', 'candidate') "
            f"AND {active} ORDER BY m.created_at DESC LIMIT 500", [scope, new_id, *active_params]).fetchall()
        linked = []
        for row in rows:
            terms = T.term_set(row["content"])
            terms |= {T._stem(p) for t in terms for p in re.split(r"[.\-_/]", t) if p}  # "Fly.io" names "fly"
            if not (terms & rejected) or not ((terms & new_terms) - rejected):
                continue
            if "not" in T.polarity(row["content"]) or _REJECTS.search(row["content"]):
                continue  # the old row already says "not X": it agrees with the correction
            if subjects and not _REJECTS.search(content) and all(
                    (subj - terms) and (terms - new_terms - rejected) for subj in subjects):
                continue  # both name something the other does not ("billing" vs "analytics"): another subject
            meta = json.loads(row["meta"] or "{}")
            meta["conflicts_with"] = list(dict.fromkeys([*(meta.get("conflicts_with") or []), new_id]))
            meta["corrected_by"] = new_id
            c.execute("UPDATE memories SET meta=? WHERE id=?", [json.dumps(meta), row["id"]])
            linked.append(row["id"])
            if len(linked) >= 3:
                break
        if linked:
            mine = json.loads(c.execute("SELECT meta FROM memories WHERE id=?", [new_id]).fetchone()[0] or "{}")
            mine["conflicts_with"] = linked
            c.execute("UPDATE memories SET meta=? WHERE id=?", [json.dumps(mine), new_id])
        return linked

    def _near_duplicate(self, c, content, scope, kind, active, active_params):
        q = T.fts_query(content)
        if not q:
            return None
        rows = c.execute(
            f"SELECT m.* FROM memories_fts f JOIN memories m ON m.rowid=f.rowid "
            f"WHERE memories_fts MATCH ? AND m.scope=? AND m.kind=? AND {active} "
            f"ORDER BY bm25(memories_fts) LIMIT 5",
            [q, scope, kind, *active_params],
        ).fetchall()
        new_terms = T.term_set(content)
        new_pol = T.polarity(content)
        for row in rows:
            if T.polarity(row["content"]) != new_pol:
                continue
            old_terms = T.term_set(row["content"])
            if T.jaccard(new_terms, old_terms) >= self.w.dup_jaccard:
                return row, "dup"
            if (
                len(old_terms) >= 3
                and len(new_terms) > len(old_terms)
                and T.containment(new_terms, old_terms) >= self.w.refine_containment
            ):
                return row, "refine"
        return None

    def update(self, memory_id: str, content: str | None = None, *, scrub_secrets: bool = True,
               embedding_owner: str | None = None, expected_revision: str | None = None,
               **changes: Any) -> RememberResult:
        """Revise a memory. Content changes create a new version (history preserved).

        ``expected_revision`` (from recall or history) makes the write conditional: when the memory
        changed since it was read, ``RevisionConflict`` is raised and nothing is written."""
        old = self.get(memory_id)
        if expected_revision is not None and old is not None and old.revision != str(expected_revision):
            raise RevisionConflict(memory_id, old.revision, str(expected_revision), old.superseded_by)
        if old is None or old.superseded_by or old.deleted_at:
            raise KeyError(f"no active memory {memory_id!r}")
        if content is None or content.strip() == old.content:
            if any(k in changes for k in ("importance", "pinned", "kind", "source", "expires_at", "tags", "meta")):
                with self._write() as c:
                    _check_revision(c, memory_id, expected_revision)
                    row = c.execute("SELECT * FROM memories WHERE id=?", [memory_id]).fetchone()
                    cur = Memory.from_row(row) if row is not None else old
                    # Only real changes are written: a no-op must not advance ``updated_at`` past a
                    # peer's tombstone cutoff.
                    sets, params = [], []
                    for k in ("importance", "pinned", "kind", "source", "expires_at"):
                        if k not in changes:
                            continue
                        value = int(changes[k]) if k == "pinned" else changes[k]
                        if value != (int(cur.pinned) if k == "pinned" else getattr(cur, k)):
                            sets.append(f"{k}=?")
                            params.append(value)
                    if "tags" in changes:
                        tag_str = " ".join(changes["tags"])
                        if tag_str.split() != cur.tags:
                            sets.append("tags=?")
                            params.append(tag_str)
                    if "meta" in changes:
                        meta = {**cur.meta, **changes["meta"]}
                        # Compared as JSON, so that 1, 1.0 and true count as different values.
                        if json.dumps(meta, sort_keys=True) != json.dumps(cur.meta, sort_keys=True):
                            sets.append("meta=?")
                            params.append(json.dumps(meta))
                    if sets:
                        c.execute(
                            f"UPDATE memories SET {', '.join(sets)}, updated_at=? WHERE id=?",
                            [*params, max(self.clock(), cur.updated_at + 0.001), memory_id],
                        )
                        fresh = c.execute("SELECT * FROM memories WHERE id=?", [memory_id]).fetchone()
                        if fresh is not None:
                            mem = Memory.from_row(fresh)
                            self._link_relations(c, mem.id, mem.scope, mem.kind, mem.content,
                                                 mem.meta, mem.source, self.clock())
            return RememberResult(memory_id, "updated")
        res = self.remember(
            content,
            scope=old.scope,
            kind=changes.get("kind", old.kind),
            key=old.key,
            tags=changes.get("tags", old.tags),
            importance=changes.get("importance", old.importance),
            pinned=changes.get("pinned", old.pinned),
            source=changes.get("source", old.source),
            meta={**(old.meta if "origin" not in changes.get("meta", {}) else
                     {k: v for k, v in old.meta.items() if k not in _WRITE_PROVENANCE}),
                  **changes.get("meta", {})},
            replaces=memory_id,
            _expires_at=changes.get("expires_at", old.expires_at),
            _expires_specified=True,
            scrub_secrets=scrub_secrets,
            embedding_owner=embedding_owner,
            _expected_revision=None if expected_revision is None else str(expected_revision),
        )
        return res

    def supersede(self, old_id: str, new_id: str) -> bool:
        """Mark ``old_id`` as replaced by ``new_id`` (history kept). False when old is already gone."""
        with self._write() as c:
            n = c.execute(
                "UPDATE memories SET superseded_by=?, superseded_at=?, updated_at=max(?, updated_at + 0.001)"
                " WHERE id=? AND superseded_by IS NULL AND deleted_at IS NULL",
                [new_id, (now := self.clock()), now, old_id]).rowcount
        return bool(n)

    def forget(self, memory_id: str | None = None, *, scope: str | None = None, key: str | None = None,
               hard: bool = False, expected_revision: str | None = None,
               allowed: Callable[[str], bool] | None = None) -> int:
        """Soft-delete (default) or hard-delete by id, or by scope+key. Returns rows affected.

        A hard delete is a real delete: the row, every older version it replaced, its vectors, its
        search-index entries and any entity that only it mentioned are removed, and the freed pages
        are zeroed and the WAL emptied (best effort when another connection holds a read lock).

        ``allowed`` (a scope predicate) limits a hard delete to versions the caller may touch: a
        replaced version in another scope is neither deleted nor followed.
        """
        if memory_id:
            where, params = "id=?", [memory_id]
        elif scope and key:
            where, params = "scope=? AND key=?", [scope.strip("/"), key]
        else:
            raise ValueError("forget needs an id, or scope and key")
        if expected_revision is not None and not memory_id:
            raise ValueError("expected_revision needs an id")
        if not hard:
            with self._write() as c:
                if memory_id:
                    _check_revision(c, memory_id, expected_revision)
                return c.execute(
                    f"UPDATE memories SET deleted_at=?, updated_at=max(?, updated_at + 0.001)"
                    f" WHERE {where} AND deleted_at IS NULL", [(now := self.clock()), now, *params]
                ).rowcount
        with self._write() as c:
            if memory_id:
                _check_revision(c, memory_id, expected_revision)
            ids = [r[0] for r in c.execute(f"SELECT id FROM memories WHERE {where}", params)]
            n = self._hard_delete(c, ids, allowed=allowed)
            if n:  # set under the lock, in the deleting transaction: the outermost commit scrubs
                self._pending_scrub = True
        return n

    def _hard_delete(self, c: sqlite3.Connection, ids: Iterable[str], *, at: float | None = None,
                     allowed: Callable[[str], bool] | None = None, cutoff: float | None = None,
                     scope: str | None = None, cascade: bool = True,
                     versions: dict[str, float | None] | None = None,
                     claims: dict[str, str | None] | None = None,
                     revisions: dict[str, Iterable[str]] | None = None,
                     scope_cutoffs: dict[str, dict[str, float]] | None = None,
                     rev_bounds: dict[str, dict[str, float]] | None = None) -> int:
        """Inside a write transaction: delete ``ids`` and every older version they replaced, and
        leave a tombstone for each, so the delete and its tombstone commit (or fail) together.

        ``cutoff`` and ``scope`` (a peer's tombstone) spare older versions written after the cutoff
        or living in another scope; they are neither deleted nor followed. ``cascade=False`` deletes
        only ``ids`` (a peer sends its own tombstone for every version it deleted)."""
        seen = set(i for i in ids if i)
        frontier = list(seen) if cascade else []
        while frontier:  # older versions this row replaced, transitively
            marks = ",".join("?" * len(frontier))
            frontier = [r[0] for r in c.execute(
                f"SELECT id, scope, updated_at FROM memories WHERE superseded_by IN ({marks})", frontier)
                if r[0] not in seen and (allowed is None or allowed(r[1]))
                and (scope is None or r[1] == scope)
                and (cutoff is None or float(r[2] or 0) <= cutoff)]
            seen.update(frontier)
        doomed = sorted(seen)
        scopes = {i: scope for i in doomed} if scope and not cascade else None
        self._add_tombstones(c, doomed, at=at, scopes=scopes, versions=versions, claims=claims,
                             revisions=revisions, scope_cutoffs=scope_cutoffs, rev_bounds=rev_bounds)
        n = 0
        for i in range(0, len(doomed), 500):
            chunk = doomed[i:i + 500]
            n += c.execute(f"DELETE FROM memories WHERE id IN ({','.join('?' * len(chunk))})", chunk).rowcount
        if doomed and c.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='conflict_dismissals'").fetchone():
            c.execute("DELETE FROM conflict_dismissals WHERE a NOT IN (SELECT id FROM memories)"
                      " OR b NOT IN (SELECT id FROM memories)")
        c.execute("DELETE FROM entities WHERE NOT EXISTS (SELECT 1 FROM memory_entities me WHERE me.entity_key=entities.key)")
        self._term_cache.clear()  # forgotten words do not stay behind in memory
        T.porter_stem.cache_clear()
        self._stats_cache.clear()
        return n

    # ------------------------------------------------------------------ tombstones
    # A hard delete leaves only the bare id (no text) in ``tombstones``, so a sync merge or an
    # import from a stale copy cannot bring the memory back. The table is created on first use
    # inside the writing transaction, so the schema version (and older readers) are unaffected.
    # ``scope`` (added later, nullable) lets a scoped sync bundle carry only its own tombstones.
    # ``row_updated_at`` (also nullable) is the ``updated_at`` of the row version that was deleted:
    # a causal marker that, unlike the deleting machine's wall clock, tells a peer which edits the
    # delete had seen. A later edit always has a larger ``updated_at`` (see ``update``).
    _TOMBSTONES_DDL = "CREATE TABLE IF NOT EXISTS tombstones (id TEXT PRIMARY KEY, deleted_at REAL NOT NULL, scope TEXT)"

    @staticmethod
    def _tombstone_cols(c: sqlite3.Connection) -> set[str]:
        return {r[1] for r in c.execute("PRAGMA table_info(tombstones)")}

    def _add_tombstones(self, c: sqlite3.Connection, ids: Iterable[str], *, at: float | None = None,
                        scopes: dict[str, str | None] | None = None,
                        versions: dict[str, float | None] | None = None,
                        claims: dict[str, str | None] | None = None,
                        revisions: dict[str, Iterable[str]] | None = None,
                        scope_cutoffs: dict[str, dict[str, float]] | None = None,
                        rev_bounds: dict[str, dict[str, float]] | None = None,
                        include_local: bool = True) -> None:
        """Record tombstones for ``ids``. Call before deleting the rows, so their scope is known.

        ``claims`` are vault claim hashes carried by a peer or backup tombstone; a local vault row's
        own claim hash takes precedence over them. ``revisions`` are the deleted versions a peer or
        backup tombstone names (bare hashes); a local row's own revision is always added.
        ``scope_cutoffs`` maps each id to its explicit per-scope cutoffs (``{}`` for revision-only).
        ``rev_bounds`` maps each id to per-revision legacy-match timestamp bounds.

        A second tombstone for an id only widens the first: scopes, revisions, per-scope cutoffs,
        and per-revision bounds are unioned without inflating another scope or revision's bound."""
        ids = list(dict.fromkeys(i for i in ids if i))
        if not ids:
            return
        c.execute(self._TOMBSTONES_DDL)
        cols = self._tombstone_cols(c)
        for col, ddl in (("scope", "TEXT"), ("row_updated_at", "REAL"), ("claim_hash", "TEXT"),
                         ("revisions", "TEXT"), ("scope_cutoffs", "TEXT"), ("rev_bounds", "TEXT")):
            if col not in cols:
                c.execute(f"ALTER TABLE tombstones ADD COLUMN {col} {ddl}")
        scopes, versions = dict(scopes or {}), dict(versions or {})
        claims = {k: v for k, v in (claims or {}).items() if v}
        named = {k: set(_revision_set(list(v or ()))) for k, v in (revisions or {}).items()}
        in_cutoffs = {k: dict(v) for k, v in (scope_cutoffs or {}).items()}
        in_rbounds = {k: dict(v) for k, v in (rev_bounds or {}).items()}
        stored: dict[str, Any] = {}
        local_rows: dict[str, tuple[str, float]] = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            stored.update((r["id"], r) for r in c.execute(
                "SELECT id, deleted_at, scope, row_updated_at, claim_hash, revisions, scope_cutoffs, rev_bounds"
                f" FROM tombstones WHERE id IN ({marks})", chunk))
            if not include_local:
                continue
            for r in c.execute(f"SELECT * FROM memories WHERE id IN ({marks})", chunk):
                mid = r["id"]
                scopes[mid] = _merged_scope(scopes.get(mid), r["scope"])
                versions.setdefault(mid, r["updated_at"])
                local_rows[mid] = (r["scope"], float(r["updated_at"] or 0))
                try:
                    lrev = Memory.from_row(r).revision
                    named.setdefault(mid, set()).add(lrev)
                    if r["updated_at"] is not None:
                        in_rbounds.setdefault(mid, {})[lrev] = max(
                            in_rbounds.get(mid, {}).get(lrev, float(r["updated_at"])), float(r["updated_at"]))
                except (TypeError, ValueError, AttributeError):
                    pass  # a malformed row has no revision; the delete itself must still happen
                if '"vault_root"' in (r["meta"] or ""):
                    try:
                        root = (json.loads(r["meta"]) or {}).get("vault_root")
                    except ValueError:
                        root = None
                    if root:
                        claims[mid] = self.vault_claim_hash(root, r["content"])
                        if mid in stored:  # the row being deleted knows its claim best
                            stored[mid] = {**dict(stored[mid]), "claim_hash": None}
        now = self.clock() if at is None else at
        records = []
        for mid in ids:
            when, scope, version = now, _merged_scope(scopes.get(mid)), versions.get(mid)
            claim, revs = claims.get(mid), named.get(mid, set())
            if mid in in_cutoffs:
                cuts = dict(in_cutoffs[mid])
            else:
                base_cut = float(version if version is not None else when)
                cuts = _parse_scope_cutoffs(None, scope, base_cut)
            rbounds = _parse_rev_bounds(in_rbounds.get(mid), revs, version)
            old = stored.get(mid)
            if old is not None:
                old_cuts = _parse_scope_cutoffs(
                    old["scope_cutoffs"], old["scope"],
                    old["row_updated_at"] if old["row_updated_at"] is not None else old["deleted_at"],
                )
                for k, v in cuts.items():
                    old_cuts[k] = max(old_cuts.get(k, v), v)
                cuts = old_cuts
                old_revs = _revision_set(old["revisions"])
                old_rbounds = _parse_rev_bounds(
                    old["rev_bounds"], old_revs,
                    old["row_updated_at"] if old["row_updated_at"] is not None else old["deleted_at"],
                )
                for k, v in rbounds.items():
                    old_rbounds[k] = max(old_rbounds.get(k, v), v)
                rbounds = old_rbounds
                scope = None if old["scope"] is None else _merged_scope(old["scope"], scope)
                when = max(old["deleted_at"], when)
                claim = old["claim_hash"] or claim
                revs = revs | old_revs
                if not cuts and (old["row_updated_at"] is not None or version is not None):
                    vals = [v for v in (old["row_updated_at"], version) if v is not None]
                    version = max(vals)
            has_ver = (
                version is not None
                or (old is not None and old["row_updated_at"] is not None)
                or (mid in in_cutoffs and bool(cuts))
            )
            row_ver = (max(cuts.values()) if cuts else version) if has_ver else None
            records.append((
                mid, when, scope, row_ver, claim,
                json.dumps(sorted(revs)) if revs else None,
                json.dumps(cuts, sort_keys=True),
                json.dumps(rbounds, sort_keys=True) if rbounds else None,
            ))
        c.executemany(
            "INSERT OR REPLACE INTO tombstones"
            "(id, deleted_at, scope, row_updated_at, claim_hash, revisions, scope_cutoffs, rev_bounds)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", records)

    @staticmethod
    def _clear_tombstone_scope_cutoff(c: sqlite3.Connection, mid: str, scope: str) -> None:
        """Drop a scope's cutoff after a newer distinct revision outlives it, keeping revisions and other scopes."""
        have = MemoryStore._tombstone_cols(c)
        cols = ", ".join(k if k in have else "NULL"
                         for k in ("deleted_at", "scope", "row_updated_at", "revisions", "scope_cutoffs"))
        row = c.execute(f"SELECT {cols} FROM tombstones WHERE id=?", [mid]).fetchone()
        if row is None:
            return
        cuts = _parse_scope_cutoffs(
            row[4], row[1], row[2] if row[2] is not None else row[0],
        )
        key = str(scope).strip().strip("/")
        cuts.pop(key, None)
        cuts.pop("", None)
        revs = _revision_set(row[3])
        if not cuts and not revs:
            c.execute("DELETE FROM tombstones WHERE id=?", [mid])
            return
        if "scope_cutoffs" not in have:
            c.execute("ALTER TABLE tombstones ADD COLUMN scope_cutoffs TEXT")
        if "row_updated_at" not in have:
            c.execute("ALTER TABLE tombstones ADD COLUMN row_updated_at REAL")
        new_ver = max(cuts.values()) if cuts else row[2]
        c.execute(
            "UPDATE tombstones SET scope_cutoffs=?, row_updated_at=? WHERE id=?",
            [json.dumps(cuts, sort_keys=True), new_ver, mid],
        )

    @staticmethod
    def vault_claim_hash(vault_root: str, content: str) -> str:
        """Opaque one-way id of "this text, imported from this vault": no text or path is recoverable."""
        import hashlib
        norm = hashlib.sha256((content or "").replace("\r\n", "\n").strip().encode("utf-8")).hexdigest()[:16]
        return hashlib.sha256(f"{vault_root}\0{norm}".encode()).hexdigest()[:32]

    def vault_claim_tombstones(self, vault_root: str, contents: Iterable[str]) -> list[str]:
        """Ids of hard-deleted vault imports whose text (from this vault) equals one of ``contents``."""
        hashes = sorted({self.vault_claim_hash(vault_root, t) for t in contents})
        with self._lock:
            self._ensure_fresh()
            c = self._conn
            if not hashes or not c.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tombstones'").fetchone() \
                    or "claim_hash" not in self._tombstone_cols(c):
                return []
            return [r[0] for r in c.execute(
                f"SELECT id FROM tombstones WHERE claim_hash IN ({','.join('?' * len(hashes))}) ORDER BY id", hashes)]

    @staticmethod
    def _tombstoned(c: sqlite3.Connection, ids: Iterable[str]) -> set[str]:
        rules = MemoryStore._tombstone_rules(c, ids)
        if not rules:
            return set()
        # A revision-only replay guard (no active cutoffs) kept alongside a surviving live row
        # blocks old forgotten revisions without marking the live memory itself as tombstoned.
        live: set[str] = set()
        rids = list(rules)
        for i in range(0, len(rids), 500):
            chunk = rids[i:i + 500]
            live.update(r[0] for r in c.execute(
                f"SELECT id FROM memories WHERE id IN ({','.join('?' * len(chunk))})", chunk))
        return {mid for mid, (cuts, _, _, _, _) in rules.items() if cuts or mid not in live}

    @staticmethod
    def _tombstone_rules(c: sqlite3.Connection,
                         ids: Iterable[str]) -> dict[str, tuple[dict[str, float], str | None, frozenset[str], dict[str, float], float]]:
        """Stored tombstones as ``id -> (per_scope_cutoffs, scope, revisions, rev_bounds, fallback)``."""
        ids = [i for i in ids if i]
        if not ids or not c.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tombstones'").fetchone():
            return {}
        have = MemoryStore._tombstone_cols(c)
        cols = ", ".join(k if k in have else "NULL"
                         for k in ("row_updated_at", "scope", "revisions", "scope_cutoffs", "rev_bounds"))
        out: dict[str, tuple[dict[str, float], str | None, frozenset[str], dict[str, float], float]] = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            q = f"SELECT id, deleted_at, {cols} FROM tombstones WHERE id IN ({','.join('?' * len(chunk))})"
            for r in c.execute(q, chunk):
                fallback = float(r[2] if r[2] is not None else r[1] or 0)
                cuts = _parse_scope_cutoffs(r[5], r[3], fallback)
                revs = _revision_set(r[4])
                rbounds = _parse_rev_bounds(r[6], revs, fallback)
                out[r[0]] = (cuts, r[3], revs, rbounds, fallback)
        return out

    @staticmethod
    def _tombstone_state(c: sqlite3.Connection,
                         ids: Iterable[str]) -> dict[str, tuple[float, str | None, frozenset[str]]]:
        """Stored tombstones as ``id -> (cutoff, scope, revisions)``; cutoff is ``row_updated_at``
        else ``deleted_at``."""
        out: dict[str, tuple[float, str | None, frozenset[str]]] = {}
        for mid, (cuts, scope, revs, _, _) in MemoryStore._tombstone_rules(c, ids).items():
            out[mid] = (max(cuts.values()) if cuts else 0.0, scope, revs)
        return out

    def tombstones(self) -> list[dict[str, Any]]:
        """Ids removed by a hard delete (``{"id", "deleted_at", ...}``), oldest first. No text is kept."""
        with self._lock:
            self._ensure_fresh()
            c = self._conn
            if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tombstones'").fetchone():
                return []
            have = self._tombstone_cols(c)
            cols = ", ".join(k for k in ("id", "deleted_at", "scope", "row_updated_at", "claim_hash",
                                         "revisions", "scope_cutoffs", "rev_bounds") if k in have)
            out = [dict(r) for r in c.execute(f"SELECT {cols} FROM tombstones ORDER BY deleted_at, id")]
        for t in out:
            if t.get("revisions") is not None:
                t["revisions"] = sorted(_revision_set(t["revisions"]))
            if "scope_cutoffs" in t and t["scope_cutoffs"] is not None:
                t["scope_cutoffs"] = _parse_scope_cutoffs(t["scope_cutoffs"])
            if "rev_bounds" in t and t["rev_bounds"] is not None:
                t["rev_bounds"] = _parse_rev_bounds(t["rev_bounds"])
        return out

    def is_tombstoned(self, memory_id: str) -> bool:
        with self._lock:
            self._ensure_fresh()
            return bool(self._tombstoned(self._conn, [memory_id]))

    def _scrub_indexes(self) -> None:
        """Rewrite the FTS segments and empty the WAL so deleted text does not linger on disk."""
        try:
            with self._write() as c:
                c.execute("INSERT INTO memories_fts(memories_fts) VALUES ('optimize')")
                c.execute("INSERT INTO memories_tri(memories_tri) VALUES ('optimize')")
            with self._lock:
                self._checkpoint_truncate()
        except sqlite3.Error as exc:  # best effort: the delete itself already committed
            log.warning("could not scrub indexes after hard delete: %s", exc)

    def _checkpoint_truncate(self) -> None:
        """Empty the WAL; if a reader blocks it, remember to retry on the next commit and on close."""
        try:
            row = self._conn.execute("PRAGMA wal_checkpoint(" + "TRUNC" + "ATE)").fetchone()
            busy = int(row[0]) if row else 0
        except sqlite3.Error as exc:
            log.warning("could not truncate WAL after hard delete: %s; will retry", exc)
            self._wal_scrub_pending = True
            return
        if busy:
            log.warning("could not truncate WAL after hard delete (reader active); will retry")
        self._wal_scrub_pending = bool(busy)

    # ------------------------------------------------------------------ read
    def get(self, memory_id: str) -> Memory | None:
        rows = self._q("SELECT * FROM memories WHERE id=?", [memory_id])
        return Memory.from_row(rows[0]) if rows else None

    def history(self, memory_id: str | None = None, *, scope: str | None = None, key: str | None = None,
                allowed: Callable[[str], bool] | None = None) -> list[Memory]:
        """All versions of a fact, oldest first.

        ``allowed`` (a scope predicate) stops the walk at a version the caller may not read, so a
        chain that crosses into another profile's scope is never followed."""
        ok = (lambda m: m is not None) if allowed is None else (lambda m: m is not None and allowed(m.scope))
        if scope and key:
            rows = self._q("SELECT * FROM memories WHERE scope=? AND key=? ORDER BY created_at", [scope.strip("/"), key])
            return [m for m in map(Memory.from_row, rows) if ok(m)]
        if not memory_id:
            raise ValueError("history needs an id, or scope and key")
        chain: list[Memory] = []
        seen: set[str] = set()
        cur = self.get(memory_id)
        if not ok(cur):
            return []
        # walk back to the root
        while ok(cur) and cur.id not in seen:
            seen.add(cur.id)
            chain.insert(0, cur)
            prev = self._q("SELECT * FROM memories WHERE superseded_by=? ORDER BY created_at DESC LIMIT 1", [cur.id])
            cur = Memory.from_row(prev[0]) if prev else None
        # walk forward
        cur = chain[-1] if chain else None
        while cur is not None and cur.superseded_by and cur.superseded_by not in seen:
            nxt = self.get(cur.superseded_by)
            if not ok(nxt):
                break
            seen.add(nxt.id)
            chain.append(nxt)
            cur = nxt
        return chain

    def _scope_filter(self, scope: str | Sequence[str] | None, inherit: bool) -> tuple[str, list[str]]:
        if scope is None:
            return "1", []
        scopes = [scope] if isinstance(scope, str) else list(scope)
        allowed: list[str] = []
        for s in scopes:
            allowed += scope_chain(s) if inherit else [s.strip("/") or "global"]
        allowed = list(dict.fromkeys(allowed))
        return f"m.scope IN ({','.join('?' * len(allowed))})", allowed

    def recall(
        self,
        query: str = "",
        *,
        scope: str | Sequence[str] | None = None,
        inherit: bool = True,
        kinds: Sequence[str] | None = None,
        exclude_kinds: Sequence[str] | None = None,
        tags: Sequence[str] | None = None,
        k: int = 8,
        budget_tokens: int | None = None,
        as_of: float | None = None,
        touch: bool = True,
        explain: bool = False,
        lexical_only: bool = False,
        expand_entities: bool = True,
    ) -> list[Memory]:
        """Hybrid retrieval: BM25 (Porter) + trigram fuzzy + optional vectors, fused by per-channel normalized scores,
        then re-weighted by recency, importance, reinforcement and pinning.

        ``scope='project/x'`` also searches parents ('project', 'global') unless ``inherit=False``.
        ``budget_tokens`` packs the best memories that fit, instead of a fixed ``k``.
        ``as_of`` (unix time) answers "what did I believe then?" including superseded versions.
        ``expand_entities=False`` disables one-hop entity expansion.
        """
        w = self.w
        active, aparams = self._active_sql("m", as_of)
        scope_sql, sparams = self._scope_filter(scope, inherit)
        extra, eparams = "", []
        if kinds:
            extra += f" AND m.kind IN ({','.join('?' * len(kinds))})"
            eparams += list(kinds)
        if exclude_kinds:
            extra += f" AND m.kind NOT IN ({','.join('?' * len(exclude_kinds))})"
            eparams += list(exclude_kinds)
        for tag in tags or ():
            extra += " AND (' ' || m.tags || ' ') LIKE ?"
            eparams.append(f"% {tag.lower()} %")
        base_where = f"{active} AND {scope_sql}{extra}"
        base_params = [*aparams, *sparams, *eparams]
        n = max(w.candidates, k * 3)

        query = (query or "").strip()
        if not query:
            return self._browse(base_where, base_params, k, budget_tokens, touch)

        now = as_of or self.clock()
        tw = _temporal.parse_time_window(query, now) if w.temporal > 0 else None
        subs = T.sub_queries(query) if w.sub_query > 0 else []

        qvecs: dict[str, list[float]] = {}
        if not lexical_only and w.vector > 0 and self.embedder:
            try:
                all_q = [query, *subs]
                # A recall query is user-typed text, so it gets the same scrub as stored content
                # before it can leave the process: a pasted credential must not reach the embedding
                # endpoint. Stored vectors are always of redacted content, so redacted queries embed
                # consistently with them. Keys stay the original text; ranking is unaffected.
                egress_q = [_secrets.redact_secrets(qt)[0] for qt in all_q]
                embed = getattr(self.embedder, "embed_query", self.embedder.embed)
                for qt, vec in zip(all_q, embed(egress_q)):
                    qvecs[qt] = vec
            except Exception as exc:
                log.warning("vector channel unavailable: %s", exc)

        scored = self._rank_once(query, base_where, base_params, n, now, tw, qvecs.get(query), explain)
        if subs and scored:
            by_id = {m.id: m for m in scored}
            top_full = scored[0].score or 1.0
            sub_n = max(30, k * 2)
            for sq in subs:
                smems = self._rank_once(sq, base_where, base_params, sub_n, now, tw, qvecs.get(sq), explain)
                if not smems:
                    continue
                top_sub = smems[0].score or 1.0
                for m in smems:
                    sc = round(((m.score or 0.0) / top_sub) * top_full * w.sub_query, 6)
                    if m.id not in by_id or sc > (by_id[m.id].score or 0.0):
                        m.score = sc
                        if explain and m.why is not None:
                            m.why["sub_query"] = sq
                        by_id[m.id] = m
            scored = sorted(by_id.values(), key=lambda m: m.score or 0, reverse=True)

        if not lexical_only and self.reranker and w.rerank > 0 and len(scored) > 1:
            scored = self._rerank(query, scored, explain)

        if expand_entities and w.entity_hop > 0 and scored:
            scored = self._expand_entities(scored, base_where, base_params, k, now, explain)

        if w.neighbor > 0 and scored:
            scored = self._expand_neighbors(scored, base_where, base_params, k, explain)

        scored = self._demote_corrected(scored)
        if w.mmr > 0:
            scored = self._mmr(scored, w.mmr)
        out = self._pack(scored, k, budget_tokens)
        if w.neighbor > 0 and any(getattr(m, "_context_of", None) for m in out):
            # A reply is context: never return it without its question. Refill a fixed-k result.
            ids = {m.id for m in out}
            out = [m for m in out if getattr(m, "_context_of", None) in (None, *ids)]
            if not budget_tokens and len(out) < k:
                ids = {m.id for m in out}
                out += [m for m in scored if m.id not in ids and getattr(m, "_context_of", None) is None][:k - len(out)]
                out.sort(key=lambda m: m.score or 0, reverse=True)
        if touch and as_of is None:
            self._touch([m.id for m in out])
        return out

    @staticmethod
    def _demote_corrected(scored: list[Memory]) -> list[Memory]:
        """A statement whose correction is also a hit ranks just below that correction."""
        by_id = {m.id: m for m in scored}
        moved = False
        for m in scored:
            fix = by_id.get((m.meta or {}).get("corrected_by") or "")
            if fix is not None and (m.score or 0) >= (fix.score or 0):
                m.score = round((fix.score or 0) * 0.9, 6)
                moved = True
        if moved:
            scored.sort(key=lambda m: m.score or 0, reverse=True)
        return scored

    def _rank_once(
        self,
        query: str,
        base_where: str,
        base_params: list[Any],
        n: int,
        now: float,
        tw: _temporal.TimeWindow | None,
        qvec: Sequence[float] | None,
        explain: bool,
    ) -> list[Memory]:
        w = self.w
        # Each channel yields {id: raw_score}; scores are normalized per channel (score / channel max)
        # and combined as a weighted mean, so a strong BM25 match is not flattened the way rank-only
        # fusion (RRF) flattens it.
        channels: dict[str, dict[str, float]] = {}
        rows_by_id: dict[str, sqlite3.Row] = {}

        # One snapshot: the candidates are scored from a few columns and only the winners are then
        # read whole, so both reads must see the same rows.
        with self._snapshot():
            if w.fts > 0 and (fq := T.fts_query(query)):
                # FTS5's bm25() takes its statistics from every row in the index, so rows in scopes the
                # caller cannot see would shift this caller's ranking. FTS finds the candidates; they
                # are scored with BM25 statistics from the rows the caller can see (``base_where``).
                # Every visible match is scored (no FTS5-ordered cutoff), so the result cannot depend
                # on rows in other scopes.
                rows = self._q(
                    f"SELECT m.id, m.rowid, m.content, m.tags, m.key FROM memories_fts f JOIN memories m ON m.rowid=f.rowid "
                    f"WHERE memories_fts MATCH ? AND {base_where} ORDER BY m.rowid",
                    [fq, *base_params],
                )
                if rows:
                    local = self._visible_bm25(fq, rows, base_where, base_params)
                    rowid = {r["id"]: r["rowid"] for r in rows}
                    top_ids = sorted(local, key=lambda mid: (-local[mid], rowid[mid]))[:n]
                    channels["fts"] = {mid: local[mid] for mid in top_ids}

            if w.trigram > 0 and (tq := T.trigram_query(query)):
                grams = list(dict.fromkeys(tq.split(" OR ")))  # the quoted grams as trigram_query built them
                need = max(1, math.ceil(w.min_trigram_overlap * len(grams) - 1e-9))
                sub = " UNION ALL ".join("SELECT rowid FROM memories_tri WHERE memories_tri MATCH ?"
                                        for _ in grams)
                rows = self._q(
                    f"SELECT m.id, m.rowid, c.n FROM (SELECT rowid, count(*) AS n FROM ({sub}) GROUP BY rowid"
                    f" HAVING count(*) >= ?) c JOIN memories m ON m.rowid=c.rowid WHERE {base_where}",
                    [*grams, need, *base_params],
                )
                tri: dict[str, tuple[float, int]] = {}
                for r in rows:
                    overlap = r["n"] / len(grams)
                    if overlap >= w.min_trigram_overlap:
                        tri[r["id"]] = (overlap, r["rowid"])
                top = sorted(tri, key=lambda mid: (-tri[mid][0], tri[mid][1]))[:n]
                channels["trigram"] = {mid: tri[mid][0] for mid in top}

            if w.vector > 0 and self.embedder and qvec is not None:
                vrows = self._q(
                    f"SELECT v.memory_id, v.vec FROM vectors v JOIN memories m ON m.id=v.memory_id "
                    f"WHERE v.model=? AND {base_where}",
                    [self.embedder.name, *base_params],
                )
                hits = _embed.top_k(qvec, [(r[0], r[1]) for r in vrows], n)
                channels["vector"] = {mid: max(0.0, sim) for mid, sim in hits if sim >= w.min_cosine}

            winners = list(dict.fromkeys(mid for scores in channels.values() for mid in scores))
            for i in range(0, len(winners), 500):
                chunk = winners[i:i + 500]
                for r in self._q(f"SELECT * FROM memories WHERE id IN ({','.join('?' * len(chunk))})", chunk):
                    rows_by_id[r["id"]] = r

        weights = {"fts": w.fts, "trigram": w.trigram, "vector": w.vector}
        live = {ch: s for ch, s in channels.items() if s}
        if not live:
            return []
        total_w = sum(weights[ch] for ch in live)
        parts: dict[str, dict[str, float]] = {}
        for ch, scores in live.items():
            top = max(scores.values()) or 1.0
            for mid, s in scores.items():
                parts.setdefault(mid, {})[ch] = s / top

        asks_time = w.answer_type > 0 and bool(_ASKS_TIME.search(query or ""))
        scored: list[Memory] = []
        for mid, p in parts.items():
            mem = Memory.from_row(rows_by_id[mid])
            relevance = sum(weights[ch] * v for ch, v in p.items()) / total_w
            ts = mem.updated_at or mem.created_at
            age_days = max(0.0, now - ts) / DAY
            recency = math.exp(-math.log(2) * age_days / w.half_life_days)
            tboost = (1.0 + w.temporal * tw.proximity(ts)) if tw is not None else 1.0
            score = (
                relevance
                * ((1 - w.recency) + w.recency * recency)
                * tboost
                * ((1 - w.importance / 2) + w.importance * mem.importance)
                * (1 + w.access * math.log1p(mem.access_count))
                * (w.pinned_boost if mem.pinned else 1.0)
                * (1 + w.answer_type if asks_time and _STATES_TIME.search(mem.content) else 1.0)
            )
            mem.score = round(score, 6)
            if explain:
                mem.why = {"channels": {c: round(v, 3) for c, v in p.items()},
                           "relevance": round(relevance, 4), "recency": round(recency, 4)}
                if tw is not None:
                    mem.why["temporal"] = round(tboost, 4)
            scored.append(mem)
        scored.sort(key=lambda m: m.score or 0, reverse=True)
        return scored

    def active_lexical_matches(self, query: str, *, scope: str | Sequence[str] | None = None, inherit: bool = True,
                        exclude_kinds: Sequence[str] = ()) -> list[Memory]:
        """Every active memory in ``scope`` that matches ``query`` lexically (no cutoff), best first."""
        fq = T.fts_query((query or "").strip())
        if not fq:
            return []
        active, aparams = self._active_sql("m")
        scope_sql, sparams = self._scope_filter(scope, inherit)
        extra, eparams = "", []
        if exclude_kinds:
            extra = f" AND m.kind NOT IN ({','.join('?' * len(exclude_kinds))})"
            eparams = list(exclude_kinds)
        base_where, base_params = f"{active} AND {scope_sql}{extra}", [*aparams, *sparams, *eparams]
        with self._snapshot():
            rows = self._q(f"SELECT m.rowid AS _rowid, m.* FROM memories_fts f JOIN memories m ON m.rowid=f.rowid "
                           f"WHERE memories_fts MATCH ? AND {base_where} ORDER BY m.rowid", [fq, *base_params])
            if not rows:
                return []
            local = self._visible_bm25(fq, rows, base_where, base_params)
        return [Memory.from_row(r) for r in sorted(rows, key=lambda r: (-local[r["id"]], r["_rowid"]))]

    def _visible_stats(self, base_where: str, base_params: list[Any],
                       terms: list[str]) -> tuple[int, float, dict[str, int]]:
        """Rows matching ``base_where``: how many, their average length in words, and how many hold
        each of ``terms``. Call inside ``_snapshot``. Cached until this or another connection writes;
        never inside a write transaction, whose changes may still be rolled back."""
        cached = None
        if not self._tx_depth:
            params = list(base_params)
            if base_where.startswith(_LIVE_SQL.format(a="m")):
                # The current time differs on every call, but it only matters through which rows
                # have expired, and that set only grows with time: its size identifies it.
                params[0] = self._q("SELECT count(*) FROM memories WHERE expires_at <= ?", [params[0]])[0][0]
            generation = (self._conn.total_changes - self._touch_changes, self._q("PRAGMA data_version")[0][0])
            slot = (base_where, tuple(params), generation)
            if (cached := self._stats_cache.get(slot)) is not None:
                self._stats_cache.move_to_end(slot)
        if cached is None:
            # Words are estimated from the spaces and newlines between them: SQL cannot tokenize.
            stat = self._q("SELECT count(*), avg(length(m.content) - length(replace(replace(m.content, ' ', ''),"
                           f" char(10), '')) + 1) FROM memories m WHERE {base_where}", base_params)[0]
            cached = ((int(stat[0] or 0), float(stat[1] or 1.0) or 1.0), {})
            if not self._tx_depth:
                self._stats_cache[slot] = cached
                while len(self._stats_cache) > _STATS_MAX:
                    self._stats_cache.popitem(last=False)
        (total, avgdl), known = cached
        df: dict[str, int] = {}
        for t in terms:
            if (count := known.get(t)) is None:
                try:
                    count = self._q(f"SELECT count(*) FROM memories_fts f JOIN memories m ON m.rowid=f.rowid "
                                    f"WHERE memories_fts MATCH ? AND {base_where}",
                                    ['"' + t.replace('"', '""') + '"', *base_params])[0][0]
                except sqlite3.OperationalError:
                    count = 0
                else:
                    if len(known) < _STATS_MAX_DF:
                        known[t] = count
            df[t] = count
        return total, avgdl, df

    def _visible_bm25(self, fq: str, rows: list[sqlite3.Row], base_where: str,
                      base_params: list[Any]) -> dict[str, float]:
        """BM25 (k1=1.2, b=0.75; content 1.0, tags 0.6, key 1.5) of ``rows`` for the OR-query
        ``fq``, with document counts and lengths taken only from rows matching ``base_where``."""
        terms = [t[1:-1].replace('""', '"') for t in fq.split(" OR ") if len(t) >= 2]
        tokenize = _LazyIndexTokenizer()
        try:
            unique = {}
            missing = []
            for term in terms:
                if (words := self._index_terms.get(term)) is not None:
                    self._index_terms.move_to_end(term)
                    if words:
                        unique.setdefault(tuple(words), term)
                else:
                    missing.append(term)
            if missing:
                for term, words in zip(missing, tokenize(missing)):
                    if len(term) <= _INDEX_TERM_MAX_CHARS:
                        while len(self._index_terms) >= _INDEX_TERMS_MAX:
                            self._index_terms.popitem(last=False)
                        self._index_terms[term] = tuple(words)
                    if words:
                        unique.setdefault(tuple(words), term)
            total, avgdl, df = self._visible_stats(base_where, base_params, list(unique.values()))
            query = [(words[0], words[1:], _idf(total, df[t])) for words, t in unique.items()]
            return self._bm25_rows(rows, query, avgdl, tokenize)
        finally:
            tokenize.close()

    def _bm25_rows(self, rows, query, avgdl, tokenize):
        k1, b = 1.2, 0.75
        out: dict[str, float] = {}
        for r, (counts, dl) in zip(rows, self._term_cache.scan(rows, tokenize)):
            fields = ((counts[0], 1.0, 1 - b + b * (dl / avgdl)),
                      (counts[1], 0.6, 1.0), (counts[2], 1.5, 1.0))
            score = 0.0
            for words, weight, lnorm in fields:
                if not words:
                    continue
                for stem, more, idf in query:
                    if tf := words.get(stem):
                        # A term FTS reads as several words ("us-east-2") counts as often as its rarest one.
                        if more and not (tf := min(tf, *(words.get(s, 0) for s in more))):
                            continue
                        score += idf * weight * tf * (k1 + 1) / (tf + k1 * lnorm)
            out[r["id"]] = score if score > 0 else 1e-6  # FTS matched it, we could not: keep it last
        return out

    def abstain_weak(self, query: str, mems: list[Memory], *, min_terms: float = 0.34,
                     min_weight: float = 0.15, scope: str | Sequence[str] | None = None,
                     inherit: bool = True) -> list[Memory]:
        """Drop lexical hits that only share filler with the question.

        A hit is dropped when it holds under ``min_terms`` of the query's meaningful terms AND those
        terms carry under ``min_weight`` of the query's IDF weight (they are common in the store).
        "When does my passport expire, near which date?" then returns nothing instead of every row
        that says "near". Used only without an embedder: a vector match is evidence of its own."""
        if not mems or self.embedder is not None:
            return mems
        q_terms: dict[str, str] = {}
        for tok in T.tokens(query or ""):
            q_terms.setdefault(T._stem(tok), tok)
        if len(q_terms) < 3:
            return mems
        active, aparams = self._active_sql("m")
        if scope is not None:
            scope_sql, sparams = self._scope_filter(scope, inherit)
            active, aparams = f"{active} AND {scope_sql}", [*aparams, *sparams]
        total = self._q(f"SELECT count(*) FROM memories m WHERE {active}", aparams)[0][0] or 1
        idf: dict[str, float] = {}
        for stem, tok in q_terms.items():
            try:
                df = self._q(f"SELECT count(*) FROM memories_fts f JOIN memories m ON m.rowid=f.rowid "
                             f"WHERE memories_fts MATCH ? AND {active}", ['"' + tok.replace('"', '') + '"', *aparams])[0][0]
            except sqlite3.OperationalError:
                df = 0
            idf[stem] = math.log((total + 1) / (df + 0.5))
        whole = sum(max(v, 0.0) for v in idf.values()) or 1.0
        kept: set[str] = set()
        for m in mems:
            shared = set(q_terms) & T.term_set(m.content + " " + " ".join(m.tags) + " " + (m.key or ""))
            cover = len(shared) / len(q_terms)
            weight = sum(max(idf[t], 0.0) for t in shared) / whole
            if cover < min_terms and weight < min_weight:
                continue
            kept.add(m.id)
        # A reply added as context of a question hit stands or falls with that hit, wherever it ranks.
        out = [m for m in mems if m.id in kept or getattr(m, "_context_of", None) in kept]
        return out

    def lexical_matches(self, query: str, *, limit: int = 50) -> list[Memory]:
        """Rows the word index matches for ``query`` in any scope and any state (superseded,
        forgotten, expired, candidate), best first. Read-only; explains what recall left out."""
        fq = T.fts_query(query or "")
        if not fq or limit <= 0:
            return []
        rows = self._q("SELECT m.* FROM memories_fts f JOIN memories m ON m.rowid=f.rowid "
                       "WHERE memories_fts MATCH ? ORDER BY bm25(memories_fts, 1.0, 0.6, 1.5), m.rowid LIMIT ?",
                       [fq, limit])
        return [Memory.from_row(r) for r in rows]

    def _rerank(self, query: str, mems: list[Memory], explain: bool) -> list[Memory]:
        w = self.w
        pool = max(2, w.rerank_pool)
        head, tail = mems[:pool], mems[pool:]
        try:
            raw = self.reranker.rerank(query, [m.content for m in head])  # type: ignore[union-attr]
        except Exception as exc:
            log.warning("reranker unavailable: %s", exc)
            return mems
        if len(raw) != len(head):
            return mems
        lo, hi = min(raw), max(raw)
        span = (hi - lo) or 1.0
        top1 = (head[0].score or 1.0)
        for m, r in zip(head, raw):
            ce = (r - lo) / span
            base = (m.score or 0.0) / top1
            blended = (1.0 - w.rerank) * base + w.rerank * ce
            m.score = round(blended * top1, 6)
            if explain and m.why is not None:
                m.why["rerank"] = round(ce, 4)
        head.sort(key=lambda m: m.score or 0, reverse=True)
        return head + tail

    @staticmethod
    def _mmr(mems: list[Memory], penalty: float, pool: int = 100) -> list[Memory]:
        """Greedy maximal-marginal-relevance re-rank on term overlap (no embeddings needed)."""
        head, tail = mems[:pool], mems[pool:]
        if not head:
            return mems
        top = head[0].score or 1.0
        terms = [T.term_set(m.content) for m in head]
        picked: list[int] = []
        left = set(range(len(head)))
        max_sim = [0.0] * len(head)  # similarity to the closest already-picked result
        while left:
            best = max(left, key=lambda i: (head[i].score or 0) - penalty * top * max_sim[i])
            picked.append(best)
            left.discard(best)
            for i in left:
                s = T.jaccard(terms[i], terms[best])
                if s > max_sim[i]:
                    max_sim[i] = s
        return [head[i] for i in picked] + tail

    def _browse(self, where, params, k, budget_tokens, touch) -> list[Memory]:
        rows = self._q(f"SELECT * FROM memories m WHERE {where} ORDER BY pinned DESC, importance DESC, "
                       f"updated_at DESC LIMIT ?", [*params, max(k, 200 if budget_tokens else k)])
        out = self._pack([Memory.from_row(r) for r in rows], k, budget_tokens)
        if touch:
            self._touch([m.id for m in out])
        return out

    @staticmethod
    def _pack(mems: list[Memory], k: int, budget_tokens: int | None) -> list[Memory]:
        if not budget_tokens:
            return mems[:k]
        out, used = [], 0
        for m in mems:
            cost = T.estimate_tokens(m.content) + 8
            if used + cost > budget_tokens:
                continue
            out.append(m)
            used += cost
        return out

    def _touch(self, ids: list[str]) -> None:
        if not ids:
            return
        with self._lock:
            # Bookkeeping must never make a read wait for another writer.
            self._conn.execute("PRAGMA busy_timeout=0")
            before = self._conn.total_changes
            try:
                with self._write() as c:
                    c.executemany(
                        "UPDATE memories SET access_count=access_count+1, accessed_at=? WHERE id=?",
                        [(self.clock(), i) for i in ids],
                    )
            except sqlite3.DatabaseError as exc:  # reads must not fail because a writer is busy or the file is damaged
                log.debug("touch skipped: %s", exc)
            finally:
                self._touch_changes += self._conn.total_changes - before
                try:
                    self._conn.execute(f"PRAGMA busy_timeout={int(self._busy * 1000)}")
                except sqlite3.Error:
                    pass

    def standing(self, scope: str | Sequence[str], *, inherit: bool = True, limit: int = 24) -> list["Memory"]:
        """Pinned rows plus keyed ``user``-scope facts in a stable order: the standing memory a
        packet may include whatever the query. Active rows only, filtered by the same scope rules
        as recall, so a caller that may not read ``user`` never receives those rows. The trust
        gate is the caller's job, so rows a packet must explain (candidates, blocked rows) are
        returned, not filtered away. Episodes are never standing rows: past conversation has its
        own packet stage."""
        active, aparams = self._active_sql("m")
        scope_sql, sparams = self._scope_filter(scope, inherit)
        rows = self._q(
            "SELECT * FROM memories m WHERE m.kind != 'episode'"
            " AND (m.pinned=1 OR (m.scope='user' AND m.key IS NOT NULL AND m.key != ''))"
            f" AND {active} AND {scope_sql}"
            " ORDER BY m.pinned DESC, m.importance DESC, m.created_at ASC, m.id LIMIT ?",
            [*aparams, *sparams, int(limit)],
        )
        return [Memory.from_row(r) for r in rows]

    def context(self, scope: str | Sequence[str] = "global", *, query: str = "", budget_tokens: int = 1200, inherit: bool = True,
                exclude_kinds: Sequence[str] = ("episode", "candidate"), touch: bool = True) -> str:
        """A ready-to-inject prompt block: pinned + relevant + important memories within a token budget."""
        active, aparams = self._active_sql("m")
        scope_sql, sparams = self._scope_filter(scope, inherit)
        label_scope = scope if isinstance(scope, str) else ",".join(scope)
        pinned = self._q(
            f"SELECT * FROM memories m WHERE m.pinned=1 AND {active} AND {scope_sql} ORDER BY importance DESC",
            [*aparams, *sparams],
        )

        def injectable(m: Memory) -> bool:
            return _prov.injectable(m.kind, m.content, m.meta, m.source)[0]

        chosen = {}
        for r in pinned:
            m = Memory.from_row(r)
            if injectable(m):
                chosen[m.id] = m

        def line_cost(m: Memory) -> int:
            return T.estimate_tokens(_rendering.recorded_line(m, max_chars=1200)) + 1

        fixed_cost = T.estimate_tokens(
            f"<memory scope=\"{label_scope}\">\n{_rendering.INJECT_LEAD}\n</memory>") + 1

        def fill(mems: list[Memory]) -> None:
            used = fixed_cost + sum(line_cost(m) for m in chosen.values())
            for m in mems:
                if not injectable(m) or (m.meta or {}).get("corrected_by") in chosen:
                    continue  # its correction is already in the block: the old statement would contradict it
                cost = line_cost(m)
                if m.id not in chosen and used + cost <= budget_tokens:
                    chosen[m.id] = m
                    used += cost

        if query:  # task-relevant first, then important/recent background
            fill(self.recall(query, scope=scope, inherit=inherit, k=50, exclude_kinds=exclude_kinds, touch=touch))
        fill(self.recall("", scope=scope, inherit=inherit, k=200, exclude_kinds=exclude_kinds, touch=touch))
        if not chosen:
            return ""
        lines = [f"<memory scope=\"{label_scope}\">", _rendering.INJECT_LEAD]
        for m in chosen.values():
            lines.append(_rendering.recorded_line(m, max_chars=1200))
        lines.append("</memory>")
        return "\n".join(lines)

    def find(self, content: str, *, scope: str | None = None) -> Memory | None:
        """The active memory whose normalized content equals ``content`` (newest first)."""
        active, aparams = self._active_sql("m")
        sql = f"SELECT * FROM memories m WHERE content_hash=? AND {active}"
        params: list[Any] = [T.content_hash(content), *aparams]
        if scope:
            sql += " AND scope=?"
            params.append(scope.strip("/"))
        rows = self._q(sql + " ORDER BY updated_at DESC LIMIT 1", params)
        return Memory.from_row(rows[0]) if rows else None

    def feedback(self, memory_id: str, helpful: bool, *, step: float = 0.1) -> dict[str, Any]:
        """Agent rates a recalled memory: helpful ones rise, unhelpful ones sink (and are flagged at <= 0.1)."""
        delta = step if helpful else -step
        with self._write() as c:
            n = c.execute(
                "UPDATE memories SET importance=min(1.0, max(0.0, importance + ?)), updated_at=updated_at WHERE id=?",
                [delta, memory_id],
            ).rowcount
        if not n:
            raise KeyError(f"no memory {memory_id!r}")
        m = self.get(memory_id)
        return {"id": memory_id, "importance": round(m.importance, 3), "flagged": m.importance <= 0.1}

    def conflicts(self, scope: str | Sequence[str] | None = None, *, limit: int = 20,
                  low: float = 0.3, high: float = 0.9,
                  allowed: Callable[[str], bool] | None = None) -> list[dict[str, Any]]:
        """Pairs of active memories that talk about the same thing but differ: likely contradictions or
        stale facts to resolve with a key, update, or forget. Lexical overlap between ``low`` and ``high``."""
        active, aparams = self._active_sql("m")
        scope_sql, sparams = self._scope_filter(scope, False)
        if scope is None and allowed is not None:
            ok = [r[0] for r in self._q(f"SELECT DISTINCT m.scope FROM memories m WHERE {active}", aparams)
                  if allowed(r[0])]
            if not ok:
                return []
            scope_sql, sparams = f"m.scope IN ({','.join('?' * len(ok))})", ok
        rows = self._q(
            f"SELECT * FROM memories m WHERE {active} AND {scope_sql} AND m.kind != 'episode' "
            f"ORDER BY updated_at DESC LIMIT 2000",
            [*aparams, *sparams],
        )
        terms = [T.term_set(r["content"]) for r in rows]
        by_scope: dict[str, list[int]] = {}
        for i, r in enumerate(rows):
            by_scope.setdefault(r["scope"], []).append(i)
        hits: list[tuple[float, int, int]] = []
        for idxs in by_scope.values():
            inv: dict[str, list[int]] = {}
            for i in idxs:
                for t in terms[i]:
                    inv.setdefault(t, []).append(i)
            for i in idxs:
                shared: dict[int, int] = {}
                for t in terms[i]:
                    for k in inv[t]:
                        if k > i:
                            shared[k] = shared.get(k, 0) + 1
                ki = rows[i]["key"]
                for k, n in shared.items():
                    if n < 2 or (ki and ki == rows[k]["key"]):
                        continue
                    j = n / (len(terms[i]) + len(terms[k]) - n)  # == T.jaccard: n shared terms
                    if low <= j < high:
                        hits.append((round(j, 3), i, k))
        if hits:
            dismissed = self._dismissed_conflicts()
            if dismissed:
                hits = [h for h in hits if _pair(rows[h[1]]["id"], rows[h[2]]["id"]) not in dismissed]
        hits.sort(key=lambda h: (-h[0], h[1], h[2]))
        return [{"similarity": sim, "newer": Memory.from_row(rows[i]).to_dict(compact=True),
                 "older": Memory.from_row(rows[k]).to_dict(compact=True)} for sim, i, k in hits[:limit]]

    # A person can mark a likely conflict as "not a conflict". Only the id pair is kept, in a table
    # created on first use (like ``tombstones``), so the schema version is unaffected. Neither memory
    # changes: a dismissal only hides the pair from ``conflicts``.
    _DISMISSALS_DDL = ("CREATE TABLE IF NOT EXISTS conflict_dismissals"
                       " (a TEXT NOT NULL, b TEXT NOT NULL, dismissed_at REAL NOT NULL, PRIMARY KEY (a, b))")

    def dismiss_conflict(self, id_a: str, id_b: str) -> bool:
        """Record that two memories do not conflict. False when the pair was already dismissed."""
        a, b = _pair(id_a, id_b)
        if a == b:
            raise ValueError("a conflict needs two different memories")
        with self._write() as c:
            c.execute(self._DISMISSALS_DDL)
            n = c.execute("INSERT OR IGNORE INTO conflict_dismissals(a, b, dismissed_at) VALUES (?,?,?)",
                          [a, b, self.clock()]).rowcount
        return bool(n)

    def _dismissed_conflicts(self) -> set[tuple[str, str]]:
        if not self._q("SELECT 1 FROM sqlite_master WHERE type='table' AND name='conflict_dismissals'"):
            return set()
        return {(r[0], r[1]) for r in self._q("SELECT a, b FROM conflict_dismissals")}

    # ------------------------------------------------------------------ admin
    # --------------------------------------------------------------- entities
    def _link_relations(self, c: sqlite3.Connection, memory_id: str, scope: str, kind: str,
                        content: str, meta: dict[str, Any], source: str | None, now: float) -> bool:
        """Record the rule-extracted typed relation of one durable row, when it states one.

        Extraction is additive and idempotent. Rows that could not themselves stand in a prompt
        (candidates, unreviewed auto-extraction, injected or instruction-shaped text) abstain.
        """
        if kind == "episode" or not _prov.injectable(kind, content, meta, source)[0]:
            return False
        rel = _relations.extract(content)
        if rel is None:
            return False
        cur = c.execute(
            "INSERT OR IGNORE INTO relations(id, scope, subject, predicate, object, evidence_id, origin, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            [_relations.relation_id(memory_id, rel.predicate, rel.subject, rel.object), scope,
             rel.subject, rel.predicate, rel.object, memory_id, _relations.ORIGIN, now],
        )
        return cur.rowcount > 0

    def _link_entities(self, c: sqlite3.Connection, memory_id: str, content: str, now: float) -> None:
        """Record candidate entities for a memory (caller owns the transaction)."""
        for e in _entities.extract(content):
            c.execute(
                "INSERT INTO entities(key, name, kind, explicit, mentions, created_at, updated_at)"
                " VALUES (?,?,?,?,1,?,?)"
                " ON CONFLICT(key) DO UPDATE SET mentions=entities.mentions+1,"
                " explicit=max(entities.explicit, excluded.explicit), updated_at=excluded.updated_at",
                [e.key, e.name, e.kind, int(e.explicit), now, now],
            )
            c.execute(
                "INSERT INTO memory_entities(memory_id, entity_key, weight, explicit) VALUES (?,?,?,?)"
                " ON CONFLICT(memory_id, entity_key) DO UPDATE SET"
                " weight=max(memory_entities.weight, excluded.weight),"
                " explicit=max(memory_entities.explicit, excluded.explicit)",
                [memory_id, e.key, e.weight, int(e.explicit)],
            )

    def entities_for(self, memory_id: str) -> list[dict[str, Any]]:
        """Entities attached to one memory, strongest first."""
        rows = self._q(
            "SELECT e.key, e.name, e.kind, e.explicit, e.mentions, me.weight FROM memory_entities me"
            " JOIN entities e ON e.key=me.entity_key WHERE me.memory_id=? ORDER BY me.weight DESC, e.key",
            [memory_id],
        )
        return [dict(r) for r in rows]

    def link(self, memory_id: str, name: str, *, kind: str = "concept", weight: float = 1.0) -> str:
        """Attach an explicit entity (traversable wherever this memory is readable). Returns its key."""
        key = _entities.normalize(name)
        if not key:
            raise ValueError("entity name must be non-empty")
        if kind not in _entities.KINDS:
            raise ValueError(f"unknown entity kind {kind!r}")
        if self.get(memory_id) is None:
            raise KeyError(f"no memory {memory_id!r}")
        now = self.clock()
        with self._write() as c:
            c.execute(
                "INSERT INTO entities(key, name, kind, explicit, mentions, created_at, updated_at)"
                " VALUES (?,?,?,1,1,?,?)"
                " ON CONFLICT(key) DO UPDATE SET explicit=1, updated_at=excluded.updated_at",
                [key, " ".join(name.strip().split()), kind, now, now],
            )
            c.execute(
                "INSERT INTO memory_entities(memory_id, entity_key, weight, explicit) VALUES (?,?,?,1)"
                " ON CONFLICT(memory_id, entity_key) DO UPDATE SET"
                " weight=max(memory_entities.weight, excluded.weight), explicit=1",
                [memory_id, key, float(weight)],
            )
        return key

    def unlink(self, memory_id: str, name: str) -> int:
        """Detach one entity from a memory. Returns rows removed."""
        with self._write() as c:
            return c.execute(
                "DELETE FROM memory_entities WHERE memory_id=? AND entity_key=?",
                [memory_id, _entities.normalize(name)],
            ).rowcount

    def entity_memories(self, name: str, *, limit: int = 20) -> list[Memory]:
        """Active memories attached to one entity, newest first."""
        key = _entities.normalize(name)
        active, params = self._active_sql("m")
        rows = self._q(
            f"SELECT m.* FROM memory_entities me JOIN memories m ON m.id=me.memory_id"
            f" WHERE me.entity_key=? AND {active} ORDER BY m.updated_at DESC LIMIT ?",
            [key, *params, limit],
        )
        return [Memory.from_row(r) for r in rows]

    def top_entities(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """Entities by number of attached memories (UI + `teresis entities`)."""
        rows = self._q(
            "SELECT e.key, e.name, e.kind, e.explicit, e.mentions, count(me.memory_id) AS memories"
            " FROM entities e LEFT JOIN memory_entities me ON me.entity_key=e.key"
            " GROUP BY e.key ORDER BY memories DESC, e.mentions DESC, e.key LIMIT ?",
            [limit],
        )
        return [dict(r) for r in rows]

    def reindex_entities(self) -> dict[str, int]:
        """Rebuild the entity graph from stored content (deterministic, safe to re-run)."""
        now = self.clock()
        with self._write() as c:
            c.execute("DELETE FROM memory_entities")
            c.execute("DELETE FROM entities")
            rows = c.execute("SELECT id, content, updated_at FROM memories WHERE deleted_at IS NULL").fetchall()
            for r in rows:
                self._link_entities(c, r["id"], r["content"], r["updated_at"] or now)
        return {"memories": len(rows), "entities": self._q("SELECT count(*) FROM entities")[0][0]}

    # -------------------------------------------------------------- relations
    def _relation_sql(self, scope: str | Sequence[str] | None, inherit: bool,
                      predicates: Sequence[str] | None) -> tuple[str, list[Any]]:
        active, aparams = self._active_sql("m")
        scope_sql, sparams = self._scope_filter(scope, inherit)
        pred_sql, pparams = "", []
        if predicates is not None:
            preds = [p for p in dict.fromkeys(predicates) if p in _relations.PREDICATES]
            if not preds:
                return "", []
            pred_sql = f" AND r.predicate IN ({','.join('?' * len(preds))})"
            pparams = preds
        where = f"r.scope=m.scope AND m.kind != 'episode' AND {active} AND {scope_sql}{pred_sql}"
        return where, [*aparams, *sparams, *pparams]

    def relations(self, scope: str | Sequence[str] | None = None, *, inherit: bool = True,
                  predicates: Sequence[str] | None = None, limit: int = 500) -> list[dict[str, Any]]:
        """Typed relations whose evidence rows are live in the readable scope chain.

        The tuple never copies evidence content; ``evidence_id`` is the join back to the memory.
        """
        limit = max(0, min(1000, int(limit)))
        if not limit:
            return []
        where, params = self._relation_sql(scope, inherit, predicates)
        if not where:
            return []
        try:
            rows = self._q(
                "SELECT r.id, r.scope, r.subject, r.predicate, r.object, r.evidence_id, r.origin, r.created_at"
                f" FROM relations r JOIN memories m ON m.id=r.evidence_id WHERE {where}"
                " ORDER BY r.predicate, r.subject, r.object, r.evidence_id LIMIT ?",
                [*params, limit],
            )
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower() and "relations" in str(exc).lower():
                return []  # a read-only store opened before the relations migration can still serve recall
            raise
        return [dict(r) for r in rows]

    def relation_evidence(self, scope: str | Sequence[str] | None, predicates: Sequence[str], *,
                          inherit: bool = True, limit: int = 24) -> list[tuple[Memory, dict[str, Any]]]:
        """Live evidence rows backing relations of ``predicates``, in a deterministic order.

        Trust is deliberately not applied here: packet building must see blocked rows too so it can
        account for them in its drops.
        """
        limit = max(0, min(200, int(limit)))
        if not limit:
            return []
        where, params = self._relation_sql(scope, inherit, predicates)
        if not where:
            return []
        try:
            rows = self._q(
                "SELECT m.*, r.id AS relation_id, r.subject AS relation_subject,"
                " r.predicate AS relation_predicate, r.object AS relation_object"
                f" FROM relations r JOIN memories m ON m.id=r.evidence_id WHERE {where}"
                " ORDER BY m.pinned DESC, m.importance DESC, m.created_at ASC, r.id LIMIT ?",
                [*params, limit],
            )
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower() and "relations" in str(exc).lower():
                return []
            raise
        return [
            (Memory.from_row(r), {"id": r["relation_id"], "subject": r["relation_subject"],
                                  "predicate": r["relation_predicate"], "object": r["relation_object"]})
            for r in rows
        ]

    def rebuild_relations(self) -> dict[str, int]:
        """Extract relations for every live durable row, idempotently (INSERT OR IGNORE)."""
        active, aparams = self._active_sql("m")
        rows = self._q(f"SELECT * FROM memories m WHERE m.kind != 'episode' AND {active}", aparams)
        inserted = 0
        now = self.clock()
        with self._write() as c:
            for r in rows:
                mem = Memory.from_row(r)
                inserted += int(self._link_relations(c, mem.id, mem.scope, mem.kind, mem.content,
                                                     mem.meta, mem.source, now))
        return {"scanned": len(rows), "inserted": inserted,
                "relations": self._q("SELECT count(*) FROM relations")[0][0]}

    def unique_peers(self, anchor: Memory) -> Iterator[Memory]:
        """Other end of an unambiguous entity link among active durable rows in the same scope."""
        active, params = self._active_sql('m')
        keys = self._q('SELECT entity_key FROM memory_entities WHERE memory_id=? '
                       'ORDER BY weight DESC, entity_key LIMIT 4', [anchor.id])
        seen = set()
        for key in keys:
            # Only two endpoints qualify; stop looking as soon as a third exists.
            rows = self._q(f'SELECT m.* FROM memory_entities me JOIN memories m ON m.id=me.memory_id '
                           f'WHERE me.entity_key=? AND m.scope=? AND {active} '
                           "AND m.kind NOT IN ('episode', 'candidate') LIMIT 3", [key[0], anchor.scope, *params])
            if len(rows) != 2 or not any(r['id'] == anchor.id for r in rows):
                continue
            peer = next(r for r in rows if r['id'] != anchor.id)
            if peer['id'] not in seen:
                seen.add(peer['id'])
                yield Memory.from_row(peer)

    def _expand_entities(self, scored: list[Memory], base_where: str, base_params: list[Any], k: int,
                         now: float, explain: bool) -> list[Memory]:
        """One-hop expansion: pull in facts that share a traversable entity with a top hit."""
        w = self.w
        head = scored[: max(k * 2, 12)]
        anchors: dict[str, float] = {}
        links: dict[str, list[str]] = {}  # memory id -> its entity keys, read for the whole head at once
        for i in range(0, len(head), 500):
            chunk = [m.id for m in head[i:i + 500]]
            for r in self._q("SELECT me.memory_id, me.entity_key FROM memory_entities me"
                             f" WHERE me.memory_id IN ({','.join('?' * len(chunk))})", chunk):
                links.setdefault(r[0], []).append(r[1])
        cands = [(key, m.score or 0.0) for m in head for key in links.get(m.id, ())]
        found = sorted({key for key, _ in cands})
        if not found:
            return scored
        # Every readable link of those keys, read once: mentions and explicitness come from these rows
        # only (entities.mentions/explicit are database-wide). CROSS JOIN and the "+" make SQLite walk
        # the readable memories and look up each one's links; left to itself it probes every readable
        # memory once per key, and starting from the keys would also pay for unreadable rows.
        explicit = "me.explicit" if self._link_explicit else "0"
        linked = self._q(
            f"SELECT me.memory_id, me.entity_key, me.weight, {explicit} AS explicit FROM memories m"
            f" CROSS JOIN memory_entities me ON me.memory_id=m.id"
            f" WHERE +me.entity_key IN ({','.join('?' * len(found))}) AND {base_where}",
            [*found, *base_params],
        )
        mentions = Counter(r["entity_key"] for r in linked)
        stated = {r["entity_key"] for r in linked if r["explicit"]}
        for key, sc in cands:
            if key in stated or mentions[key] >= w.entity_min_mentions:
                anchors[key] = max(anchors.get(key, 0.0), sc)
        if not anchors:
            return scored
        top = scored[0].score or 1.0
        by_id = {m.id: m for m in scored}
        best: dict[str, tuple[float, str]] = {}
        for r in linked:
            if r["entity_key"] not in anchors:
                continue
            cand = anchors[r["entity_key"]] * w.entity_hop * min(1.0, float(r["weight"]))
            prev = best.get(r["memory_id"])
            if prev is None or cand > prev[0]:
                best[r["memory_id"]] = (cand, r["entity_key"])
        hops = {mid: hit for mid, hit in best.items() if mid not in by_id and hit[0] >= top * 0.05}
        # Capped like every other channel (an entity can link thousands of rows), best first; plus any
        # linked row that corrects one already in the results, so that one is still ranked below it.
        wanted = sorted(hops, key=lambda mid: -hops[mid][0])[:max(w.candidates, k * 3)]
        fixes = [(m.meta or {}).get("corrected_by") for m in scored]
        added = 0
        while wanted := list(dict.fromkeys([*wanted, *(f for f in fixes if f in hops and f not in by_id)])):
            found_rows: dict[str, sqlite3.Row] = {}
            for i in range(0, len(wanted), 500):
                chunk = wanted[i:i + 500]
                found_rows.update((r["id"], r) for r in self._q(
                    f"SELECT * FROM memories WHERE id IN ({','.join('?' * len(chunk))})", chunk))
            fixes = []
            for mid in wanted:
                cand, ekey = hops.pop(mid)
                if mid not in found_rows:
                    continue
                mem = Memory.from_row(found_rows[mid])
                mem.score = round(cand, 6)
                if explain:
                    mem.why = {"entity_hop": ekey}
                by_id[mid] = mem
                scored.append(mem)
                fixes.append((mem.meta or {}).get("corrected_by"))
                added += 1
            wanted = []
        if added:
            scored.sort(key=lambda m: m.score or 0, reverse=True)
        return scored

    def _expand_neighbors(self, scored: list[Memory], base_where: str, base_params: list[Any], k: int,
                          explain: bool) -> list[Memory]:
        """Conversation context: the reply to a matching episode that ends with a question.

        A reply often shares no word with the question it answers ("Which database?" / "Postgres,
        mostly"), so the next turn after a question is evidence the word index cannot see. Only
        questions are followed: other neighbours mostly repeat the same session and crowd out
        evidence from other sessions. Neighbours come from the same scope and session, within
        ``neighbor_gap_s``, and pass ``base_where`` like every other result, so they never widen
        what the caller can read."""
        w = self.w
        head = [m for m in scored[: max(k, 10)]
                if m.kind == "episode" and _ENDS_WITH_QUESTION.search(m.content[-300:])][:20]
        if not head:
            return scored
        by_id = {m.id: m for m in scored}
        best: dict[str, tuple[float, str]] = {}
        order = {r[0]: r[1] for r in self._q(
            f"SELECT id, rowid FROM memories WHERE id IN ({','.join('?' * len(head))})", [m.id for m in head])}
        for hit in head:
            sid = (hit.meta or {}).get("session_id")
            if sid is None or sid == "":
                sid = ""  # no session: the reply must have none either
            elif isinstance(sid, (str, int)) and not isinstance(sid, bool):
                sid = str(sid)
            else:
                continue  # an unreadable session id cannot prove two turns belong together
            if hit.id not in order:
                continue
            # The next turn: later, or written in the same clock tick but inserted after it.
            rows = self._q(
                "SELECT m.id FROM memories m WHERE m.kind='episode' AND m.scope=?"
                " AND m.created_at BETWEEN ? AND ? AND (m.created_at > ? OR m.rowid > ?)"
                " AND IFNULL(CAST(json_extract(m.meta, '$.session_id') AS TEXT), '') = ?"
                f" AND {base_where} ORDER BY m.created_at, m.rowid LIMIT 1",
                [hit.scope, hit.created_at, hit.created_at + w.neighbor_gap_s, hit.created_at, order[hit.id],
                 sid, *base_params])
            if rows:
                cand = (hit.score or 0.0) * w.neighbor
                mid = rows[0][0]
                if mid not in best or cand > best[mid][0]:
                    best[mid] = (cand, hit.id)
        changed = False
        missing = [mid for mid in best if mid not in by_id]
        found: dict[str, sqlite3.Row] = {}
        for i in range(0, len(missing), 500):
            chunk = missing[i:i + 500]
            found.update((r["id"], r) for r in self._q(
                f"SELECT * FROM memories WHERE id IN ({','.join('?' * len(chunk))})", chunk))
        for mid, (cand, via) in best.items():
            mem = by_id.get(mid)
            if mem is None:
                if mid not in found:
                    continue
                mem = Memory.from_row(found[mid])
                mem.score = None
                scored.append(mem)
                by_id[mid] = mem
            if cand > (mem.score or 0.0):
                mem.score = round(cand, 6)
                mem._context_of = via  # read by abstain_weak and tool output; not stored
                if explain:
                    mem.why = {**(mem.why or {}), "neighbor_of": via}
                changed = True
        if changed:
            scored.sort(key=lambda m: m.score or 0, reverse=True)
        return scored

    def stats(self, allowed: Callable[[str], bool] | None = None) -> dict[str, Any]:
        """Store totals. With ``allowed`` (a scope predicate) every count covers only readable scopes."""
        now = self.clock()
        rows = self._q(
            "SELECT scope, count(*) total,"
            " sum(superseded_by IS NULL AND deleted_at IS NULL AND (expires_at IS NULL OR expires_at > ?)) active,"
            " sum(superseded_by IS NOT NULL) superseded, sum(deleted_at IS NOT NULL) deleted,"
            " sum(superseded_by IS NULL AND deleted_at IS NULL) live FROM memories GROUP BY scope",
            [now],
        )
        if allowed is not None:
            rows = [r for r in rows if allowed(r["scope"])]
        row = {k: sum(int(r[k] or 0) for r in rows) for k in ("total", "active", "superseded", "deleted")}
        scopes = sorted(((r["scope"], int(r["live"] or 0)) for r in rows if r["live"]), key=lambda x: -x[1])[:50]
        if allowed is None:
            vecs = self._q("SELECT count(*) FROM vectors")[0][0]
            ents = self._q("SELECT count(*) FROM entities")[0][0]
            links = self._q("SELECT count(*) FROM memory_entities")[0][0]
        else:
            ok = [r["scope"] for r in rows]
            marks = ",".join("?" * len(ok))
            vecs = links = ents = 0
            if ok:
                vecs = self._q(f"SELECT count(*) FROM vectors v JOIN memories m ON m.id=v.memory_id "
                               f"WHERE m.scope IN ({marks})", ok)[0][0]
                links = self._q(f"SELECT count(*) FROM memory_entities e JOIN memories m ON m.id=e.memory_id "
                                f"WHERE m.scope IN ({marks})", ok)[0][0]
                ents = self._q(f"SELECT count(DISTINCT e.entity_key) FROM memory_entities e JOIN memories m "
                               f"ON m.id=e.memory_id WHERE m.scope IN ({marks})", ok)[0][0]
        return {
            "path": str(self.path),
            **row,
            "vectors": vecs,
            "entities": ents,
            "links": links,
            "embedder": self.embedder.name if self.embedder else None,
            "scopes": dict(scopes),
        }

    def maintain(self, *, purge_deleted_days: float = 30.0, vacuum: bool = False) -> dict[str, int]:
        """Hard-delete expired and long-soft-deleted memories; optimize the indexes."""
        now = self.clock()
        with self._write() as c:
            doomed = [r[0] for r in c.execute(
                "SELECT id FROM memories WHERE (expires_at IS NOT NULL AND expires_at <= ?)"
                " OR (deleted_at IS NOT NULL AND deleted_at <= ?)", [now, now - purge_deleted_days * DAY])]
            self._add_tombstones(c, doomed)
            expired = c.execute("DELETE FROM memories WHERE expires_at IS NOT NULL AND expires_at <= ?", [now]).rowcount
            purged = c.execute(
                "DELETE FROM memories WHERE deleted_at IS NOT NULL AND deleted_at <= ?",
                [now - purge_deleted_days * DAY],
            ).rowcount
            c.execute("DELETE FROM entities WHERE NOT EXISTS"
                      " (SELECT 1 FROM memory_entities me WHERE me.entity_key=entities.key)")
            c.execute("INSERT INTO memories_fts(memories_fts) VALUES ('optimize')")
            c.execute("INSERT INTO memories_tri(memories_tri) VALUES ('optimize')")
            if expired or purged:
                self._pending_scrub = True
        if vacuum:
            with self._lock:
                self._conn.execute("VACUUM")
        return {"expired": expired, "purged": purged}

    def pending_embeddings(self, owner: str, batch: int = 32, *, after: str = "") -> list[tuple[str, str]]:
        rows = self._q(
            "SELECT m.id, m.content FROM pending_embeddings p JOIN memories m ON m.id=p.memory_id "
            "WHERE p.owner=? AND m.deleted_at IS NULL AND (m.expires_at IS NULL OR m.expires_at>?) "
            "AND p.memory_id>? ORDER BY p.memory_id LIMIT ?", [owner, self.clock(), after, batch],
        )
        return [(r["id"], r["content"]) for r in rows]

    def complete_embeddings(self, owner: str, model: str, vectors: list[tuple[str, bytes]]) -> None:
        with self._write() as c:
            c.executemany(
                "INSERT OR REPLACE INTO vectors(memory_id, model, vec) "
                "SELECT m.id, ?, ? FROM pending_embeddings p JOIN memories m ON m.id=p.memory_id "
                "WHERE m.id=? AND p.owner=? AND m.deleted_at IS NULL "
                "AND (m.expires_at IS NULL OR m.expires_at>?)",
                [(model, vec, mid, owner, self.clock()) for mid, vec in vectors],
            )
            c.executemany("DELETE FROM pending_embeddings WHERE memory_id=? AND owner=?",
                          [(mid, owner) for mid, _ in vectors])

    def embed_missing(self, batch: int = 32) -> int:
        """Backfill vectors (after enabling an embedder or an outage)."""
        if not self.embedder:
            raise RuntimeError("no embedder configured (set TERESIS_EMBED)")
        done = 0
        while True:
            rows = self._q(
                "SELECT m.id, m.content FROM memories m LEFT JOIN vectors v ON v.memory_id=m.id AND v.model=? "
                "WHERE v.memory_id IS NULL AND m.deleted_at IS NULL LIMIT ?",
                [self.embedder.name, batch],
            )
            if not rows:
                return done
            vecs = _embed.pack_batch(self.embedder.embed([r["content"] for r in rows]), len(rows))
            with self._write() as c:
                c.executemany(
                    "INSERT OR REPLACE INTO vectors(memory_id, model, vec) VALUES (?,?,?)",
                    [(r["id"], self.embedder.name, v) for r, v in zip(rows, vecs)],
                )
            done += len(rows)

    def export(self) -> Iterator[dict[str, Any]]:
        for r in self._q("SELECT * FROM memories ORDER BY created_at"):
            yield Memory.from_row(r).to_dict()

    def import_(self, records: Iterable[dict[str, Any]]) -> int:
        """Restore an export verbatim (ids, history and timestamps preserved)."""
        n = 0
        records = list(records)
        tombs = [r for r in records if isinstance(r, dict) and r.get("tombstone")]
        records = [r for r in records if isinstance(r, dict) and not r.get("tombstone")]
        claims: dict[str, str] = {}
        for t in tombs:
            if claim := claim_hash_of(t.get("claim_hash")):
                claims.setdefault(str(t["tombstone"]), claim)
        with self._write() as c:
            prune: list[str] = []
            prune_cuts: dict[str, dict[str, float]] = {}
            prune_rbounds: dict[str, dict[str, float]] = {}
            for t in tombs:
                mid = str(t["tombstone"])
                try:
                    when = float(t.get("deleted_at") or 0)
                    seen = float(t["row_updated_at"]) if t.get("row_updated_at") is not None else None
                except (TypeError, ValueError):
                    continue
                scope = _merged_scope(t.get("scope"))
                revs = _revision_set(t.get("revisions")) | _revision_set(t.get("revision"))
                extends = bool(t.get("revisions_extend_cutoff"))
                raw_sc = t.get("scope_cutoffs")
                leg_bound = seen if seen is not None else when
                rbounds = _parse_rev_bounds(t.get("revision_bounds"), revs, leg_bound)
                if revs and not extends and raw_sc is None:
                    cuts: dict[str, float] = {}
                else:
                    cuts = _parse_scope_cutoffs(raw_sc, scope, leg_bound)
                row = c.execute("SELECT * FROM memories WHERE id=?", [mid]).fetchone()
                if row is not None:
                    if scope and row["scope"] not in _tomb_scopes(scope):
                        continue  # another scope
                    rcut = _cutoff_for_scope(cuts, row["scope"])
                    rupd = float(row["updated_at"] or 0)
                    mem = Memory.from_row(row)
                    covered_by_cut = rcut is not None and rupd <= rcut
                    covered_by_rev = bool(revs) and (
                        mem.revision in revs
                        or any(h in revs and rupd <= rbounds.get(h, leg_bound) for h in mem.legacy_revisions)
                    )
                    if not (covered_by_cut or covered_by_rev):
                        if revs:  # keep incoming forgotten revisions without hashing the surviving row
                            self._add_tombstones(c, [mid], at=when, scopes={mid: scope or row["scope"]},
                                                 versions={mid: seen}, claims=claims, revisions={mid: revs},
                                                 scope_cutoffs={mid: {}}, rev_bounds={mid: rbounds},
                                                 include_local=False)
                        continue  # edited after what the backup deleted, or unmatched revision-only tombstone
                    prune.append(mid)
                    prune_cuts[mid] = cuts
                    prune_rbounds[mid] = rbounds
                self._add_tombstones(c, [mid], at=when, scopes={mid: scope or (row["scope"] if row else None)},
                                     versions={mid: seen}, claims=claims, revisions={mid: revs},
                                     scope_cutoffs={mid: cuts}, rev_bounds={mid: rbounds})
            if prune:
                self._hard_delete(c, prune, cascade=False, claims=claims,
                                  scope_cutoffs=prune_cuts, rev_bounds=prune_rbounds)
                self._pending_scrub = True
            state = self._tombstone_rules(c, [str(d.get("id") or "") for d in records])
            for d in records:
                st = state.get(d.get("id"))
                if st is not None:
                    t_cuts, t_scope, t_revs, t_rbounds, t_fallback = st
                    redacted = {**d, "content": _secrets.redact_secrets(str(d.get("content") or ""))[0]}
                    if _record_matches_revisions(d, t_revs, t_rbounds, t_fallback) \
                            or _record_matches_revisions(redacted, t_revs, t_rbounds, t_fallback):
                        continue  # matches a deleted current or bounded legacy revision
                    try:
                        upd = float(d.get("updated_at") or d.get("created_at") or 0)
                    except (TypeError, ValueError):
                        upd = 0.0
                    rscope = str(d.get("scope") or "global").strip("/") or "global"
                    t_cut = _cutoff_for_scope(t_cuts, rscope)
                    if t_cut is not None and (t_scope is None or rscope in _tomb_scopes(t_scope)):
                        if upd <= t_cut:
                            continue  # hard-forgotten here: a stale backup must not bring it back
                        self._clear_tombstone_scope_cutoff(c, str(d.get("id")), rscope)
                        # Refresh cached state for any later duplicate record in this same batch.
                        t_cuts = {k: v for k, v in t_cuts.items() if k not in (rscope, "")}
                        state[str(d.get("id"))] = (t_cuts, t_scope, t_revs, t_rbounds, t_fallback)
                d = {**d, "content": _secrets.redact_secrets(str(d["content"]))[0]}  # never restore a raw credential
                local = c.execute(
                    "SELECT scope, superseded_by, superseded_at, deleted_at FROM memories WHERE id=?",
                    [d["id"]],
                ).fetchone()
                if local is not None:
                    if local["scope"] == d["scope"]:
                        new_sup = d.get("superseded_by") if not local["superseded_by"] else None
                        if new_sup == d["id"]:
                            new_sup = None
                        if new_sup:
                            tgt = c.execute("SELECT superseded_by FROM memories WHERE id=?", [new_sup]).fetchone()
                            if tgt is not None and tgt["superseded_by"] == d["id"]:
                                new_sup = None
                        new_del = d.get("deleted_at") if not local["deleted_at"] else None
                        if new_sup or new_del is not None:
                            c.execute(
                                "UPDATE memories SET superseded_by=COALESCE(superseded_by, ?),"
                                " superseded_at=COALESCE(superseded_at, ?), deleted_at=COALESCE(deleted_at, ?)"
                                " WHERE id=?",
                                [new_sup, d.get("superseded_at") if new_sup else None, new_del, d["id"]],
                            )
                    continue
                tags = d.get("tags") or []
                c.execute(
                    "INSERT OR IGNORE INTO memories (id, scope, kind, key, content, tags, meta, source, importance,"
                    " pinned, content_hash, created_at, updated_at, accessed_at, access_count, expires_at,"
                    " superseded_by, superseded_at, deleted_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        d["id"], d["scope"], d.get("kind", "fact"), d.get("key"), d["content"],
                        " ".join(tags) if isinstance(tags, list) else tags, json.dumps(d.get("meta") or {}),
                        d.get("source"), d.get("importance", 0.5), int(bool(d.get("pinned"))),
                        T.content_hash(d["content"]), d["created_at"], d.get("updated_at", d["created_at"]),
                        d.get("accessed_at"), d.get("access_count", 0), d.get("expires_at"),
                        d.get("superseded_by"), d.get("superseded_at"), d.get("deleted_at"),
                    ],
                )
                inserted = c.execute("SELECT changes()").fetchone()[0]
                n += inserted
                if inserted:
                    self._link_entities(c, d["id"], d["content"], d.get("updated_at") or self.clock())
                    self._link_relations(c, d["id"], d["scope"], d.get("kind", "fact"), d["content"],
                                         d.get("meta") or {}, d.get("source"), self.clock())
        return n
