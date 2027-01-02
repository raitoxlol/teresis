"""The memory store: one SQLite file, safe for many concurrent agent processes."""

from __future__ import annotations

import hashlib
import heapq
import json
import logging
import math
import os
import re
import sqlite3
import sys
import threading
import time
import uuid
from weakref import WeakValueDictionary
from bisect import bisect_right
from collections import Counter, OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from contextvars import copy_context
from copy import copy
from dataclasses import dataclass, field, replace
from itertools import chain, islice
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Literal, Sequence

from . import classical as _classical
from . import consolidation as _consolidation
from . import embed as _embed
from . import graph as _graph
from . import entities as _entities
from . import hermes_capture as _capture
from . import lessons as _lessons
from . import provenance as _prov
from . import relations as _relations
from . import rendering as _rendering
from . import retrieval_feedback as _retrieval_feedback
from . import secrets as _secrets
from . import temporal as _temporal
from . import text as T
from .strength import add_identity, bound_reports as _bound_reports, carry_outcomes, tag as _tag, count as _count, prior as strength_prior
from .claims import _CORRECTION_MARK, _MOVED_FROM, _REJECTS
# Everything below moved out of this module; it is re-exported so ``teresis.store`` keeps its names.
from .memory import (  # noqa: F401
    _WRITE_PROVENANCE,
    Memory,
    RememberResult,
    RevisionConflict,
    _check_revision,
    _record_matches_revisions,
    _record_memory,
    claim_hash_of,
    revision_of,
)
from .ranking import (  # noqa: F401
    _ASKS_TIME,
    _ENDS_WITH_QUESTION,
    _FRAME_STEMS,
    _INDEX_TERM_MAX_CHARS,
    _INDEX_TERMS_MAX,
    _ROBERTSON_MIN_ROWS,
    _STATES_TIME,
    _STATS_MAX,
    _STATS_MAX_DF,
    _TERMS_MAX_CHARS,
    _TERMS_MAX_ROWS,
    _TERMS_MAX_TERMS,
    Weights,
    _ascii_fts_terms,
    _idf,
    _index_tokenizer,
    _LazyIndexTokenizer,
    _TermCache,
)
from .storage_paths import sqlite_workspace
from .schema import (  # noqa: F401
    _PORTER_TOKENIZER,
    SCHEMA,
    SCHEMA_VERSION,
    INDEX_SCHEMA,
    INDEX_CHANGE_WINDOW,
    _CONTEXT_KIND,
    _add_link_explicit,
    _execute_schema,
    _has_link_explicit,
    _read_indexes,
    default_db_path,
)
from .scopes import (  # noqa: F401
    _cutoff_for_scope,
    _merged_scope,
    _parse_rev_bounds,
    _parse_scope_cutoffs,
    _revision_set,
    _scope_field,
    _tomb_scopes,
    scope_chain,
)

log = logging.getLogger("teresis")

DAY = 86400.0


def _new_memory_id() -> str:
    # A digits-only UUID prefix can look like a payment card to handoff
    # and prompt guards. Resample at creation, leaving imported IDs alone.
    while True:
        candidate = uuid.uuid4().hex[:16]
        if not candidate.isdigit():
            return candidate


def _pair(id_a: str, id_b: str) -> tuple[str, str]:
    """An unordered memory id pair in one stable order."""
    return (id_a, id_b) if id_a <= id_b else (id_b, id_a)


def _corrections(memory: Memory) -> tuple[str, ...]:
    ids = (memory.meta or {}).get("corrected_by")
    if isinstance(ids, str):
        return (ids,)
    return tuple(mid for mid in ids if isinstance(mid, str)) if isinstance(ids, list) else ()


def _rowid_runs(rowids):
    """Coalesce nearby sorted rowids so FTS5 can seek past unrelated parts of the corpus."""
    first = last = None
    for rid in rowids:
        if last is not None and rid - last > 256:
            yield first, last
            first = None
        if first is None:
            first = rid
        last = rid
    if first is not None:
        yield first, last


def _read_user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _newer_schema_error(found: int, path: os.PathLike | str | None = None) -> sqlite3.DatabaseError:
    where = str(path) if path is not None else "this database"
    return sqlite3.DatabaseError(
        f"{where} was written by a newer Teresis (schema {found}; this build reads up to "
        f"{SCHEMA_VERSION}). Upgrade teresis."
    )


def _ensure_openable(conn: sqlite3.Connection, path: os.PathLike | str | None = None) -> int:
    """Accept a new file or a readable Teresis schema before changing any journal or table."""
    found = _read_user_version(conn)
    if found > SCHEMA_VERSION:
        raise _newer_schema_error(found, path)
    has_memories, populated = conn.execute(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='memories'),"
        " EXISTS(SELECT 1 FROM sqlite_master WHERE name NOT GLOB 'sqlite_*')"
    ).fetchone()
    if has_memories:
        columns = {r[1] for r in conn.execute("PRAGMA table_info(memories)")}
        if {"id", "scope", "kind", "content", "content_hash", "created_at", "updated_at"} <= columns:
            return found
    elif not found and not populated:
        return 0
    # Another process may have upgraded the schema between the version and table reads.
    current = _read_user_version(conn)
    if current > SCHEMA_VERSION:
        raise _newer_schema_error(current, path)
    raise sqlite3.DatabaseError(f"{path or 'this database'} has no compatible Teresis memories table")


# Which rows are live "now" (the one bound value is the current time).
_LIVE_SQL = ("{a}.superseded_by IS NULL AND {a}.deleted_at IS NULL "
             "AND ({a}.expires_at IS NULL OR {a}.expires_at > ?)")
_SESSION_SQL = ("m.kind='episode' AND m.scope=? AND json_type(m.meta, '$.session_id') IN ('text','integer') "
                "AND CAST(json_extract(m.meta, '$.session_id') AS TEXT)=?")


def _session_id(meta: dict[str, Any] | None) -> str | None:
    sid = (meta or {}).get("session_id")
    return str(sid) if type(sid) in (int, str) and sid != "" else None


def _tag_name(value: str) -> str:
    # The database uses spaces to separate distinct tags.
    return re.sub(r"\s", "-", value.strip())


def _tag_text(tags: Iterable[str]) -> str:
    unique: dict[str, str] = {}
    for value in tags:
        if name := _tag_name(value):
            unique.setdefault(name.lower(), name)
    return " ".join(unique.values())


_ASCII_WORDS = re.compile(r"[a-z0-9]+", re.ASCII)
_BAD_SCOPE = re.compile('[\x00-\x1f\x7f"<>]')


def _import_record(d: dict) -> dict:
    """One export record, normalised or refused before it is written.

    ``import_`` restores fields verbatim, so a crafted bundle must not land a wrong type in a
    column (e.g. markup in ``importance``, which the UI prints inside a template)."""
    rid = d.get("id")

    def err(field: str, want: str) -> ValueError:
        return ValueError(f"import record {rid!r}: {field} must be {want}")

    for field in ("id", "scope", "content"):
        if not isinstance(d.get(field), str) or not d[field].strip():
            raise err(field, "a non-empty string")
    if _BAD_SCOPE.search(d["scope"]):
        raise ValueError("scope must not contain control characters, quotes or angle brackets")
    out = dict(d)
    kind = d.get("kind", "fact")
    if not isinstance(kind, str) or not kind:
        raise err("kind", "a non-empty string")
    out["kind"] = kind
    for field in ("key", "source", "superseded_by"):
        if d.get(field) is not None and not isinstance(d[field], str):
            raise err(field, "a string or null")
    tags = d.get("tags")
    if tags is not None and not isinstance(tags, str) \
            and not (isinstance(tags, list) and all(isinstance(t, str) for t in tags)):
        raise err("tags", "a string or a list of strings")
    if d.get("meta") is not None and not isinstance(d["meta"], dict):
        raise err("meta", "an object or null")

    def number(field: str, *, default=None, required: bool = False, integer: bool = False):
        want = "an integer >= 0" if integer else "a finite number"
        v = d.get(field)
        if v is None:
            if required:
                raise err(field, want)
            return default
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise err(field, want if required else want + " or null")
        f = float(v)
        if not math.isfinite(f):
            raise err(field, want if required else want + " or null")
        if integer:
            i = int(v)
            if i != f or i < 0:
                raise err(field, "an integer >= 0 or null")
            return i
        return f

    key, tags, meta, source, _ = _secrets.redact_fields(
        key=out.get("key"), tags=out.get("tags"), meta=out.get("meta"), source=out.get("source"))
    out["key"], out["tags"], out["meta"], out["source"] = key, tags, meta, source

    out["importance"] = min(1.0, max(0.0, number("importance", default=0.5)))
    out["access_count"] = number("access_count", default=0, integer=True)
    out["created_at"] = number("created_at", required=True)
    out["updated_at"] = number("updated_at", default=out["created_at"])
    for field in ("accessed_at", "expires_at", "superseded_at", "deleted_at"):
        if field in d:
            out[field] = number(field)
    return out


class AmbiguousKey(RevisionConflict):
    """A conditional edit would retire another active version with the same key."""

    def __init__(self, memory_id: str, revision: str):
        self.memory_id = memory_id
        self.current = self.expected = revision
        self.superseded_by = None
        ValueError.__init__(self, "another active memory uses this key. Resolve the conflicting values before editing")


@dataclass
class _VisibleStats:
    total: int
    avgdl: float
    dense: bool = False
    df: dict[str, int] = field(default_factory=dict)
    # One successful result per lexical channel. Never retain rows or final ranks.
    hits: dict[str, tuple[tuple, dict[str, float]]] = field(default_factory=dict)
    skip_trigram_scan: bool = False


def _fallback_scores(stats, channel, scorer, where, params, n, *inputs):
    """Key exactly the arguments passed to the scorer, except visibility already in stats.

    Scorers must take all configuration explicitly. Channel selection and fusion run on every read.
    """
    if (stats is None or stats.total <= _classical._INDEX_MAX_ROWS or not 0 < n <= 128
            or any(type(x) not in (str, int, float, bool, type(None)) for x in inputs)):
        return scorer(where, params, n, *inputs)
    key = (n, *(hashlib.sha256(x.encode("utf-8", "surrogatepass")).digest()
                if isinstance(x, str) else x for x in inputs))
    cached = stats.hits.get(channel)
    if cached and cached[0] == key:
        return cached[1]
    scores = scorer(where, params, n, *inputs)
    if scores and all(len(mid) <= 128 for mid in scores):
        stats.hits[channel] = (key, scores)
    return scores


class MemoryStore:
    """Use one_shot_recall=True only when closing the store after one search.

    A proven lexical miss can then skip building the scope index. By default
    a miss warms the index so the next search can reuse it.

    read_only=True requests a read-only file handle. For local previews
    read_only="query_only" lets SQLite clean up its own temporary files
    on a clean database while still refusing SQL writes.
    """

    def __init__(
        self,
        path: str | os.PathLike | None = None,
        *,
        embedder: _embed.Embedder | None | str = "env",
        reranker: _embed.Reranker | None | str = "env",
        weights: Weights | None = None,
        clock=time.time,
        busy_timeout: float = 30.0,
        read_only: bool | Literal["query_only"] = False,
        consolidated_retrieval: bool = False,
        adaptive_retrieval: bool = False,
        one_shot_recall: bool = False,
    ):
        self.path = sqlite_workspace(path)
        if self.path.suffix == ".agent":
            raise ValueError("use teresis ui --db FILE.agent or AgentStore for native journals")
        if not read_only and str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.embedder = _embed.from_env() if embedder == "env" else embedder
        self.reranker = _embed.reranker_from_env() if reranker == "env" else reranker
        self.w = weights or Weights()
        self.consolidated_retrieval = consolidated_retrieval
        self.adaptive_retrieval = adaptive_retrieval
        # A single-use reader can skip warming the index without delaying a later hit.
        self._one_shot_recall = one_shot_recall
        self._index_terms: OrderedDict[str, tuple[str, ...]] = OrderedDict()
        self._checked_offers: OrderedDict[bytes, None] = OrderedDict()
        if (override := os.environ.get("TERESIS_WEIGHTS")) and weights is None:
            try:  # e.g. TERESIS_WEIGHTS={entity_hop: 0.25} for A/B benchmarking
                self.w = replace(self.w, **json.loads(override))
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                log.warning("ignoring bad TERESIS_WEIGHTS: %s", exc)
        if self.embedder and self.w.vector > 0:
            _embed._numpy()
        self.native_dialogue = None  # bound only by an initialized Hermes profile
        self.clock = clock
        self._lock = threading.RLock()
        self._vector_executor: ThreadPoolExecutor | None = None
        self._vector_future: Future[list[list[float]]] | None = None
        self._tx_depth = 0
        self._pending_scrub = False
        self._wal_scrub_pending = False
        self._link_explicit = False  # memory_entities.explicit is known to exist
        self._snapshot_time: float | None = None
        self._snapshot_depth = 0  # inside _snapshot(): the connection must not be swapped
        self._term_cache = _TermCache()
        self._stats_cache: OrderedDict[tuple, _VisibleStats] = OrderedDict()
        self._last_totals: tuple[tuple, float, tuple] | None = None
        self._have_changes = False
        self._last_change_head: tuple[int, int, int] | None = None
        self._shared_docs = WeakValueDictionary()
        self._write_masks: OrderedDict = OrderedDict()
        # Each slot represents one SQL visibility predicate.
        self._scope_index_cache: OrderedDict[tuple, _classical.ScopeIndex] = OrderedDict()
        # (model, where, params, generation) -> VectorIndex (strictly scope-local unit-vector cache)
        self._vector_index_cache: OrderedDict[tuple, _embed.VectorIndex | None] = OrderedDict()
        self._touch_changes = 0  # access_count writes: they cannot change any cached statistic
        self._busy = max(0.0, float(busy_timeout))
        self.read_only = False
        self._ident: tuple[int, int] | None = None
        if read_only:
            try:
                self._conn = self._reader(query_only=read_only == "query_only")
            except sqlite3.OperationalError as exc:
                self._conn = self._static_reader(exc)
            try:
                self._link_explicit = _has_link_explicit(self._conn)
                self._have_changes = self._has_change_window(self._conn)
                self._local_ranking = _read_user_version(self._conn) >= 5
            except BaseException:
                self._conn.close()
                raise
            self.read_only = True
        else:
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
            uri = f"{self.path.resolve().as_uri()}?mode=ro&immutable=1"
            c = sqlite3.connect(uri, uri=True, isolation_level=None, check_same_thread=False, timeout=self._busy)
        else:
            c = sqlite3.connect(str(self.path), isolation_level=None, check_same_thread=False, timeout=self._busy)
        c.row_factory = sqlite3.Row
        c.create_function("teresis_lower", 1, str.lower, deterministic=True)
        return c

    @staticmethod
    def _has_journal(path: Path) -> bool:
        return any(os.path.lexists(f"{path}{ext}") for ext in ("-wal", "-shm", "-journal"))

    def _reader(self, *, query_only: bool = False) -> sqlite3.Connection:
        # A SQLite mode=ro reader can create an empty WAL and shared-memory file
        # but cannot remove them on close. Leave existing logs to the writer
        # so a preview never asks SQLite to checkpoint a pending WAL.
        path = self.path.resolve()
        mode = "rw" if query_only and not self._has_journal(path) else "ro"
        uri = f"{path.as_uri()}?mode={mode}"
        c = sqlite3.connect(uri, uri=True, isolation_level=None, check_same_thread=False, timeout=self._busy)
        c.row_factory = sqlite3.Row
        try:
            c.create_function("teresis_lower", 1, str.lower, deterministic=True)
            if query_only:
                c.execute("PRAGMA query_only=ON")
            _ensure_openable(c, self.path)
            return c
        except BaseException:
            c.close()
            raise

    def _static_reader(self, error: sqlite3.OperationalError) -> sqlite3.Connection:
        # A clean WAL database can still need permission to create -shm. Immutable
        # mode skips recovery and locking, so never use it with a journal or live WAL.
        message = str(error).lower()
        path = self.path.resolve()
        if (not any(s in message for s in ("readonly", "read-only", "unable to open"))
                or not path.is_file() or (os.access(path, os.W_OK) and os.access(path.parent, os.W_OK))
                or self._has_journal(path)):
            raise error
        c = self._connect(immutable=True)
        try:
            _ensure_openable(c, path)
            c.execute("SELECT 1 FROM memories LIMIT 1").fetchall()
            return c
        except BaseException:
            c.close()
            raise

    def _open(self) -> None:
        """Open the database. A current-schema file takes no write lock, so a busy writer cannot stall
        startup, and a file or directory that cannot be written still serves recall (read-only).
        A file stamped by a newer teresis is refused before any pragma, DDL or stamp touches it,
        on every path (first open, read-only fallback, reopen after a replace)."""
        memory = str(self.path) == ":memory:"
        if not memory and not self.path.exists():
            try:  # create owner-only: a memory file can hold private facts
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            except FileExistsError:
                pass  # another process won the create race
        c = self._connect()
        try:
            version = _ensure_openable(c, self.path)  # reject a newer schema before any write/WAL/DDL
            if not memory:
                try:
                    c.execute("PRAGMA journal_mode=WAL")
                except sqlite3.OperationalError:
                    pass  # read-only file or directory: keep whatever mode it has
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA secure_delete=ON")  # deleted pages are zeroed, not just unlinked
            c.execute(f"PRAGMA busy_timeout={int(self._busy * 1000)}")
            has_explicit = False
            if version != SCHEMA_VERSION:
                with self._lock:
                    c.execute("BEGIN IMMEDIATE")
                    try:
                        _ensure_openable(c, self.path)  # re-check under the same lock/transaction as DDL and stamp
                        _execute_schema(c, SCHEMA)
                        has_explicit = _read_indexes(c)
                        c.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                    except BaseException:
                        if c.in_transaction:
                            c.execute("ROLLBACK")
                        raise
                    c.execute("COMMIT")
            else:
                try:
                    c.execute("PRAGMA busy_timeout=0")
                    has_explicit = _read_indexes(c)
                except sqlite3.OperationalError:
                    pass  # read-only or busy: the indexes are an optimisation only
                finally:
                    c.execute(f"PRAGMA busy_timeout={int(self._busy * 1000)}")
                try:
                    c.execute("SELECT 1 FROM memories LIMIT 1").fetchall()  # also proves the file is readable here
                except sqlite3.OperationalError:
                    raise
                except sqlite3.DatabaseError as exc:  # damaged pages: stay up, every call reports the damage
                    log.warning("teresis database %s looks damaged (%s); continuing, run `teresis doctor`", self.path, exc)
            try:
                if not has_explicit:
                    _add_link_explicit(c)
                self._link_explicit = True
            except sqlite3.DatabaseError:  # Busy or read-only. A writer must finish the upgrade.
                self._link_explicit = False
            self._conn = c
            self.read_only = False
        except sqlite3.OperationalError as exc:
            c.close()
            if memory:
                raise
            ro = self._static_reader(exc)
            log.warning("teresis database %s is not writable; recall works, writes are refused", self.path)
            try:
                self._link_explicit = _has_link_explicit(ro)
            except sqlite3.DatabaseError:
                self._link_explicit = False
            self._conn = ro
            self.read_only = True
        except BaseException:
            c.close()
            raise
        self._have_changes = self._has_change_window(self._conn)
        self._local_ranking = not self.read_only or _read_user_version(self._conn) >= 5
        self._stats_cache.clear()  # change counters restart with every connection
        self._last_totals = None
        self._scope_index_cache.clear()
        self._shared_docs.clear()
        self._write_masks.clear()
        self._vector_index_cache.clear()
        self._touch_changes = 0
        self._ident = None if memory else self._file_ident()

    def _ensure_fresh(self) -> None:
        """Follow the path: if the file was deleted or replaced (restore, manual move), reopen it."""
        if self._tx_depth:
            if not self._conn.in_transaction:
                raise sqlite3.OperationalError("SQLite rolled back the active write transaction")
            return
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
            if self._vector_executor is not None:
                self._vector_executor.shutdown(wait=False, cancel_futures=True)
                self._vector_executor = self._vector_future = None
            if self._wal_scrub_pending and not self.read_only:
                self._checkpoint_truncate()
            self._term_cache.clear()
            T.porter_stem.cache_clear()
            self._index_terms.clear()
            self._checked_offers.clear()
            self._last_totals = None
            self._stats_cache.clear()
            self._scope_index_cache.clear()
            self._shared_docs.clear()
            self._write_masks.clear()
            self._vector_index_cache.clear()
            self._conn.close()
            self._ident = None  # closed for good: a late caller must not reopen (or recreate) the file

    def __enter__(self) -> "MemoryStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _begin(self, statement: str) -> None:
        """An interrupted BEGIN or SAVEPOINT can take effect before execute raises."""
        active = self._conn.in_transaction
        try:
            self._conn.execute(statement)
        except BaseException:
            if not active and self._conn.in_transaction:
                self._conn.execute("ROLLBACK")
            raise

    def _in_write(self) -> bool:
        """The current caller owns the writer if a transaction is open under its lock."""
        with self._lock:
            return self._tx_depth > 0

    def _write(self) -> AbstractContextManager[sqlite3.Connection]:
        """Reserve the writer immediately. Nested writes use a savepoint."""
        return self._transaction(deferred=False)

    @contextmanager
    def _transaction(self, *, deferred: bool) -> Iterator[sqlite3.Connection]:
        """Only defer for a caller that can replay a failed read-to-write upgrade."""
        with self._lock:
            if self.read_only:
                raise sqlite3.OperationalError("memory database is read-only (its file or directory is not writable)")
            self._ensure_fresh()
            nested = self._tx_depth > 0
            scrub_before = self._pending_scrub
            sp = f"teresis_sp{self._tx_depth}"
            begin = "BEGIN DEFERRED" if deferred else "BEGIN IMMEDIATE"
            self._begin(f"SAVEPOINT {sp}" if nested else begin)
            self._tx_depth += 1
            adding = not nested and not self._link_explicit
            try:
                if adding:
                    _add_link_explicit(self._conn)
                if not nested and (not self._have_changes or not self._has_change_window(self._conn)):
                    if self._conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='index_changes'").fetchone():
                        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(index_changes)")}
                        if not {"tag", "deleted"} <= cols:
                            for trig in ("index_changes_trim", "index_mem_replace", "index_mem_rekey", "index_mem_source",
                                         "index_mem_insert", "index_mem_delete", "index_mem_update"):
                                self._conn.execute(f"DROP TRIGGER IF EXISTS {trig}")
                            self._conn.execute("DROP TABLE index_changes")
                    _execute_schema(self._conn, INDEX_SCHEMA)
                    self._have_changes = False
                if not nested and self._conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='decision_terms' AND type='table'"
                ).fetchone():
                    from . import decisions
                    decisions.install(self._conn)
                yield self._conn
                self._ensure_fresh()
                if not nested and self._conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='decision_pending' AND type='index'"
                ).fetchone():
                    from .decisions import settle
                    settle(self._conn, self.clock())
                self._conn.execute(f"RELEASE {sp}" if nested else "COMMIT")
            except BaseException:
                self._pending_scrub = scrub_before
                # Interrupts and ON CONFLICT ROLLBACK may have ended the entire transaction.
                if self._conn.in_transaction:
                    if nested:
                        self._conn.execute(f"ROLLBACK TO {sp}")
                        self._conn.execute(f"RELEASE {sp}")
                    else:
                        self._conn.execute("ROLLBACK")
                raise
            finally:
                self._tx_depth -= 1
            if nested:
                return
            if not self._have_changes:
                self._scope_index_cache.clear()
                self._write_masks.clear()
                self._shared_docs.clear()
                self._last_change_head = None
                self._have_changes = True
            if adding:
                self._link_explicit = True
            if self._pending_scrub:
                self._pending_scrub = False
                self._scrub_indexes()
            elif self._wal_scrub_pending:
                self._checkpoint_truncate()

    transaction = _write
    atomic_write = _write

    @contextmanager
    def _snapshot(self) -> Iterator[sqlite3.Connection]:
        """Several reads of one database state (a read transaction, or a savepoint of the write
        transaction already open). Nothing inside may write."""
        with self._lock:
            self._ensure_fresh()
            self._begin("SAVEPOINT teresis_read")
            self._snapshot_depth += 1
            try:
                yield self._conn
            finally:
                self._snapshot_depth -= 1
                if not self._snapshot_depth:
                    self._snapshot_time = None
                if self._conn.in_transaction:  # a fatal error may already have ended it
                    self._conn.execute("RELEASE teresis_read")

    def _q(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            self._ensure_fresh()
            return self._conn.execute(sql, params).fetchall()

    def _read_time(self) -> float:
        """Nested reads share one expiry boundary until the outer snapshot ends."""
        with self._lock:
            if not self._snapshot_depth:
                return self.clock()
            if self._snapshot_time is None:
                self._snapshot_time = self.clock()
            return self._snapshot_time

    def _active_sql(self, alias: str = "m", as_of: float | None = None) -> tuple[str, list[Any]]:
        if as_of is None:
            now = self._read_time()
            return _LIVE_SQL.format(a=alias), [now]
        return (
            f"{alias}.created_at <= ? AND ({alias}.superseded_at IS NULL OR {alias}.superseded_at > ?) "
            f"AND ({alias}.deleted_at IS NULL OR {alias}.deleted_at > ?) "
            f"AND ({alias}.expires_at IS NULL OR {alias}.expires_at > ?)",
            [as_of, as_of, as_of, as_of],
        )

    def _embed_one(self, content: str) -> bytes | None:
        if not self.embedder:
            return None
        try:
            return _embed.pack(self.embedder.embed([content])[0])
        except Exception as exc:  # never lose a memory because the embedder is down
            log.warning("embedding failed, storing without vector: %s", exc)
            return None

    def _episode_embedding_text(self, content: str, scope: str, session_id: str, now: float, *,
                                memory_id: str | None = None, key: str | None = None,
                                replaces: str | None = None) -> str:
        boundary = ("m.created_at <= ?" if memory_id is None else
                    "(m.created_at, m.rowid) < (?, (SELECT rowid FROM memories WHERE id=?))")
        params = [now] if memory_id is None else [now, memory_id]
        rows = self._q(
            f"SELECT m.content FROM memories m WHERE {_SESSION_SQL} AND {_LIVE_SQL.format(a='m')}"
            f" AND {boundary} AND m.id IS NOT ? AND (? IS NULL OR m.key IS NOT ?)"
            " AND m.source IS NOT ? ORDER BY m.created_at DESC, m.rowid DESC LIMIT 2",
            [scope, session_id, now, *params, replaces, key, key, _capture.NATIVE],
        )
        return "\n".join([*(_secrets.redact_secrets(r[0])[0] for r in reversed(rows)), content])

    def _invalidate_episode_successors(self, c: sqlite3.Connection, ids: Iterable[str]) -> None:
        # Vectors can outlive the embedder that created them.
        if c.execute("SELECT 1 FROM vectors LIMIT 1").fetchone() is None:
            return
        changed = False
        for mid in ids:
            row = c.execute(
                "SELECT rowid, scope, created_at, superseded_at, deleted_at, expires_at, meta"
                " FROM memories WHERE id=? AND kind='episode' AND source IS NOT ?",
                [mid, _capture.NATIVE],
            ).fetchone()
            if row is None or (sid := _session_id(json.loads(row["meta"]))) is None:
                continue
            bounds = [row[field] for field in ("superseded_at", "deleted_at", "expires_at") if row[field] is not None]
            cutoff = min(bounds, default=math.inf)
            n = c.execute(
                "DELETE FROM vectors WHERE memory_id IN ("
                f"SELECT m.id FROM memories m WHERE {_SESSION_SQL} AND m.source IS NOT ?"
                " AND (m.created_at, m.rowid) > (?, ?) AND m.created_at <= ?"
                " AND EXISTS (SELECT 1 FROM vectors WHERE memory_id=m.id)"
                " AND NOT EXISTS (SELECT 1 FROM memories p"
                f" WHERE {_SESSION_SQL.replace('m.', 'p.')} AND p.source IS NOT ?"
                " AND (p.created_at, p.rowid) > (?, ?) AND (p.created_at, p.rowid) < (m.created_at, m.rowid)"
                " AND (p.superseded_at IS NULL OR p.superseded_at > m.created_at)"
                " AND (p.deleted_at IS NULL OR p.deleted_at > m.created_at)"
                " AND (p.expires_at IS NULL OR p.expires_at > m.created_at) LIMIT 1 OFFSET 1))",
                [row["scope"], sid, _capture.NATIVE, row["created_at"], row["rowid"], cutoff,
                 row["scope"], sid, _capture.NATIVE, row["created_at"], row["rowid"]],
            ).rowcount
            changed |= n > 0
        if changed:
            self._vector_index_cache.clear()

    # ------------------------------------------------------------------ write
    def branches(self, scope: str = "global"):
        """Open the named memory branches for one exact scope in this database."""
        from .branches import MemoryBranches

        return MemoryBranches(self, scope)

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
        _capture_id: str | None = None,
        _prepared_embedding: tuple[str, bytes | None] | None = None,
        quarantine_only: bool = False,
    ) -> RememberResult:
        """Store a memory. Dedupes exact/near repeats and supersedes stale values.

        * Same normalized content, kind and scope -> reinforce the existing memory ("duplicate").
        * Same ``key`` in scope (e.g. ``user.editor``) -> old value is superseded, history kept.
        * Near-duplicate that the new text strictly refines -> old one superseded ("refined").
        * ``replaces=<id>`` -> explicit supersession.
        * ``scrub_secrets`` (default on) rewrites credential-looking spans to
          ``[REDACTED:<kind>]`` before anything is hashed, embedded or persisted, so raw
          secrets never reach SQLite or a remote embedder.

        ``quarantine_only`` inserts only unkeyed candidates and leaves exact duplicates
        untouched. It skips embeddings, refinement and correction links.
        """
        if quarantine_only and (kind != _prov.CANDIDATE_KIND or key or replaces or embedding_owner):
            raise ValueError("quarantine-only writes require an unkeyed candidate")
        content = (content or "") if _capture_id else (content or "").strip()
        if not content.strip():
            raise ValueError("content must be non-empty")
        meta = _lessons.normalize_meta(kind, meta)
        redacted: list[str] = []
        if scrub_secrets:
            content, redacted = _secrets.redact_secrets(content)
            key, tags, meta, source, field_kinds = _secrets.redact_fields(
                key=key, tags=list(tags), meta=meta, source=source)
            redacted += [k for k in field_kinds if k not in redacted]
            if redacted:
                log.warning("memory content contained %s; stored redacted", ", ".join(redacted))
        scope = scope.strip("/") or "global"
        if _BAD_SCOPE.search(scope):
            raise ValueError("scope must not contain control characters, quotes or angle brackets")
        importance = min(1.0, max(0.0, float(importance)))
        if ttl_days is not None and not math.isfinite(float(ttl_days)):
            raise ValueError("ttl_days must be a finite number")
        if _expires_specified and _expires_at is not None and not math.isfinite(float(_expires_at)):
            raise ValueError("expires_at must be a finite number")
        tag_str = _tag_text(tags).lower()
        lesson = _lessons.fields(kind, meta)
        indexed = _lessons.search_content(content, lesson)
        if _lessons.lesson_kind(kind, meta) == "lesson" and meta is not None:
            meta = {k: v for k, v in meta.items() if k != _lessons.SEARCH_PROJECTION}
            if indexed != content:
                meta[_lessons.SEARCH_PROJECTION] = True
        content = indexed
        if kind == "fact" and pinned and (key or "").startswith("block."):
            from . import blocks
            blocks.check_length(content, blocks.budget(meta or {}))
        h = T.content_hash(content)
        session_id = _session_id(meta) if kind == "episode" else None
        contextual_embedding = bool(self.embedder and session_id is not None and not embedding_owner
                                    and not quarantine_only and _prepared_embedding is None)
        embedding_text = None
        # A candidate is never embedded until it is approved, however it is written or edited.
        if embedding_owner or quarantine_only or kind == _prov.CANDIDATE_KIND:
            vec = None
        elif _prepared_embedding is not None:
            clean, vec = _prepared_embedding
            if clean != content:
                raise ValueError("prepared embedding does not match the stored text")
        elif contextual_embedding:
            vec = None
            if not self._in_write():
                embedding_text = self._episode_embedding_text(
                    content, scope, session_id, self.clock(), key=key or None, replaces=replaces)
                vec = self._embed_one(embedding_text)
        else:
            vec = self._embed_one(content)

        refined = False
        correction = None
        with self._write() as c:
            # Another writer can commit while we embed or wait for the lock.
            # Use one time for live predecessors, expiry and the new version.
            now = self.clock()
            active, active_params = _LIVE_SQL.format(a="m"), [now]
            if _capture_id:
                if self._tombstoned(c, [_capture_id]):
                    return RememberResult(_capture_id, "withdrawn")
                previous = c.execute("SELECT deleted_at FROM memories WHERE id=?", [_capture_id]).fetchone()
                if previous is not None:
                    return RememberResult(_capture_id, "withdrawn" if previous[0] is not None else "duplicate")
            if replaces:
                _check_revision(c, replaces, _expected_revision)
            if (key or "").startswith("block."):
                from . import blocks
                blocks.check_slot(self, scope, key, replaces)
            # Read a named slot once, for both reinforcement and replacement.
            slot = c.execute(
                f"SELECT * FROM memories m WHERE scope=? AND key=? AND {active}",
                [scope, key, *active_params],
            ).fetchall() if key else []
            # Explicit corrections must supersede the target even when their text exists elsewhere.
            dup = None
            # An import can leave competing values. Reasserting one by key
            # must settle the whole slot, even if that text already exists.
            if not replaces and not _capture_id and len(slot) <= 1:
                matches = slot if key else c.execute(
                    f"SELECT * FROM memories m WHERE scope=? AND content_hash IN (?,?) AND kind=? AND {active}",
                    [scope, h, T.legacy_sync_hash(content), kind, *active_params],
                )
                dup = next((row for row in matches if row["kind"] == kind
                            and T.same_fact(row["content"], content)
                            and _lessons.fields(kind, json.loads(row["meta"] or "{}")) == lesson), None)
            if dup is None and not lesson and kind not in ("episode", _prov.CANDIDATE_KIND) and not key and not replaces:
                claim_hit = self._claim_correction(c, content, scope, kind, active, active_params)
                if claim_hit is not None and not _lessons.fields(
                        claim_hit["kind"], json.loads(claim_hit["meta"] or "{}")):
                    replaces = claim_hit["id"]
                    from . import claims as _claims
                    correction = _claims.describe(claim_hit["content"], content)
            if quarantine_only and dup is not None:
                return RememberResult(dup["id"], "duplicate", redacted=redacted)
            if dup is None and not lesson and not key and not replaces and not quarantine_only and not _capture_id:
                near = self._near_duplicate(c, content, scope, kind, active, active_params)
                if near is not None and _lessons.fields(near[0]["kind"], json.loads(near[0]["meta"] or "{}")):
                    near = None
                if near is not None and near[1] == "refine":
                    replaces, refined = near[0]["id"], True
                elif near is not None:
                    dup = near[0]
            if dup is not None:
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

            new_id = _capture_id or _new_memory_id()
            replaced: list[str] = [r["id"] for r in slot]
            if slot:
                # A single-record edit cannot retire another version of the same key.
                # A vault move to a different key checks its destination separately.
                if _expected_revision is not None and len(replaced) > 1 and replaces in replaced:
                    raise AmbiguousKey(replaces, _expected_revision)
                # A correction to a timed slot must not silently extend retention.
                if ttl_days is None and not _expires_specified:
                    expiries = [r["expires_at"] for r in slot if r["expires_at"] is not None]
                    if expiries:
                        _expires_at = min(expiries)
                        _expires_specified = True
            if replaces:
                row = c.execute(f"SELECT id, key, expires_at FROM memories m WHERE id=? AND (scope=? OR ?) AND {active}",
                                [replaces, scope, int(bool(_any_scope)), *active_params]).fetchone()
                if row is None:
                    raise KeyError(f"no active memory {replaces!r}")
                # An inferred successor continues the same named fact. Explicit
                # replacements can deliberately remove or change the key.
                if (refined or correction) and row["key"] and not row["key"].startswith("block."):
                    if not scrub_secrets or not _secrets.contains_secret(row["key"]):
                        key = row["key"]
                if ttl_days is None and not _expires_specified and row["expires_at"] is not None:
                    _expires_at, _expires_specified = row["expires_at"], True
                replaced.append(row["id"])
            replaced = list(dict.fromkeys(replaced))
            self._invalidate_episode_successors(c, replaced)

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
            if vec is not None and embedding_text is not None and embedding_text != self._episode_embedding_text(
                    content, scope, session_id, now, memory_id=new_id):
                vec = None
            if vec is not None:
                c.execute(
                    "INSERT INTO vectors(memory_id, model, vec) VALUES (?,?,?)", [new_id, self.embedder.name, vec]
                )
            elif embedding_owner and kind != _prov.CANDIDATE_KIND:
                c.execute("INSERT INTO pending_embeddings VALUES (?,?)", [new_id, embedding_owner])
            if not quarantine_only and not (kind == _prov.CANDIDATE_KIND and _prov.requires_review(meta, source)):
                self._link_entities(c, new_id, content, now)
                self._link_relations(c, new_id, scope, kind, content, meta or {}, source, now)
                _graph.link(c, new_id, content, scope, kind, meta or {}, now, replaced, active, active_params)
                if not key and not replaced:
                    self._link_correction(c, new_id, content, scope, active, active_params)
        status = "created" if not replaced else ("refined" if refined else "superseded")
        return RememberResult(new_id, status, replaced, redacted, correction)

    def _claim_correction(self, c, content, scope, kind, active, active_params):
        q = T.fts_query(content)
        recent = c.execute(
            f"SELECT m.rowid, m.* FROM memories m WHERE scope=? AND kind=? AND {active} "
            f"ORDER BY m.created_at DESC, m.rowid LIMIT 17", [scope, kind, *active_params]).fetchall()
        # A literal ASCII token in an ASCII field is a witness for the Porter
        # query (both sides stem identically). Check all other rows with FTS5.
        literal = {word for word in (T.tokens(content) or T.tokens(content, keep_stopwords=True))
                   if word.isascii() and word.isalnum()}
        rows = []
        if q and any(a["created_at"] == b["created_at"] for a, b in zip(recent, recent[1:])):
            rows = self._legacy_write_rows(c, q, scope, kind, active, active_params, recent=True)
        elif q:
            for row in recent[:16]:
                field = row["content"]
                witness = literal and field.isascii() and "\0" not in field and any(
                    w in literal for w in _ASCII_WORDS.findall(field.lower()))
                if witness or c.execute("SELECT 1 FROM memories_fts WHERE rowid=? AND memories_fts MATCH ?",
                                        [row["rowid"], q]).fetchone():
                    rows.append(row)
                    if len(rows) == 10:
                        break
            if len(rows) < 10 and len(recent) > 16:
                # A sparse query may match older rows. A range seek avoids
                # testing every remaining row separately for that possibility.
                rows = self._rank_write_candidates(c, q, scope, kind, active, active_params, recent=True)
        if not rows:
            rows = c.execute(f"SELECT m.* FROM memories m WHERE scope=? AND kind=? AND {active} "
                             "ORDER BY m.created_at DESC, m.rowid LIMIT 10", [scope, kind, *active_params]).fetchall()
        if not rows:
            return None
        from . import claims
        matches = []
        for row in rows:
            if row["pinned"] and (row["key"] or "").startswith("block."):
                continue  # Only an explicit edit may replace a named block.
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
        rejected = {T._stem(t) for m in _REJECTS.finditer(content) for t in T.tokens(m.group(1))}
        moves = list(_MOVED_FROM.finditer(content))
        rejected |= {T._stem(t) for m in moves for t in T.tokens(m.group(1))}
        if not rejected:
            return []
        new_terms = T.term_set(content)
        from . import claims as _claims
        cue_free_new_terms = T.term_set(_claims._blank_spans(
            content, [m.span() for m in _claims.CUE.finditer(content)]
            + [m.span() for m in _CORRECTION_MARK.finditer(content)]))
        # "We moved the billing service from Fly to X": the subject is what precedes "from".
        verbs = {T._stem(t) for m in moves for t in T.tokens(m.group(0).split()[0])}
        subjects = [T.term_set(content[:m.start(1)]) - verbs - rejected for m in moves]
        rows = c.execute(
            f"SELECT m.* FROM memories m WHERE m.scope=? AND m.id<>? AND m.kind NOT IN ('episode', 'candidate') "
            f"AND {active} ORDER BY m.created_at DESC, m.rowid LIMIT 500", [scope, new_id, *active_params]).fetchall()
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
            new_extra = cue_free_new_terms - terms - rejected
            old_extra = terms - new_terms - rejected
            if len(new_extra) >= 2 and len(old_extra) >= 2:
                continue  # the correction carries a second subject ("Bob ... Helix, not Vim")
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

    @staticmethod
    def _term_mask(terms):
        mask = 0
        for term in terms:
            mask |= 1 << (hash(term) % 512)
        return mask

    def _possible_duplicate(self, c, scope, kind, terms):
        """Reject only if every active row provably fails both overlap thresholds.

        Each occupied old bucket absent from the new mask proves at least one
        missing old term. Collisions can only make this upper bound looser.
        Both Jaccard and (for a refinement) containment are <= intersection / old size.
        Expired rows are harmless extra witnesses. Nested transactions may include
        rolled-back row versions, so only inspect/cache the pre-write snapshot.
        """
        threshold = min(self.w.dup_jaccard, self.w.refine_containment)
        if self._tx_depth != 1 or not self._have_changes or not threshold > 0:
            return True
        head = self._change_head()
        if head is None:
            return True
        key = (scope, kind)
        cached = self._write_masks.get(key)
        changed = self._changed_ids(cached[0], head) if cached else None
        if cached and changed is None:
            self._invalidate_change_caches()
        masks = cached[1] if changed is not None else {}
        if changed is None or changed:
            predicate = "scope=? AND kind=? AND superseded_by IS NULL AND deleted_at IS NULL"
            params = [scope, kind]
            if changed is not None:
                for rid in changed:
                    masks.pop(rid, None)
                predicate += " AND rowid IN (SELECT value FROM json_each(?))"
                params.append(json.dumps(list(changed)))
            for rid, content in c.execute(f"SELECT rowid, content FROM memories WHERE {predicate}", params):
                old = T.term_set(content)
                if old:
                    masks[rid] = (len(old), self._term_mask(old))
        self._write_masks[key] = head, masks
        self._write_masks.move_to_end(key)
        while len(self._write_masks) > 64:
            self._write_masks.popitem(last=False)
        absent = ~self._term_mask(terms)
        return any((n - (mask & absent).bit_count()) / n >= threshold for n, mask in masks.values())

    @staticmethod
    def _legacy_write_rows(c, query, scope, kind, active, active_params, *, recent):
        # Preserve insertion order for equal dates and SQLite's native order for BM25 ties.
        order = "m.created_at DESC, m.rowid LIMIT 10" if recent else "bm25(memories_fts) LIMIT 5"
        return c.execute(f"SELECT m.* FROM memories_fts f JOIN memories m ON m.rowid=f.rowid "
                         f"WHERE memories_fts MATCH ? AND m.scope=? AND m.kind=? AND {active} "
                         f"ORDER BY {order}", [query, scope, kind, *active_params]).fetchall()

    def _rank_write_candidates(self, c, query, scope, kind, active, active_params, *, recent=False, terms=None):
        """Exact top-k by recency or native global BM25 among active scoped competitors.

        Rows below the kth in their own rowid run cannot be in the overall
        top k. The extra runner-up detects a tie across the cutoff.
        """
        scope_params = [scope, kind, *active_params]
        visible = f"m.scope=? AND m.kind=? AND {active}"
        # Only a complete global FTS result can bound the search. The 33rd
        # hit (even if hidden) means we must use the normal scoped path.
        probe = c.execute("SELECT rowid FROM memories_fts WHERE memories_fts MATCH ? LIMIT 33",
                          [query]).fetchall()
        if not probe:
            return []
        if len(probe) < 33:
            ids = [row[0] for row in probe]
            runs = [(min(ids), max(ids))]
        else:
            if terms is not None and not self._possible_duplicate(c, scope, kind, terms):
                return []
            rowids = c.execute(f"SELECT m.rowid FROM memories m WHERE {visible} ORDER BY m.rowid", scope_params)
            runs = _rowid_runs(rid for rid, in rowids)
        rank = "-m.created_at" if recent else "bm25(memories_fts)"
        limit = 10 if recent else 5
        sql = (f"SELECT m.*, m.rowid, {rank} AS write_rank FROM memories_fts f "
               f"CROSS JOIN memories m ON m.rowid=f.rowid WHERE memories_fts MATCH ? "
               f"AND f.rowid BETWEEN ? AND ? AND {visible} ORDER BY write_rank, m.rowid LIMIT {limit + 1}")
        hits = (r for lo, hi in runs for r in c.execute(sql, [query, lo, hi, *scope_params]))
        top = heapq.nsmallest(limit + 1, hits, key=lambda r: (r["write_rank"], r["rowid"]))
        if any(a["write_rank"] == b["write_rank"] for a, b in zip(top, top[1:])):
            return MemoryStore._legacy_write_rows(c, query, scope, kind, active, active_params, recent=recent)
        return top[:limit]

    def _near_duplicate(self, c, content, scope, kind, active, active_params):
        q = T.fts_query(content)
        if not q:
            return None
        new_seq = T.term_seq(content)
        new_terms = set(new_seq)
        rows = self._rank_write_candidates(c, q, scope, kind, active, active_params, terms=new_terms)
        modifiers = T.claim_modifiers(content)
        numbers = T.numbered_terms(new_terms)
        for row in rows:
            if row["pinned"] and (row["key"] or "").startswith("block."):
                continue
            if not modifiers.compatible_with(T.claim_modifiers(row["content"])):
                continue
            old_seq = T.term_seq(row["content"])
            if not T.same_order(new_seq, old_seq):
                continue
            old_terms = set(old_seq)
            old_numbers = T.numbered_terms(old_terms)
            if not old_numbers <= numbers:
                continue  # a refinement can add a number, never silently change or remove one
            if old_numbers == numbers and T.jaccard(new_terms, old_terms) >= self.w.dup_jaccard:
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
        if old is None or old.retired:
            raise KeyError(f"no active memory {memory_id!r}")
        kind = changes.get("kind", old.kind)
        old_lesson = _lessons.fields(old.kind, old.meta)
        new_meta = {**old.meta, **changes.get("meta", {})}
        if (old.key or "").startswith("block.") and new_meta.get("max_chars") != old.meta.get("max_chars"):
            raise ValueError("use set_block to change max_chars and create a new version")
        effective_kind = _lessons.lesson_kind(kind, new_meta)
        if "lesson" in changes.get("meta", {}):
            changes["meta"] = _lessons.normalize_meta(effective_kind, changes["meta"])
        lesson = _lessons.fields(kind, new_meta)
        if old_lesson and effective_kind != "lesson":
            raise ValueError("lesson fields require kind lesson")
        old_summary = _lessons.summary(old.content, old.kind, old.meta)
        if lesson == old_lesson and (content is None or content.strip() == old_summary):
            if "expires_at" in changes and changes["expires_at"] is not None \
                    and not math.isfinite(float(changes["expires_at"])):
                raise ValueError("expires_at must be a finite number")
            if any(k in changes for k in ("tags", "meta", "source")):
                _, tags, meta, source, _ = _secrets.redact_fields(
                    tags=changes.get("tags"), meta=changes.get("meta"), source=changes.get("source"))
                if "tags" in changes:
                    changes = {**changes, "tags": tags}
                if "meta" in changes:
                    changes = {**changes, "meta": meta}
                if "source" in changes:
                    changes = {**changes, "source": source}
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
                        tag_str = _tag_text(changes["tags"])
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
        content = old_summary if content is None else content
        meta = {**carry_outcomes({k: v for k, v in old.meta.items()
                                 if not ("origin" in changes.get("meta", {}) and k in _WRITE_PROVENANCE)},
                                old_summary, content),
                **changes.get("meta", {})}
        tags = changes.get("tags", old.tags)
        importance = changes.get("importance", old.importance)
        expires = changes.get("expires_at", old.expires_at)
        source = changes.get("source", old.source)
        review_only = _prov.requires_review(old.meta, old.source)
        if review_only:
            meta.update({k: old.meta[k] for k in ("profile", "local_review", "promoted_by") if k in old.meta})
            pending = _prov.pending_review({"kind": kind, "meta": meta, "tags": tags, "importance": importance,
                                           "expires_at": expires}, local=True)
            kind, meta, tags = pending["kind"], pending["meta"], pending["tags"]
            importance, expires = pending["importance"], pending["expires_at"]
            if "expires_at" not in changes and expires is not None and expires <= self.clock():
                expires = self.clock() + _prov.DEFAULT_CANDIDATE_TTL_DAYS * DAY
        if old.source == _capture.NATIVE:
            if source == _capture.NATIVE:
                source = None
            meta.pop("capture_id", None)
            meta.pop("message_id", None)
            meta.pop("native_digest", None)
        res = self.remember(
            content,
            scope=old.scope,
            kind=kind,
            key=old.key,
            tags=tags,
            importance=importance,
            pinned=changes.get("pinned", old.pinned),
            source=source,
            meta=meta,
            replaces=memory_id,
            _expires_at=expires,
            _expires_specified=True,
            scrub_secrets=scrub_secrets,
            embedding_owner=None if review_only else embedding_owner,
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
            if n:
                self._invalidate_episode_successors(c, [old_id])
        return bool(n)

    def evaluate_lesson(self, memory_id: str, *, observed: str, exception_present: bool | None = None,
                        allowed: Callable[[str], bool] | None = None) -> dict[str, Any]:
        mem = self.get(memory_id)
        if mem is None or (allowed is not None and not allowed(mem.scope)):
            raise KeyError(f"no lesson {memory_id!r}")
        if mem.deleted_at is not None:
            return {"status": "revoked"}
        if mem.kind != "lesson" or mem.superseded_by or (mem.expires_at is not None and mem.expires_at <= self.clock()):
            return {"status": "not_applicable", "reason": "lesson is not active"}
        if not _prov.injectable(mem.kind, mem.content, mem.meta, mem.source)[0]:
            return {"status": "not_applicable", "reason": "lesson is not eligible for use"}
        return _lessons.decision(_lessons.fields(mem.kind, mem.meta), observed, exception_present)

    def revoke_lesson(self, memory_id: str, *, expected_revision: str | None = None,
                      allowed: Callable[[str], bool] | None = None) -> dict[str, Any]:
        with self._write():
            mem = self.get(memory_id)
            if mem is None or _lessons.lesson_kind(mem.kind, mem.meta) != "lesson":
                raise KeyError(f"no lesson {memory_id!r}")
            if allowed is not None and not allowed(mem.scope):
                raise PermissionError("lesson is outside this client's write grants")
            if mem.deleted_at is None:
                self.forget(memory_id, expected_revision=expected_revision)
        return {"status": "revoked"}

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
        with self._write() as c:
            if memory_id:
                _check_revision(c, memory_id, expected_revision)
            if not hard:
                turns = c.execute(f"SELECT id FROM memories WHERE {where} AND deleted_at IS NULL AND kind='episode'",
                                  params).fetchall()
                self._invalidate_episode_successors(c, (row[0] for row in turns))
                return c.execute(
                    f"UPDATE memories SET deleted_at=?, updated_at=max(?, updated_at + 0.001)"
                    f" WHERE {where} AND deleted_at IS NULL",
                    [(now := self.clock()), now, *params]).rowcount
            targets = c.execute(f"SELECT id, scope, json_extract(meta,'$.capture_id') AS capture_id "
                                f"FROM memories WHERE {where}", params).fetchall()
            if not targets:
                return 0
            # An immutable source ID cannot have a subsequent independent version. Cover
            # the entire finite timestamp range of this scope on backup restore and sync.
            cuts = {r["id"]: {r["scope"]: sys.float_info.max} for r in targets if r["capture_id"] == r["id"]}
            n = self._hard_delete(c, [r["id"] for r in targets], allowed=allowed, scope_cutoffs=cuts)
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
        from .branches import purge_forgotten

        self._invalidate_episode_successors(c, doomed)
        purge_forgotten(c, doomed)
        scopes = {i: scope for i in doomed} if scope and not cascade else None
        self._add_tombstones(c, doomed, at=at, scopes=scopes, versions=versions, claims=claims,
                             revisions=revisions, scope_cutoffs=scope_cutoffs, rev_bounds=rev_bounds)
        n = 0
        for i in range(0, len(doomed), 500):
            chunk = doomed[i:i + 500]
            marks = ",".join("?" * len(chunk))
            # Older databases lack a cascading foreign key on relations. Both
            # endpoints can contain words copied from the forgotten text.
            c.execute(f"DELETE FROM relations WHERE evidence_id IN ({marks})", chunk)
            n += c.execute(f"DELETE FROM memories WHERE id IN ({marks})", chunk).rowcount
        if doomed and c.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='conflict_dismissals'").fetchone():
            c.execute("DELETE FROM conflict_dismissals WHERE a NOT IN (SELECT id FROM memories)"
                      " OR b NOT IN (SELECT id FROM memories)")
        c.execute("DELETE FROM entities WHERE NOT EXISTS (SELECT 1 FROM memory_entities me WHERE me.entity_key=entities.key)")
        self._term_cache.clear()  # forgotten words do not stay behind in memory
        T.porter_stem.cache_clear()
        self._index_terms.clear()
        self._checked_offers.clear()
        self._stats_cache.clear()
        self._scope_index_cache.clear()
        self._shared_docs.clear()
        self._write_masks.clear()
        self._vector_index_cache.clear()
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
                    mem = Memory.from_row(r)
                    portable = _prov.portable_record(mem.to_dict())
                    if _prov.requires_review(mem.meta, mem.source):
                        self._save_review_marks(c, [(mid, mem.scope)])
                    for lrev in {mem.revision, Memory(**portable).revision}:
                        named.setdefault(mid, set()).add(lrev)
                        if r["updated_at"] is not None:
                            bounds = in_rbounds.setdefault(mid, {})
                            bounds[lrev] = max(bounds.get(lrev, float(r["updated_at"])), float(r["updated_at"]))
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

    def vault_claim_tombstones(self, vault_root: str, contents: Iterable[str], *,
                               allowed: Callable[[str], bool] | None = None) -> list[str]:
        """Ids of hard-deleted vault imports whose text (from this vault) equals one of ``contents``."""
        hashes = sorted({self.vault_claim_hash(vault_root, t) for t in contents})
        with self._lock:
            self._ensure_fresh()
            c = self._conn
            if not hashes or not c.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tombstones'").fetchone() \
                    or "claim_hash" not in self._tombstone_cols(c):
                return []
            ids = [r[0] for r in c.execute(
                f"SELECT id FROM tombstones WHERE claim_hash IN ({','.join('?' * len(hashes))}) ORDER BY id", hashes)]
            if allowed is None:
                return ids
            rules = self._tombstone_rules(c, ids)
            return [mid for mid in ids if any(allowed(s) for s in _tomb_scopes(rules[mid][1]))]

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
            if out and c.execute("SELECT 1 FROM sqlite_master WHERE name='hermes_source_keys'").fetchone():
                by_id = {t["id"]: t for t in out}
                for mid, key in c.execute(
                        "SELECT h.memory_id, h.key FROM hermes_source_keys h JOIN tombstones t ON t.id=h.memory_id "
                        "ORDER BY h.key"):
                    if mid in by_id:
                        by_id[mid].setdefault("hermes_source_keys", []).append(key)
        for t in out:
            if t.get("revisions") is not None:
                t["revisions"] = sorted(_revision_set(t["revisions"]))
            if "scope_cutoffs" in t and t["scope_cutoffs"] is not None:
                t["scope_cutoffs"] = _parse_scope_cutoffs(t["scope_cutoffs"])
            if "rev_bounds" in t and t["rev_bounds"] is not None:
                t["rev_bounds"] = _parse_rev_bounds(t["rev_bounds"])
        return out

    def is_tombstoned(self, memory_id: str, *, allowed: Callable[[str], bool] | None = None) -> bool:
        with self._lock:
            self._ensure_fresh()
            if allowed is not None:
                rule = self._tombstone_rules(self._conn, [memory_id]).get(memory_id)
                if rule is None or not any(allowed(s) for s in _tomb_scopes(rule[1])):
                    return False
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

    def resolve_uri(self, ref: str, *, default_scope: str | None = None,
                    allowed: Callable[[str], bool] | None = None) -> Memory | None:
        """Resolve a memory id or ``memory://<scope>/<key>`` URI to its active memory."""
        raw = (ref or "").strip()
        if not raw:
            return None

        def readable(m: Memory | None) -> Memory | None:
            if m is None or m.deleted_at is not None or (allowed is not None and not allowed(m.scope)):
                return None
            if m.source != _capture.NATIVE:
                return m
            if not self.native_dialogue:
                return None
            active, params = self._active_sql()
            resolved = self.native_dialogue.read(f"m.id=? AND {active}", [m.id, *params], limit=1)
            return next(iter(resolved), None)

        if not raw.startswith("memory://") or raw.startswith("memory://id/"):
            return readable(self.get(raw.removeprefix("memory://id/")))
        path = raw[len("memory://"):].strip("/")
        if not path:
            return None
        active, aparams = self._active_sql("m")
        parts = path.split("/")
        # Walk right-to-left (longest scope first) using indexed (scope, key) lookups so an
        # out-of-scope row with an ambiguous split can never shadow an allowed row.
        for i in range(len(parts) - 1, 0, -1):
            sc = "/".join(parts[:i])
            key = "/".join(parts[i:])
            if allowed is not None and not allowed(sc):
                continue
            rows = self._q(
                f"SELECT * FROM memories m WHERE m.scope=? AND m.key=? AND {active} ORDER BY m.updated_at DESC LIMIT 1",
                [sc, key, *aparams],
            )
            if rows:
                return readable(Memory.from_row(rows[0]))
        if len(parts) == 1 and default_scope:
            sc = default_scope.strip("/") or "global"
            if allowed is None or allowed(sc):
                rows = self._q(
                    f"SELECT * FROM memories m WHERE m.scope=? AND m.key=? AND {active} ORDER BY m.updated_at DESC LIMIT 1",
                    [sc, path, *aparams],
                )
                if rows:
                    return readable(Memory.from_row(rows[0]))
        return None

    def timeline(self, memory_id: str, *, before: int = 3, after: int = 3,
                 allowed: Callable[[str], bool] | None = None) -> list[Memory]:
        """Chronological window of active memories around ``memory_id`` in the same scope."""
        def neighbors(c, anchor: Memory, count: int, *, earlier: bool) -> list[Memory]:
            count = max(0, min(50, int(count)))
            if not count:
                return []
            op, order = ("<", "DESC") if earlier else (">", "ASC")
            active, params = self._active_sql()
            if not self.native_dialogue or self.native_dialogue.scope != anchor.scope:
                active += " AND m.source IS NOT ?"
                params.append(_capture.NATIVE)
            rows = c.execute(
                f"SELECT m.* FROM memories m WHERE m.scope=? AND {active}"
                f" AND (m.created_at, m.id) {op} (?, ?)"
                f" ORDER BY m.created_at {order}, m.id {order}",
                [anchor.scope, *params, anchor.created_at, anchor.id],
            )
            result = []
            # Continue past references whose original was withdrawn from Hermes.
            while len(result) < count and (batch := rows.fetchmany(count)):
                refs = [r["id"] for r in batch if r["source"] == _capture.NATIVE]
                resolved = {}
                if refs and self.native_dialogue:
                    ids = f"m.id IN ({','.join('?' * len(refs))})"
                    resolved = {m.id: m for m in self.native_dialogue.read(ids, refs, limit=len(refs))}
                for row in batch:
                    if row["source"] != _capture.NATIVE:
                        result.append(Memory.from_row(row))
                    elif row["id"] in resolved:
                        result.append(resolved[row["id"]])
            return result[:count]

        with self._snapshot() as c:
            anchor = self.resolve_uri(memory_id, allowed=allowed)
            if anchor is None:
                return []
            previous = neighbors(c, anchor, before, earlier=True)
            following = neighbors(c, anchor, after, earlier=False)
            return [*reversed(previous), anchor, *following]

    # ------------------------------------------------------------ core blocks
    def get_block(self, name: str, *, scope: str = "user",
                  allowed: Callable[[str], bool] | None = None) -> dict[str, Any] | None:
        """Look up a block in one exact scope. Parent blocks are never inherited by name."""
        from . import blocks
        return blocks.get(self, name, scope, allowed)

    def list_blocks(self, scope: str | Sequence[str] | None = None, *, inherit: bool = True,
                    allowed: Callable[[str], bool] | None = None) -> list[dict[str, Any]]:
        """Named pinned blocks with live character and token usage."""
        from . import blocks
        return blocks.listing(self, scope, inherit, allowed)

    def set_block(self, name: str, content: str, *, scope: str = "user", max_chars: int | None = None,
                  append: bool = False, source: str | None = None, meta: dict[str, Any] | None = None,
                  expected_revision: str | None = None, expect_new: bool = False,
                  allowed: Callable[[str], bool] | None = None) -> dict[str, Any]:
        """Create, replace or append. Keep the previous budget unless a new one is supplied.

        Use expect_new to reserve a free name, or supply the revision returned by get_block.
        Even an unconditional append refuses to overwrite another edit made while embedding.
        """
        from . import blocks
        return blocks.save(self, name, content, scope=scope, max_chars=max_chars, append=append, source=source,
                           meta=meta, allowed=allowed, expected_revision=expected_revision, expect_new=expect_new)

    def delete_block(self, name: str, *, scope: str = "user", hard: bool = True,
                     allowed: Callable[[str], bool] | None = None, expected_revision: str | None = None) -> int:
        """Delete the named block and, for hard deletes, its earlier versions in this scope."""
        from . import blocks
        return blocks.delete(self, name, scope, hard, allowed, expected_revision)

    def predecessors(self, memory_id: str, *, scope: str | None = None, limit: int = 20, offset: int = 0,
                     allowed: Callable[[str], bool] | None = None) -> tuple[list[Memory], int]:
        """One page and total of the nondeleted records this version directly replaced in its scope."""
        from . import predecessors

        return predecessors.page(self, memory_id, scope=scope, allowed=allowed, limit=limit, offset=offset)

    def _earlier_versions(self, mid: str, allowed, *, limit: int | None = None) -> list[Memory]:
        """Walk one path back, stopping at the first unreadable predecessor."""
        seen = {mid}
        earlier = []
        while limit is None or len(earlier) < limit:
            rows = self._q("SELECT * FROM memories WHERE superseded_by=? ORDER BY created_at DESC LIMIT 1", [mid])
            if not rows or rows[0]["id"] in seen or (allowed is not None and not allowed(rows[0]["scope"])):
                break
            mid = rows[0]["id"]
            seen.add(mid)
            earlier.append(Memory.from_row(rows[0]))
        earlier.reverse()
        return earlier

    def _key_history_batches(self, scope: str, key: str) -> tuple[int, Iterator[list[Memory]]]:
        """Read one authorized key within the caller's snapshot, including retained versions."""
        params = (scope, key)
        total = self._conn.execute("SELECT count(*) FROM memories WHERE scope=? AND key=?", params).fetchone()[0]

        def batches():
            # Keep SQLite's sort bounded for long histories. Break ties in the same
            # rowid order as the scope/key index used by history().
            size = 96
            for offset in range(0, total, size):
                rows = self._conn.execute(
                    "SELECT * FROM memories WHERE scope=? AND key=? ORDER BY created_at, rowid LIMIT ? OFFSET ?",
                    (*params, size, offset))
                # Check decision support in smaller groups for large individual items.
                while batch := rows.fetchmany(16):
                    yield [Memory.from_row(row) for row in batch]

        return total, batches()

    def history(self, memory_id: str | None = None, *, scope: str | None = None, key: str | None = None,
                allowed: Callable[[str], bool] | None = None, window: int | None = None) -> list[Memory]:
        """One path through a fact's versions, or every version of a scope and key, oldest first.

        With an ID, ``window`` limits how many links to follow on each side of the ID.
        Use ``predecessors`` to follow each branch after a merge.
        ``allowed`` (a scope predicate) stops the walk at a version the caller may not read, so a
        chain that crosses into another profile's scope is never followed."""
        if window is not None and (type(window) is not int or window < 0 or (scope and key)):
            raise ValueError("window requires a memory ID and a nonnegative integer")
        ok = (lambda m: m is not None) if allowed is None else (lambda m: m is not None and allowed(m.scope))
        if scope and key:
            rows = self._q("SELECT * FROM memories WHERE scope=? AND key=? ORDER BY created_at", [scope.strip("/"), key])
            return [m for m in map(Memory.from_row, rows) if ok(m)]
        if not memory_id:
            raise ValueError("history needs an id, or scope and key")
        with self._snapshot():
            cur = self.get(memory_id)
            if not ok(cur):
                return []
            chain = self._earlier_versions(cur.id, allowed, limit=window)
            chain.append(cur)
            seen = {m.id for m in chain}
            stop = len(chain) + window if window is not None else None
            while cur.superseded_by and cur.superseded_by not in seen:
                if stop is not None and len(chain) >= stop:
                    break
                cur = self.get(cur.superseded_by)
                if not ok(cur):
                    break
                seen.add(cur.id)
                chain.append(cur)
            return chain

    def user_fallback_keys(self, scopes: Sequence[str], profile_user_scope: str | None) -> tuple[str, ...]:
        """Hide shared keys only if both the shared and exact profile scopes are readable."""
        if profile_user_scope and profile_user_scope != "user" and profile_user_scope in scopes and "user" in scopes:
            return self.shared_user_overrides(profile_user_scope)
        return ()

    def shared_user_overrides(self, profile_user_scope: str) -> tuple[str, ...]:
        """Shared keys with an active, injectable counterpart in this exact profile user scope."""
        active, params = self._active_sql("m")
        # A few shared defaults can sit alongside an entire profile's history.
        # Seek those keys directly, but avoid building a large IN list when
        # the shared side is large. The probe only chooses a plan, so a
        # concurrent write cannot change which keys the final query checks.
        if self._q("SELECT 1 FROM memories WHERE scope='user' AND key IS NOT NULL LIMIT 1 OFFSET 128"):
            shared = "EXISTS (SELECT 1 FROM memories shared WHERE shared.scope='user' AND shared.key=m.key)"
        else:
            shared = "m.key IN (SELECT key FROM memories WHERE scope='user' AND key IS NOT NULL)"
        rows = self._q(
            "SELECT m.key, m.kind, m.content, m.meta, m.source FROM memories m"
            " WHERE m.scope = ? AND m.kind NOT IN ('episode', 'candidate') AND m.key != ''"
            f" AND {active} AND {shared}",
            [profile_user_scope, *params],
        )
        return tuple(sorted({r["key"] for r in rows
                             if _prov.injectable(r["kind"], r["content"], json.loads(r["meta"] or "{}"), r["source"])[0]}))

    @staticmethod
    def _shared_user_fallback_sql(shadowed_user_keys: Sequence[str]) -> tuple[str, list[str]]:
        if shadowed_user_keys:
            return ("(m.scope != 'user' OR m.key IS NULL OR m.key NOT IN (SELECT value FROM json_each(?)))",
                    [json.dumps(shadowed_user_keys)])
        return "1", []

    def _scope_filter(self, scope: str | Sequence[str] | None, inherit: bool, *,
                      shadowed_user_keys: Sequence[str] = ()) -> tuple[str, list[str]]:
        if scope is None:
            return "1", []
        scopes = [scope] if isinstance(scope, str) else list(scope)
        allowed: list[str] = []
        for s in scopes:
            allowed += scope_chain(s) if inherit else [s.strip("/") or "global"]
        allowed = list(dict.fromkeys(allowed))
        sql = f"m.scope IN ({','.join('?' * len(allowed))})"
        if shadowed_user_keys and "user" in allowed:
            fallback, params = self._shared_user_fallback_sql(shadowed_user_keys)
            return f"{sql} AND {fallback}", [*allowed, *params]
        return sql, allowed

    def _recall_window(self, as_of: float | None, since: float | None, until: float | None) -> tuple[str, list[Any]]:
        where, params = self._active_sql("m", as_of)
        for field, bound, op in (("since", since, ">="), ("until", until, "<")):
            if bound is None:
                continue
            if isinstance(bound, bool) or not math.isfinite(bound):
                raise ValueError(f"{field} must be a finite Unix timestamp")
            where += f" AND m.created_at {op} ?"
            params.append(bound)
        if since is not None and until is not None and since >= until:
            raise ValueError("since must be earlier than until")
        return where, params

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
        since: float | None = None,
        until: float | None = None,
        touch: bool = True,
        explain: bool = False,
        lexical_only: bool = False,
        expand_entities: bool = True,
        rest: list[Memory] | None = None,
        shadowed_user_keys: Sequence[str] = (),
        defer_budget: bool = False,
    ) -> list[Memory]:
        """Hybrid retrieval: BM25 (Porter) + trigram fuzzy + optional vectors, fused by per-channel normalized scores,
        then re-weighted by recency, importance, reinforcement and pinning.

        ``scope='project/x'`` also searches parents ('project', 'global') unless ``inherit=False``.
        ``budget_tokens`` packs the best memories that fit, instead of a fixed ``k``.
        ``as_of`` (unix time) answers "what did I believe then?" including superseded versions.
        ``since`` (inclusive) and ``until`` (exclusive) filter by the version's creation time
        in Unix seconds. With a time range and no query, the newest records come first.
        ``expand_entities=False`` disables one-hop entity expansion.
        ``rest`` (a list) receives the ranked matches that were not returned, best first, from the
        same ranking pass, so a caller can say what else matched without searching twice.
        ``defer_budget`` lets a renderer with a token budget receive the ordered candidates
        before packing. The renderer then selects and credits the rows it displays.
        ``shadowed_user_keys`` hides shared ``user`` rows with a profile counterpart during prefetch.
        """
        w = self.w
        active, aparams = self._recall_window(as_of, since, until)
        scope_sql, sparams = self._scope_filter(scope, inherit,
                                               shadowed_user_keys=shadowed_user_keys if as_of is None else ())
        extra, eparams = "", []
        if kinds:
            extra += f" AND m.kind IN ({','.join('?' * len(kinds))})"
            eparams += list(kinds)
        if exclude_kinds:
            extra += f" AND m.kind NOT IN ({','.join('?' * len(exclude_kinds))})"
            eparams += list(exclude_kinds)
        # Edited tags retain their spelling. SQLite's built-in lower only handles ASCII.
        for tag in tags or ():
            extra += " AND instr(' ' || teresis_lower(m.tags) || ' ', ?) > 0"
            eparams.append(f" {_tag_name(tag).lower()} ")
        base_where = f"{active} AND {scope_sql}{extra}"
        base_params = [*aparams, *sparams, *eparams]
        n = max(w.candidates, k * 3)

        query = (query or "").strip()
        unpacked = defer_budget and budget_tokens is not None
        chronological = since is not None or until is not None
        browse_limit = max(k, 200 if budget_tokens else 0)
        if rest is not None:
            browse_limit = max(browse_limit, k * 3, 60)
        subs = T.sub_queries(query) if query and w.sub_query > 0 else []
        use_vectors = bool(query and not lexical_only and w.vector > 0 and self.embedder)
        deadline = time.monotonic() + w.vector_deadline_ms / 1000.0 if use_vectors else 0.0
        future = self._submit_vector_query([query, *subs]) if use_vectors and w.vector_deadline_ms > 0 else None
        # A pointer is never itself evidence. Resolve through the bound profile only, with
        # the same time, scope, kind and tag predicates as the ordinary search.
        native = []
        if self.native_dialogue and (not kinds or "episode" in kinds) and "episode" not in (exclude_kinds or ()):
            native = self.native_dialogue.read(base_where, base_params, query, limit=n if query else browse_limit,
                                               chronological=chronological)
        stored_where = f"{base_where} AND m.source IS NOT ?"
        stored_params = [*base_params, _capture.NATIVE]
        if not query:
            # A profile fallback includes extra parameters and needs the full predicate.
            if scope is not None and (as_of is None or chronological) and not shadowed_user_keys:
                scopes, where = sparams, active + extra + " AND m.source IS NOT ?"
                params = [*aparams, *eparams, _capture.NATIVE]
            else:
                scopes, where, params = None, stored_where, stored_params
            if as_of is not None:
                # Match ix_mem_history without changing plans for live or keyed reads.
                where += " AND m.created_at IS NOT NULL"
            discover = scope is None and as_of is None and not chronological and not extra and not touch
            return self._browse(where, params, k, budget_tokens, touch and as_of is None, rest, native,
                                discover=discover and 0 < browse_limit <= 200,
                                limit=browse_limit, scopes=scopes, chronological=chronological, unpacked=unpacked)

        now = self._read_time() if as_of is None else as_of
        tw = _temporal.parse_time_window(query, now) if w.temporal > 0 else None
        # A correction between ranking passes must not put both versions in the results.
        with self._snapshot() if subs else nullcontext():
            scored = self._rank_once(query, stored_where, stored_params, n, now, tw, explain, filtered=bool(extra))
            if subs and scored:
                by_id = {m.id: m for m in scored}
                top_full = scored[0].score or 1.0
                sub_n = max(30, k * 2)
                for sq in subs:
                    smems = self._rank_once(sq, stored_where, stored_params, sub_n, now, tw, explain, filtered=bool(extra))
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

        rerank = not lexical_only and self.reranker and w.rerank > 0
        if rerank and not use_vectors and len(scored) > 1:
            scored = self._rerank(query, scored, explain)

        if expand_entities and w.entity_hop > 0 and scored:
            # Keep the fanout probe and the links it bounds in the same snapshot.
            with self._snapshot():
                scored = self._expand_entities(scored, stored_where, stored_params, k, now, explain)

        if native:
            scored = sorted([*scored, *native], key=lambda m: (m.score or 0, m.created_at, m.id), reverse=True)
        if w.neighbor > 0 and scored:
            scored = self._expand_neighbors(scored, base_where, base_params, k, explain)
        if future is not None:
            try:
                vectors = future.result(timeout=max(0.0, deadline - time.monotonic()))
                if vectors is not None and any(map(_embed.has_vector, vectors)) and time.monotonic() < deadline:
                    with self._snapshot():
                        lexical = self._demote_corrected([copy(m) for m in scored])
                        fused = self._hybrid_pool(lexical, vectors[0], stored_where, stored_params, k, deadline, explain,
                                                  adaptive=self.adaptive_retrieval and as_of is None,
                                                  sub_vectors=list(zip(subs, vectors[1:])))
                        if (self.consolidated_retrieval and self._local_ranking and expand_entities and as_of is None
                                and time.monotonic() < deadline and any(getattr(m, "_dense_hit", False) for m in fused)):
                            fused = _consolidation.expand(self, fused, stored_where, stored_params, explain)
                    if fused and time.monotonic() < deadline:
                        scored = fused
            except TimeoutError:
                pass
            except Exception as exc:
                log.warning("vector channel unavailable: %s", exc)
        if rerank and use_vectors and len(scored) > 1:
            scored = self._rerank(query, scored, explain)
        if w.graph > 0 and scored:
            scored = self._propagate(scored, stored_where, stored_params, explain)
        if w.revision > 0 and scored:
            scored = self._revise(scored, now, explain, stored_where, stored_params)
        scored = self._demote_corrected(scored)
        if w.mmr > 0:
            # Packing, rest and orphaned replies can all consume later picks.
            prefix = (k > 0 and not budget_tokens and not unpacked and rest is None
                      and not (w.neighbor > 0 and any(getattr(m, "_context_of", None) for m in scored)))
            scored = self._mmr(scored, w.mmr, limit=k if prefix else None)
        if unpacked:
            return scored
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
        if rest is not None:
            ids = {m.id for m in out}
            rest.extend(m for m in scored if m.id not in ids)
        return out

    def propagate(self, scores: dict[str, float], *, scope: str | Sequence[str] | None = None,
                  inherit: bool = True, as_of: float | None = None) -> dict[str, float]:
        """Evidence propagation and belief revision over externally fused scores (e.g. lexical+dense).

        Returns ``scores`` re-scored by two-hop propagation (when ``weights.graph`` > 0) and revision;
        readable ids only are added. On error or a missed deadline the input comes back unchanged."""
        active, aparams = self._recall_window(as_of, None, None)
        scope_sql, sparams = self._scope_filter(scope, inherit)
        where, params = f"{active} AND {scope_sql} AND m.source IS NOT ?", [*aparams, *sparams, _capture.NATIVE]
        out = dict(scores)
        try:
            if self.w.graph > 0:
                out = self._graph_scores(out, where, params) or out
            if self.w.revision > 0 and _graph.has_edges(self._q):
                now = self._read_time() if as_of is None else as_of
                for mid, (d, *_rest) in _graph.doubts(self._q, list(out), now).items():
                    out[mid] = round(out[mid] * (1 - self.w.revision * d), 6)
        except sqlite3.Error as exc:
            log.debug("evidence graph skipped: %s", exc)
            return dict(scores)
        return out

    def _graph_scores(self, scores: dict[str, float], where: str, params: list[Any]) -> dict[str, float] | None:
        w = self.w
        start = time.perf_counter()
        out = _graph.propagate(self._q, scores, where, params, strength=w.graph, alpha=w.graph_alpha,
                               n_seeds=w.graph_seeds, gap_s=w.neighbor_gap_s, hub=w.graph_hub,
                               deadline=start + w.graph_ms / 1000)
        if out is None:
            return None
        return {**scores, **out}

    def _propagate(self, scored: list[Memory], where: str, params: list[Any], explain: bool) -> list[Memory]:
        """Two-hop evidence propagation from the top hits; unchanged on error or past ``graph_ms``."""
        by_id = {m.id: m for m in scored}
        try:
            new = self._graph_scores({m.id: m.score or 0.0 for m in scored}, where, params)
        except sqlite3.Error as exc:
            log.debug("evidence graph skipped: %s", exc)
            return scored
        if not new:
            return scored
        extra = sorted((mid for mid in new if mid not in by_id), key=lambda mid: -new[mid])[:max(self.w.candidates, 1)]
        for chunk in (extra[i:i + 400] for i in range(0, len(extra), 400)):
            for r in self._q(f"SELECT m.* FROM memories m WHERE m.id IN ({','.join('?' * len(chunk))})"
                             f" AND {where}", [*chunk, *params]):
                mem = Memory.from_row(r)
                mem.score = 0.0
                if explain:
                    mem.why = {}
                by_id[mem.id] = mem
                scored.append(mem)
        for mid, sc in new.items():
            mem = by_id.get(mid)
            if mem is not None and sc > (mem.score or 0.0):
                if explain:
                    mem.why = {**(mem.why or {}), "graph": round(sc - (mem.score or 0.0), 6)}
                mem.score = round(sc, 6)
        scored.sort(key=lambda m: m.score or 0, reverse=True)
        return scored

    def _current(self, mid: str, where: str, params: list[Any]) -> Memory | None:
        """The readable end of ``mid``'s supersession chain."""
        for _ in range(8):
            row = self._q("SELECT superseded_by FROM memories WHERE id=?", [mid])
            if not row or not row[0][0]:
                break
            mid = row[0][0]
        rows = self._q(f"SELECT m.* FROM memories m WHERE m.id=? AND {where}", [mid, *params])
        return Memory.from_row(rows[0]) if rows else None

    def _revise(self, scored: list[Memory], now: float, explain: bool, where: str = "",
                params: list[Any] | None = None) -> list[Memory]:
        """Belief revision: a hit resting on a superseded, corrected or retracted basis loses rank."""
        try:
            if not _graph.has_edges(self._q):
                return scored
            found = _graph.doubts(self._q, [m.id for m in scored[:200]], now)
        except sqlite3.Error as exc:
            log.debug("belief revision skipped: %s", exc)
            return scored
        if not found:
            return scored
        by_id = {m.id: m for m in scored}
        for m in list(scored):
            hit = found.get(m.id)
            if hit is None:
                continue
            d, basis, hops, by = hit
            if where and hops == 1 and by not in by_id and by != "retracted":
                current = self._current(by, where, params or [])
                if current is not None and current.id not in by_id:
                    current.score = round((m.score or 0.0) * 0.95, 6)  # what replaced the basis surfaces with it
                    if explain:
                        current.why = {"replaces_basis_of": m.id}
                    scored.append(current)
                    by_id[current.id] = current
                if current is not None:
                    by = current.id
            score = (m.score or 0.0) * (1 - self.w.revision * d)
            fix = by_id.get(by)
            if fix is not None and fix.id != m.id and hops == 1:
                score = min(score, (fix.score or 0.0) * 0.9)  # like a corrected hit: just below what replaced its basis
            m.score = round(score, 6)
            m._revised = {"basis": basis, "hops": hops, "by": by, "doubt": d}  # not stored
            if explain:  # only ids already among the readable hits; others may be outside the read grants
                m.why = {**(m.why or {}), "revised": {**m._revised, "basis": basis if basis in by_id else None,
                                                      "by": by if by in by_id or by == "retracted" else None}}
        scored.sort(key=lambda m: m.score or 0, reverse=True)
        return scored

    def _submit_vector_query(self, queries: list[str]) -> Future[list[list[float]]] | None:
        with self._lock:
            if self._vector_future is not None and not self._vector_future.done():
                return None
            if self._vector_executor is None:
                self._vector_executor = ThreadPoolExecutor(max_workers=1)
            embedder = self.embedder
            encode = getattr(embedder, "embed_query", embedder.embed)
            # Queries can contain pasted credentials. Only scrubbed text can go to the provider.
            redacted = [_secrets.redact_secrets(q)[0] for q in queries]
            self._vector_future = self._vector_executor.submit(copy_context().run, encode, redacted)
            return self._vector_future

    def _hybrid_pool(self, lexical: list[Memory], qvec: Sequence[float], where: str, params: list[Any],
                     k: int, deadline: float, explain: bool, *, adaptive: bool = False,
                     sub_vectors: Sequence[tuple[str, Sequence[float]]] = ()) -> list[Memory]:
        w = self.w
        model = self.embedder.name
        pool = max(1, w.hybrid_pool)
        measure_background = bool(lexical and not sub_vectors)
        hits, background = self._vector_hits(
            model, qvec, where, params, pool, deadline=deadline, measure_background=measure_background,
        ) if _embed.has_vector(qvec) else ([], 0.0)
        dense = {mid: max(0.0, sim) for mid, sim in hits if sim >= w.min_cosine}
        dense_clauses = {}
        for clause, vector in sub_vectors:
            if not _embed.has_vector(vector):
                continue
            if time.monotonic() >= deadline:
                raise TimeoutError
            clause_hits, _ = self._vector_hits(model, vector, where, params, pool, deadline=deadline)
            for mid, sim in clause_hits:
                score = max(0.0, sim) * w.sub_query
                if sim >= w.min_cosine and (mid not in dense or score > dense[mid]):
                    dense[mid], dense_clauses[mid] = score, clause
        if dense_clauses:
            dense = dict(sorted(dense.items(), key=lambda hit: hit[1], reverse=True)[:pool])
        if not dense:
            return []
        head = {m.id: copy(m) for m in lexical[:pool]}
        max_lex = max((m.score or 0.0 for m in head.values()), default=0.0) or 1.0
        max_dense = max(dense.values()) or 1.0
        # A shared cosine baseline is not evidence of relevance. Preserve dense-only
        # ordering and keep raw scores when the visible population has no contrast.
        floor = background if 0 < background < max_dense - 1e-6 else 0.0
        dense_range = max_dense - floor
        if floor and (lexical_only := list(head.keys() - dense.keys())):
            # The dense shortlist limits candidate generation, not evidence for
            # candidates already in the lexical shortlist.
            rows = self._q(
                "SELECT v.memory_id, v.vec FROM vectors v JOIN memories m ON m.id=v.memory_id "
                f"WHERE v.memory_id IN ({','.join('?' * len(lexical_only))}) "
                f"AND v.model=? AND length(v.vec)=? AND typeof(v.vec)='blob' AND {where}",
                [*lexical_only, model, len(qvec) * 4, *params],
            )
            for mid, sim in _embed.top_k(qvec, rows, len(lexical_only)):
                if sim > floor and sim >= w.min_cosine:
                    dense[mid] = sim
        missing = list(dense.keys() - head.keys())
        normalized_lex = {mid: (mem.score or 0.0) / max_lex for mid, mem in head.items()}
        for i in range(0, len(missing), 500):
            chunk = missing[i:i + 500]
            # Drive the join from the shortlist. Without ANALYZE, SQLite can otherwise
            # scan the entire scope through ix_mem_browse for a handful of IDs.
            rows = self._q(
                f"WITH shortlist(mid) AS (VALUES {','.join(['(?)'] * len(chunk))}) "
                f"SELECT m.* FROM shortlist CROSS JOIN memories m ON m.id=shortlist.mid WHERE {where}",
                [*chunk, *params],
            )
            head.update((r["id"], Memory.from_row(r)) for r in rows)
        if not dense.keys() & head.keys():
            return []
        # Lexical hits keep their tie order; dense-only ties keep the vector index's order.
        alpha = w.hybrid_dense_weight if normalized_lex else 1.0
        groups = ()
        adjustments = {}
        weight = 1.0
        if adaptive and normalized_lex and any(dense[mid] > 0 for mid in dense.keys() & head.keys()):
            groups = _retrieval_feedback.groups_for({
                "vector", *(ch for mid in normalized_lex for ch in getattr(head[mid], "_lexical_mix", {})),
            })
            if len(groups) > 1:
                adjustments = self.retrieval_multipliers()
                lexical_weights = {group: getattr(w, group) for group in groups if group != "vector"}
                weight = ((1 - alpha) * sum(v * adjustments.get(g, 1.0) for g, v in lexical_weights.items())
                          / sum(lexical_weights.values()) + alpha * adjustments.get("vector", 1.0))
        fused = [head[mid] for mid in dict.fromkeys([*normalized_lex, *dense]) if mid in head]
        for mem in fused:
            lex = normalized_lex.get(mem.id, 0.0)
            sem = max(0.0, dense.get(mem.id, 0.0) - floor) / dense_range
            mix = getattr(mem, "_lexical_mix", {})
            lex_multiplier = (sum(part * adjustments.get(group, 1.0) for group, part in mix.items())
                              if adjustments and mix else 1.0)
            mem.score = ((1 - alpha) * lex * lex_multiplier + alpha * sem * adjustments.get("vector", 1.0)) / weight
            if self.consolidated_retrieval and sem > 0:
                mem._dense_hit = True
            if explain:
                mem.why = {**(mem.why or {}), "hybrid": {"lexical": lex, "dense": sem}}
                if mem.id in dense:
                    mem.why["channels"] = {**mem.why.get("channels", {}), "vector": round(sem, 3)}
                if len(groups) > 1:
                    mem.why["adaptive_channels"] = groups
                if mem.id in dense_clauses:
                    mem.why["sub_query"] = dense_clauses[mem.id]
        fused.sort(key=lambda m: m.score or 0.0, reverse=True)
        if _embed.has_vector(qvec) and w.hybrid_neighbor_weight > 0:
            self._expand_hybrid_neighbors(fused, model, qvec, where, params, k, deadline, explain)
        # Keep the remaining lexical matches available for large k, packing and rest.
        seen = {m.id for m in fused}
        tail_scale = (fused[-1].score or 0.0) / max_lex
        for mem in lexical[pool:]:
            if mem.id not in seen:
                tail = copy(mem)
                tail.score = (tail.score or 0.0) * tail_scale
                fused.append(tail)
        return fused

    def _expand_hybrid_neighbors(self, fused: list[Memory], model: str, qvec: Sequence[float], where: str,
                                 params: list[Any], k: int, deadline: float, explain: bool) -> None:
        anchors = [(m, sid, m.score or 0.0) for m in fused[:min(20, max(k, 10))]
                   if m.kind == "episode" and (sid := _session_id(m.meta)) is not None]
        if not anchors:
            return
        q = _embed.unpack(_embed.pack(qvec))
        by_id = {m.id: m for m in fused}
        for anchor, sid, anchor_score in anchors:
            for op, direction in (("<", "DESC"), (">", "ASC")):
                if time.monotonic() >= deadline:
                    raise TimeoutError
                rows = self._q(
                    "SELECT m.*, v.vec AS hybrid_vec FROM memories m LEFT JOIN vectors v "
                    "ON v.memory_id=m.id AND v.model=? AND length(v.vec)=? AND typeof(v.vec)='blob' "
                    f"WHERE {_SESSION_SQL} AND (m.created_at, m.rowid) {op} "
                    f"(?, (SELECT rowid FROM memories WHERE id=?)) AND {where} "
                    f"ORDER BY m.created_at {direction}, m.rowid {direction} LIMIT 2",
                    [model, len(q) * 4, anchor.scope, sid, anchor.created_at, anchor.id, *params],
                )
                for dist, row in enumerate(rows, 1):
                    if row["hybrid_vec"] is None:
                        continue
                    sim = sum(a * b for a, b in zip(q, _embed.unpack(row["hybrid_vec"])))
                    if not math.isfinite(sim) or sim <= 0 or sim < self.w.min_cosine:
                        continue
                    boost = sim * anchor_score * (0.5 ** (dist - 1)) * self.w.hybrid_neighbor_weight
                    if boost <= 0:
                        continue
                    mid = row["id"]
                    if mid not in by_id:
                        mem = by_id[mid] = Memory.from_row(row)
                        fused.append(mem)
                    mem = by_id[mid]
                    mem.score = (mem.score or 0.0) + boost
                    if explain:
                        if mem.why is None:
                            mem.why = {}
                        mem.why.setdefault("hybrid", {}).setdefault("neighbors", {})[anchor.id] = boost
        fused.sort(key=lambda m: m.score or 0.0, reverse=True)

    @staticmethod
    def _demote_corrected(scored: list[Memory]) -> list[Memory]:
        """A statement whose correction is also a hit ranks just below that correction."""
        by_id = {m.id: m for m in scored}
        moved = False
        for m in scored:
            fix = next((by_id[mid] for mid in _corrections(m) if mid in by_id), None)
            if fix is not None and (m.score or 0) >= (fix.score or 0):
                score = fix.score or 0.0
                m.score = min(round(score * 0.9, 6), math.nextafter(score, -math.inf))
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
        explain: bool,
        *,
        filtered: bool,
    ) -> list[Memory]:
        w = self.w
        # Each channel yields {id: raw_score}; scores are normalized per channel (score / channel max)
        # and combined as a weighted mean, so a strong BM25 match is not flattened the way rank-only
        # fusion (RRF) flattens it.
        channels: dict[str, dict[str, float]] = {}
        rows_by_id: dict[str, sqlite3.Row] = {}

        # One snapshot: the candidates are scored from a few columns and only the winners are then
        # read whole, so both reads must see the same rows.
        stats = None
        with self._snapshot():
            idx = None
            if w.fts > 0 and (fq := T.fts_query(query)):
                idx = self._get_scope_index(base_where, base_params, query=query, fq=fq)
                if idx is not None:
                    if not idx.total:
                        return []  # Only the lexical pass is empty. Native and vector recall still run.
                    fts_ch, cos_ch, phrase_ch, rm3_ch = self._lexical_scores(fq, query, idx, n)
                    if fts_ch:
                        channels["fts"] = fts_ch
                    if cos_ch:
                        channels["tfidf_cos"] = cos_ch
                    if phrase_ch:
                        channels["phrase"] = phrase_ch
                    if rm3_ch:
                        channels["rm3"] = rm3_ch
                else:
                    # Only after scope lookup has synchronized peer purges.
                    if not self._tx_depth:
                        stats = self._stats_cache.get(self._stats_slot(base_where, base_params))
                        # Few tag or kind matches can still require scanning the entire project.
                        if filtered and stats is not None:
                            stats.skip_trigram_scan = True
                    channels["fts"] = _fallback_scores(
                        stats, "fts", self._fallback_bm25, base_where, base_params, n, fq, query,
                        stats.total if stats else 0, stats.dense if stats else False)

            # Keep trigram active for typo fallback and short conversational queries (where partial
            # word variants like paint/painter matter), but avoid diluting long technical queries
            # when exact lexical retrieval already has rich matches.
            q_unique_len = len(dict.fromkeys(T.tokens(query or "")))
            run_trigram = w.trigram > 0 and (len(channels.get("fts", ())) < 8 or q_unique_len <= 6)
            if run_trigram and (tq := T.trigram_query(query, max_grams=24)):
                channels["trigram"] = self._trigram_scores(tq, idx, base_where, base_params, n, stats=stats)

            avgdl = idx.avgdl if idx is not None else 20.0
            winners = list(dict.fromkeys(mid for scores in channels.values() for mid in scores))
            for i in range(0, len(winners), 500):
                chunk = winners[i:i + 500]
                for r in self._q(f"SELECT * FROM memories WHERE id IN ({','.join('?' * len(chunk))})", chunk):
                    rows_by_id[r["id"]] = r

        # Adaptive classical channel weights: sparse TF-IDF cosine shines strongest on longer docs,
        # while short conversational memories keep primary emphasis on BM25 + RM3 + phrase + trigram.
        cos_w = w.fts * (0.15 if avgdl <= 50.0 else min(0.45, 0.15 + 0.30 * ((avgdl - 50.0) / 100.0)))
        tri_w = w.trigram if not channels.get("fts") else (w.trigram * 0.55 if q_unique_len <= 6 else w.trigram * 0.10)
        weights = {
            "fts": w.fts,
            "tfidf_cos": cos_w,
            "phrase": w.fts * 0.14,
            "rm3": w.fts * 0.20,
            "trigram": tri_w,
        }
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
                * (strength_prior(mem.meta) if mem.meta else 1.0)
                * (1 + w.access * math.log1p(mem.access_count))
                * (w.pinned_boost if mem.pinned else 1.0)
                * (1 + w.answer_type if asks_time and _STATES_TIME.search(mem.content) else 1.0)
            )
            mem.score = round(score, 6)
            if self.adaptive_retrieval and relevance > 0:
                fts = sum(weights[ch] * v for ch, v in p.items() if ch != "trigram")
                tri = weights["trigram"] * p.get("trigram", 0.0)
                mem._lexical_mix = {g: v / (fts + tri) for g, v in (("fts", fts), ("trigram", tri)) if v > 0}
            if explain:
                mem.why = {"channels": {c: round(v, 3) for c, v in p.items()},
                           "relevance": round(relevance, 4), "recency": round(recency, 4)}
                if tw is not None:
                    mem.why["temporal"] = round(tboost, 4)
            scored.append(mem)
        scored.sort(key=lambda m: m.score or 0, reverse=True)
        return scored

    def _dense_fts_scope(self, total):
        # Two endpoint seeks bound the entire corpus, including hidden rows.
        # If at least half is visible, even the longest posting list visits
        # at most twice as many rows as a scope scan. Gaps only overestimate.
        if total <= _classical._INDEX_MAX_ROWS:
            return False
        lo, hi = self._conn.execute(
            "SELECT (SELECT min(rowid) FROM memories), (SELECT max(rowid) FROM memories)"
        ).fetchone()
        return lo is not None and hi - lo + 1 <= 2 * total

    def _fts_join(self, fq, total, dense=False):
        if dense:
            return "CROSS JOIN"
        # SQLite may run MATCH once per visible row. Start with FTS when
        # the global posting list is short relative to the visible corpus.
        # Bound the probe even if most matches belong to other profiles.
        budget = max(16, min(1024, total // 16))
        many = self._conn.execute(
            "SELECT rowid FROM memories_fts WHERE memories_fts MATCH ? LIMIT 1 OFFSET ?",
            (fq, budget),
        ).fetchone()
        return "JOIN" if many else "CROSS JOIN"

    def _fallback_bm25(self, where, params, n, fq, query, total=0, dense=False):
        join = self._fts_join(fq, total, dense)
        rows = self._q(
            f"SELECT m.id, m.rowid, m.content, m.tags, m.key FROM memories_fts f {join} memories m ON m.rowid=f.rowid "
            f"WHERE memories_fts MATCH ? AND {where} ORDER BY m.rowid", [fq, *params])
        if not rows:
            return {}
        local = self._visible_bm25(fq, rows, where, params, raw_query=query)
        rowid = {r["id"]: r["rowid"] for r in rows}
        top_ids = sorted(local, key=lambda mid: (-local[mid], rowid[mid]))[:n]
        return {mid: local[mid] for mid in top_ids}

    def _trigram_scores(self, tq, idx, base_where, base_params, n, *, stats=None):
        if stats is not None and stats.total < 20 and not stats.skip_trigram_scan and tq.isascii():
            # One visible scan avoids probing global posting lists for each gram.
            # Keep using FTS5 for this snapshot if notes are long or none are ASCII.
            docs = self._short_trigram_docs(base_where, base_params)
            if docs is not None:
                return self._score_trigrams(base_where, base_params, n, tq, idx, self.w.min_trigram_overlap, docs)
            stats.skip_trigram_scan = True
        return _fallback_scores(
            stats, "trigram", self._score_trigrams, base_where, base_params, n, tq, idx, self.w.min_trigram_overlap)

    def _short_trigram_docs(self, where, params):
        rows = self._conn.execute(
            "SELECT m.rowid, m.id, CASE WHEN length(CAST(m.content AS BLOB)) <= 1024 THEN m.content END "
            f"FROM memories m WHERE {where}", params)
        docs = []
        for rid, mid, text in rows:
            if text is None:
                return None
            docs.append((rid, mid, text.lower() if text.isascii() and "\0" not in text else None))
        return docs if any(lower is not None for _, _, lower in docs) else None

    def _score_trigrams(self, base_where, base_params, n, tq, idx, threshold, docs=None):
        grams = list(dict.fromkeys(tq.split(" OR ")))
        need = max(1, math.ceil(threshold * len(grams) - 1e-9))
        hits = []
        native_grams = grams
        if idx is not None and idx.total >= 64 and tq.isascii() and len(grams) < 256:
            hits, native = idx.trigram_hits([g[1:-1] for g in grams], need, n)
        elif (idx is not None or docs is not None) and tq.isascii():
            if idx is not None:
                docs = ((rid, doc.mid, doc.ascii_lower) for rid, doc in idx.docs.items())
            # Each ASCII phrase is one three-character token. FTS5 gives a
            # document one vote for substring membership, regardless of frequency.
            needles = [g[1:-1] for g in grams]
            max_misses = len(needles) - need
            native = []
            for rid, mid, lower in docs:
                if lower is None:
                    native.append((rid, mid))
                    continue
                misses = 0
                for gram in needles:
                    if gram not in lower:
                        misses += 1
                        if misses > max_misses:
                            break
                else:
                    hits.append((misses - len(needles), rid, mid))
            native.sort()
        elif idx is not None:
            native = sorted((rid, doc.mid) for rid, doc in idx.docs.items())
        else:
            native_grams, native = self._trigram_candidates(grams, need, base_where, base_params)

        best = heapq.nsmallest(n, chain(hits, self._native_trigram_hits(native_grams, native, need)))
        return {mid: -neg / len(grams) for neg, _, mid in best if -neg / len(grams) >= threshold}

    def _trigram_candidates(self, grams, need, base_where, base_params):
        # Seek both ends of each posting list in this snapshot. A winner
        # needs at least 'need' lists to have started and as many still open.
        probe = "SELECT rowid FROM memories_tri WHERE memories_tri MATCH ? ORDER BY rowid"
        first, last, present = [], [], []
        for gram in grams:
            row = self._conn.execute(probe + " LIMIT 1", (gram,)).fetchone()
            if row is None:
                continue
            first.append(row[0])
            last.append(self._conn.execute(probe + " DESC LIMIT 1", (gram,)).fetchone()[0])
            present.append(gram)
        if len(present) < need:
            return present, ()
        lo, hi = sorted(first)[need - 1], sorted(last)[-need]
        if lo > hi:
            return present, ()
        if hi - lo >= 4096:
            candidates = self._sparse_trigram_rowids(present, need, lo, hi)
            if candidates is not None:
                if not candidates:
                    return present, ()
                return present, self._conn.execute(
                    f"SELECT m.rowid, m.id FROM memories m WHERE {base_where} "
                    "AND m.rowid IN (SELECT value FROM json_each(?)) ORDER BY m.rowid",
                    [*base_params, json.dumps(candidates)])
        # Endpoints can belong to hidden rows. Apply the full visibility
        # predicate before counting votes and keep the original denominator.
        return present, self._conn.execute(
            f"SELECT m.rowid, m.id FROM memories m WHERE {base_where} AND m.rowid BETWEEN ? AND ? ORDER BY m.rowid",
            [*base_params, lo, hi])

    def _sparse_trigram_rowids(self, grams, need, lo, hi):
        """Bound possible winners using short posting lists. None means use the range scan."""
        votes = Counter()
        for gram in grams:
            rows = self._conn.execute(
                "SELECT rowid FROM memories_tri WHERE memories_tri MATCH ? "
                "AND rowid BETWEEN ? AND ? LIMIT 65", (gram, lo, hi)).fetchall()
            if len(rows) == 65:
                # Assume every row gets this vote. If long lists alone could
                # qualify a row, the short lists cannot bound the candidates.
                need -= 1
                if not need:
                    return None
            else:
                votes.update(row[0] for row in rows)
        # Recount all grams after visibility filtering. Too many scattered
        # candidates would cost more individual seeks than a range scan.
        candidates = [rid for rid, count in votes.items() if count >= need]
        return candidates if len(candidates) <= 128 else None

    def _native_trigram_hits(self, grams, rows, need):
        # Keep Unicode folding in FTS5. Stream even unindexed (>25k row)
        # scopes with bounded memory. Only scoped rows enter the aggregate.
        rows = iter(rows)
        sub = " UNION ALL ".join("SELECT rowid FROM memories_tri WHERE memories_tri MATCH ? "
                                "AND rowid BETWEEN ? AND ?" for _ in grams)
        # Unary + keeps SQLite from pushing the allowlist into FTS5 as one
        # equality lookup per row and gram. Seek the range, then filter hits.
        select = f"SELECT rowid, count(*) FROM ({sub})"
        group = " GROUP BY rowid HAVING count(*) >= ?"
        filtered = select + " WHERE +rowid IN (SELECT value FROM json_each(?))" + group
        while batch := dict(islice(rows, 1024)):
            rowids = list(batch)
            start = 0
            for lo, hi in _rowid_runs(rowids):
                stop = bisect_right(rowids, hi, lo=start)
                params = [v for gram in grams for v in (gram, lo, hi)]
                # Sorted, distinct visible IDs fill the entire interval only
                # when its size equals the count. Even one gap needs the filter.
                if stop - start == hi - lo + 1:
                    sql = select + group
                else:
                    sql = filtered
                    params.append(json.dumps(rowids[start:stop]))
                start = stop
                for rid, count in self._conn.execute(sql, [*params, need]):
                    yield -count, rid, batch[rid]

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

    def _cold_lexical_miss(self, query, fq, where, params):
        # One ASCII word maps to one Porter posting. A compound phrase
        # need not have the same boundaries in SQLite and in the local index.
        if not self._local_ranking or not re.fullmatch(r"[a-zA-Z0-9]{4,64}", query):
            return False
        # Bound the work even if a common term occurs only in hidden scopes.
        # An incomplete probe cannot establish absence, so use normal ranking.
        for table, match in (("memories_fts", fq), ("memories_tri", T.trigram_query(query, max_grams=24))):
            if not match:
                continue
            # LEFT JOIN counts hidden postings against the limit as well.
            rows = self._conn.execute(
                f"SELECT m.rowid FROM {table} f LEFT JOIN memories m ON m.rowid=f.rowid AND {where} "
                f"WHERE {table} MATCH ? LIMIT 33", [*params, match],
            )
            for count, row in enumerate(rows, 1):
                if row[0] is not None or count > 32:
                    return False
        return True

    def _get_scope_index(
        self, base_where: str, base_params: list[Any], *, query="", fq=None,
    ) -> _classical.ScopeIndex | None:
        """Return a visible index, an empty index for a proven miss, or None for SQL fallback."""
        if self._tx_depth:
            return None
        live = base_where.startswith(_LIVE_SQL.format(a="m"))
        at = base_params[0] if live else None
        slot = None
        # Old read-only stores lack the optional change window. The ordinary
        # generation key keeps them correct until a writer installs it.
        if not self._have_changes and self._has_change_window(self._conn):
            self._invalidate_change_caches()
            self._have_changes = True
        head = self._change_head() if self._have_changes else None
        if self._have_changes and head is None:
            # In-place restore replaced the file with a pre-journal snapshot.
            self._invalidate_change_caches()
            self._have_changes = False
        if self._have_changes and head is not None:
            key = (base_where, tuple(base_params[1:] if live else base_params))
            self._sync_peer_purges(head, current_key=key)
        else:
            key = slot = self._stats_slot(base_where, base_params)
        idx = self._scope_index_cache.get(key)
        if idx is not None:
            changed = self._changed_ids(idx.seq, head) if self._have_changes and head is not None else set()
            if changed is not None:
                if self._have_changes and live and at != idx.at:
                    if at < idx.at:
                        # A backward clock can reveal rows absent at build time.
                        changed.update(r[0] for r in self._conn.execute(
                            f"SELECT m.rowid FROM memories m WHERE {base_where} AND m.expires_at <= ?",
                            [*base_params, idx.at]))
                    else:
                        changed.update(rid for rid, expiry in idx.expiries.items() if expiry <= at)
                if changed:
                    rows = self._index_rows(base_where, base_params, changed)
                    self._update_index(idx, changed, rows)
                idx.seq, idx.at = head, at
                if 20 <= idx.total <= _classical._INDEX_MAX_ROWS:
                    self._scope_index_cache.move_to_end(key)
                    return idx
            elif self._have_changes:
                self._invalidate_change_caches()
            self._scope_index_cache.pop(key, None)
        if slot is None:
            slot = self._stats_slot(base_where, base_params)
        cached = self._stats_cache.get(slot)
        if cached is None:
            if self._one_shot_recall and fq and self._cold_lexical_miss(query, fq, base_where, base_params):
                return _classical.ScopeIndex()
            stat = self._q(
                "SELECT count(*), avg(length(m.content) - length(replace(replace(m.content, ' ', ''),"
                f" char(10), '')) + 1) FROM memories m WHERE {base_where}", base_params)[0]
            total = int(stat[0] or 0)
            self._stats_cache[slot] = _VisibleStats(total, float(stat[1] or 1.0), self._dense_fts_scope(total))
            while len(self._stats_cache) > _STATS_MAX:
                self._stats_cache.popitem(last=False)
        else:
            total = cached.total
            self._stats_cache.move_to_end(slot)
        if total == 0:
            # None would search global postings. Keep this empty index local to the snapshot.
            return _classical.ScopeIndex()
        if total < 20 or total > _classical._INDEX_MAX_ROWS:
            return None
        idx = _classical.ScopeIndex()
        self._update_index(idx, (), self._index_rows(base_where, base_params))
        idx.seq, idx.at = head, at
        self._scope_index_cache[key] = idx
        while len(self._scope_index_cache) > 32 or sum(i.total for i in self._scope_index_cache.values()) > 96_000:
            self._scope_index_cache.popitem(last=False)
        return idx

    def _invalidate_change_caches(self) -> None:
        self._scope_index_cache.clear()
        self._write_masks.clear()
        self._shared_docs.clear()
        self._stats_cache.clear()
        self._last_change_head = None

    @staticmethod
    def _has_change_window(c):
        if c.execute("SELECT count(*) FROM sqlite_master WHERE name IN ('index_mem_update','index_mem_source')").fetchone()[0] != 2:
            return False
        cols = {r[1] for r in c.execute("PRAGMA table_info(index_changes)")}
        return {"tag", "deleted"} <= cols

    def _change_head(self):
        try:
            row = self._conn.execute("SELECT seq, tag FROM index_changes ORDER BY seq DESC LIMIT 1").fetchone()
            dv = self._conn.execute("PRAGMA data_version").fetchone()[0]
        except sqlite3.OperationalError:
            return None
        return (int(row[0]), int(row[1]), int(dv)) if row is not None else (0, 0, int(dv))

    def _change_seq(self):
        head = self._change_head()
        return head[0] if head is not None else 0

    def _changed_ids(self, previous, current):
        if not isinstance(previous, tuple) or not isinstance(current, tuple):
            return None
        prev_seq, prev_tag, prev_dv = previous
        curr_seq, curr_tag, curr_dv = current
        if prev_seq == 0:
            if curr_seq == 0:
                return set() if curr_dv == prev_dv else None
            if curr_dv != prev_dv or curr_seq > INDEX_CHANGE_WINDOW:
                return None
            try:
                return {r[0] for r in self._conn.execute("SELECT rid FROM index_changes WHERE seq > 0")}
            except sqlite3.OperationalError:
                return None
        if curr_seq < prev_seq or curr_seq - prev_seq > INDEX_CHANGE_WINDOW:
            return None
        try:
            anchor = self._conn.execute("SELECT tag FROM index_changes WHERE seq = ?", [prev_seq]).fetchone()
            if anchor is None or int(anchor[0]) != prev_tag:
                return None
            if curr_seq == prev_seq:
                return set() if curr_tag == prev_tag else None
            return {r[0] for r in self._conn.execute("SELECT rid FROM index_changes WHERE seq > ?", [prev_seq])}
        except sqlite3.OperationalError:
            return None

    def _sync_peer_purges(self, head, *, current_key=None) -> None:
        prev = self._last_change_head
        self._last_change_head = head
        if prev is None or prev == head:
            return
        changed = self._changed_ids(prev, head)
        if changed is None:
            self._invalidate_change_caches()
            self._last_change_head = head
            return
        if not changed or not (self._scope_index_cache or self._write_masks or self._shared_docs or self._stats_cache):
            return
        prev_seq = prev[0]
        purged = {r[0] for r in self._conn.execute(
            "SELECT rid FROM index_changes WHERE seq > ? AND deleted = 1", [prev_seq],
        )}
        if not purged:
            return
        self._stats_cache.clear()
        for rid in purged:
            self._shared_docs.pop(rid, None)
        for _, masks in self._write_masks.values():
            for rid in purged:
                masks.pop(rid, None)
        for k, other in list(self._scope_index_cache.items()):
            if k != current_key and any(rid in other.docs for rid in purged):
                del self._scope_index_cache[k]

    def _expired_count(self, at):
        return self._conn.execute("SELECT count(*) FROM memories WHERE expires_at <= ?", [at]).fetchone()[0]

    def _index_rows(self, where, params, changed=None):
        if changed is not None:
            where += " AND m.rowid IN (SELECT value FROM json_each(?))"
            params = [*params, json.dumps(list(changed))]
        return self._q(f"SELECT m.id, m.rowid, m.content, m.tags, m.key, m.expires_at FROM memories m WHERE {where} ORDER BY m.rowid",
                       params)

    def _update_index(self, idx, changed, rows):
        tokenize = _LazyIndexTokenizer()
        try:
            idx.update(changed, rows, tokenize, self._shared_docs)
        except BaseException:
            self._scope_index_cache.clear()  # a partial update may not be reused
            raise
        finally:
            tokenize.close()

    def _vector_hits(self, model: str, query: Sequence[float], base_where: str, base_params: list[Any],
                     k: int, *, deadline: float, measure_background: bool = False
                     ) -> tuple[list[tuple[str, float]], float]:
        """Rank matching vectors in this snapshot. Never share a cache across dimensions."""
        slot = None
        if not self._tx_depth:
            params = list(base_params)
            if base_where.startswith(_LIVE_SQL.format(a="m")):
                params[0] = self._expired_count(params[0])
            generation = (self._conn.total_changes - self._touch_changes, self._q("PRAGMA data_version")[0][0])
            slot = (model, len(query), base_where, tuple(params), generation)
            if slot in self._vector_index_cache:
                self._vector_index_cache.move_to_end(slot)
                index = self._vector_index_cache[slot]
                if index is not None:
                    hits, total, count = index.rank(query, k, measure_background=measure_background)
                    return hits, total / count if count > k else 0.0
                slot = None  # This snapshot already exceeded the cache limit.

        if time.monotonic() >= deadline:
            return [], 0.0
        cursor = self._conn.execute(
            "SELECT v.memory_id, v.vec FROM vectors v JOIN memories m ON m.id=v.memory_id "
            f"WHERE v.model=? AND length(v.vec)=? AND typeof(v.vec)='blob' AND {base_where}",
            [model, len(query) * 4, *base_params])

        def rows():
            for row in cursor:
                if time.monotonic() >= deadline:
                    raise TimeoutError
                yield row

        try:
            hits, index, background = _embed.rank_vectors_with_background(
                query, rows(), k, cache_rows=0 if slot is None else _classical._INDEX_MAX_ROWS,
                measure_background=measure_background,
            )
        finally:
            cursor.close()
        if slot is None:
            return hits, background
        cache = self._vector_index_cache
        cache[slot] = index
        while len(cache) > 4 or sum(i.nbytes for i in cache.values() if i is not None) > _embed.VECTOR_CACHE_BYTES:
            cache.popitem(last=False)
        return hits, background

    def _lexical_scores(self, fq, query, idx, n):
        """Share pure lexical work until a change in this visible index. Callers only read the maps."""
        if idx.total < 512 or n > 128:
            return self._rank_lexical_indexed(fq, query, idx, n)
        key = (n, hashlib.sha256(fq.encode("utf-8", "surrogatepass")).digest(),
               hashlib.sha256(query.encode("utf-8", "surrogatepass")).digest())
        cache = idx.lexical_scores
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
        scores = self._rank_lexical_indexed(fq, query, idx, n)
        # Bound retained entries by both request count and index size, including small sibling scopes.
        if any(scores):
            cache[key] = scores
            while len(cache) > 12 or sum(len(s) for hit in cache.values() for s in hit) > min(4800, idx.total):
                cache.popitem(last=False)
        return scores

    def _rank_lexical_indexed(
        self,
        fq: str,
        raw_query: str,
        idx: _classical.ScopeIndex,
        n: int,
    ) -> tuple[dict[str, float], dict[str, float], dict[str, float], dict[str, float]]:
        """Score BM25, sparse TF-IDF cosine, phrase proximity, and scope-local RM3 PRF using ``idx``."""
        terms = [t[1:-1].replace('""', '"') for t in fq.split(" OR ") if len(t) >= 2]
        unique: dict[tuple[str, ...], str] = {}
        missing = []
        for term in terms:
            if (words := self._index_terms.get(term)) is not None:
                self._index_terms.move_to_end(term)
                if words:
                    unique.setdefault(tuple(words), term)
            elif term.isascii():
                words = tuple(_ascii_fts_terms(term))
                if len(term) <= _INDEX_TERM_MAX_CHARS:
                    while len(self._index_terms) >= _INDEX_TERMS_MAX:
                        self._index_terms.popitem(last=False)
                    self._index_terms[term] = words
                if words:
                    unique.setdefault(words, term)
            else:
                missing.append(term)
        if missing:
            tokenize = _LazyIndexTokenizer()
            try:
                for term, words in zip(missing, tokenize(missing)):
                    if len(term) <= _INDEX_TERM_MAX_CHARS:
                        while len(self._index_terms) >= _INDEX_TERMS_MAX:
                            self._index_terms.popitem(last=False)
                        self._index_terms[term] = tuple(words)
                    if words:
                        unique.setdefault(tuple(words), term)
            finally:
                tokenize.close()

        has_content = any(len(words) > 1 or words[0] not in _FRAME_STEMS for words in unique)
        q_toks = T.tokens(raw_query) or T.tokens(raw_query, keep_stopwords=True) if raw_query else []
        raw_qtf = Counter(q_toks)
        qtf_counts: Counter[str] | None = raw_qtf if (raw_query and len(unique) >= 8) else None
        total = idx.total
        q_spec: list[tuple[str, tuple[str, ...], float]] = []
        q_stems: set[str] = set()
        cos_qtf: dict[str, float] = {}
        for words, t in unique.items():
            q_stems.update(words)
            cnt = max(1, raw_qtf.get(t, 1))
            q_sub = 1.0 + math.log(cnt)
            for w in words:
                if not (has_content and len(words) == 1 and w in _FRAME_STEMS):
                    cos_qtf[w] = cos_qtf.get(w, 0.0) + q_sub
            if len(words) == 1:
                df = idx.df(words[0])
            else:
                df = min((idx.df(w) for w in words), default=0)
            idf = _idf(total, df)
            if has_content and len(words) == 1 and words[0] in _FRAME_STEMS:
                idf *= 0.25
            if qtf_counts is not None:
                qtf = min(3, qtf_counts.get(t, 1))
                if qtf > 1:
                    idf *= (8.0 * qtf) / (7.0 + qtf)
            q_spec.append((words[0], words[1:], idf))

        # Adaptive length normalization: short-document corpora (chat memories, avgdl <= 50)
        # benefit from gentler length penalty (b=0.35), while longer-document corpora benefit
        # from standard Okapi BM25 normalization (up to b=0.70).
        b = 0.35 if idx.avgdl <= 50.0 else min(0.70, 0.35 + 0.35 * ((idx.avgdl - 50.0) / 100.0))
        raw_bm25 = idx.bm25_score(q_spec, k1=1.2, b=b)
        if not raw_bm25:
            return {}, {}, {}, {}

        docs = idx.docs
        top_idx = _classical.top_rows(raw_bm25, max(n, 48))
        fts_ch = {docs[i].mid: raw_bm25[i] for i in top_idx[:n]}

        # Scope-local L2-normalized sublinear TF-IDF cosine (pure unigram sparse vector geometry).
        cos_raw = idx.tfidf_cosine(cos_qtf)
        if cos_raw:
            top_cos = _classical.top_rows(cos_raw, n)
            cos_ch = {docs[i].mid: cos_raw[i] for i in top_cos}
        else:
            cos_ch = {}

        # IDF-weighted phrase proximity over top 40 BM25 hits (strictly scope-local, < 2 ms).
        p_raw = _classical.phrase_scores(raw_query, top_idx[:40], idx)
        phrase_ch = {docs[i].mid: s for i, s in p_raw.items()}

        # Scope-local RM3 pseudo-relevance feedback scored via Okapi BM25 over idx.
        rm3_raw = _classical.rm3_scores(q_stems, raw_bm25, idx, k_docs=8, k_terms=10, k1=1.2, b=b)
        if rm3_raw:
            top_rm3 = _classical.top_rows(rm3_raw, n)
            rm3_ch = {docs[i].mid: rm3_raw[i] for i in top_rm3}
        else:
            rm3_ch = {}
        return fts_ch, cos_ch, phrase_ch, rm3_ch

    def _stats_slot(self, base_where, base_params):
        params = list(base_params)
        if base_where.startswith(_LIVE_SQL.format(a="m")):
            # Within a generation the set of expired rows is identified by its size.
            params[0] = self._expired_count(params[0])
        generation = (self._conn.total_changes - self._touch_changes, self._q("PRAGMA data_version")[0][0])
        return base_where, tuple(params), generation

    def _visible_stats(self, base_where: str, base_params: list[Any],
                       terms: list[str]) -> tuple[int, float, dict[str, int]]:
        """Rows matching ``base_where``: how many, their average length in words, and how many hold
        each of ``terms``. Call inside ``_snapshot``. Cached until this or another connection writes;
        never inside a write transaction, whose changes may still be rolled back."""
        cached = None
        if not self._tx_depth:
            slot = self._stats_slot(base_where, base_params)
            if (cached := self._stats_cache.get(slot)) is not None:
                self._stats_cache.move_to_end(slot)
        if cached is None:
            # Words are estimated from the spaces and newlines between them: SQL cannot tokenize.
            stat = self._q("SELECT count(*), avg(length(m.content) - length(replace(replace(m.content, ' ', ''),"
                           f" char(10), '')) + 1) FROM memories m WHERE {base_where}", base_params)[0]
            cached = _VisibleStats(int(stat[0] or 0), float(stat[1] or 1.0) or 1.0)
            if not self._tx_depth:
                self._stats_cache[slot] = cached
                while len(self._stats_cache) > _STATS_MAX:
                    self._stats_cache.popitem(last=False)
        total, avgdl, known = cached.total, cached.avgdl, cached.df
        df: dict[str, int] = {}
        for t in terms:
            if (count := known.get(t)) is None:
                try:
                    fq = '"' + t.replace('"', '""') + '"'
                    join = self._fts_join(fq, total, cached.dense) if total > _classical._INDEX_MAX_ROWS else "JOIN"
                    count = self._q(f"SELECT count(*) FROM memories_fts f {join} memories m ON m.rowid=f.rowid "
                                    f"WHERE memories_fts MATCH ? AND {base_where}",
                                    [fq, *base_params])[0][0]
                except sqlite3.OperationalError:
                    count = 0
                else:
                    if len(known) < _STATS_MAX_DF:
                        known[t] = count
            df[t] = count
        return total, avgdl, df

    def _visible_bm25(self, fq: str, rows: list[sqlite3.Row], base_where: str,
                      base_params: list[Any], *, raw_query: str | None = None) -> dict[str, float]:
        """BM25 (k1=1.2, b=0.35; content 1.0, tags 0.6, key 1.5) of ``rows`` for the OR-query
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
                elif term.isascii():
                    words = tuple(_ascii_fts_terms(term))
                    if len(term) <= _INDEX_TERM_MAX_CHARS:
                        while len(self._index_terms) >= _INDEX_TERMS_MAX:
                            self._index_terms.popitem(last=False)
                        self._index_terms[term] = words
                    if words:
                        unique.setdefault(words, term)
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
            has_content = any(len(words) > 1 or words[0] not in _FRAME_STEMS for words in unique)
            # Okapi BM25 query-term TF (k3=7, capped at 3) activates only on long queries (>=8 unique terms)
            # so short conversational queries and BM25 additivity remain unchanged.
            qtf_counts: Counter[str] | None = None
            if raw_query and len(unique) >= 8:
                q_toks = T.tokens(raw_query) or T.tokens(raw_query, keep_stopwords=True)
                qtf_counts = Counter(q_toks)
            query = []
            for words, t in unique.items():
                idf = _idf(total, df[t])
                if has_content and len(words) == 1 and words[0] in _FRAME_STEMS:
                    idf *= 0.25
                if qtf_counts is not None:
                    qtf = min(3, qtf_counts.get(t, 1))
                    if qtf > 1:
                        idf *= (8.0 * qtf) / (7.0 + qtf)
                query.append((words[0], words[1:], idf))
            return self._bm25_rows(rows, query, avgdl, tokenize)
        finally:
            tokenize.close()

    def _bm25_rows(self, rows, query, avgdl, tokenize):
        k1, b = 1.2, 0.35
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
                     inherit: bool = True, as_of: float | None = None,
                     since: float | None = None, until: float | None = None,
                     lexical_only: bool = False) -> list[Memory]:
        """Drop lexical hits that only share filler with the question.

        A hit is dropped when it holds under ``min_terms`` of the query's meaningful terms AND those
        terms carry under ``min_weight`` of the query's IDF weight (they are common in the store).
        "When does my passport expire, near which date?" then returns nothing instead of every row
        that says "near". A vector match is evidence of its own. Callers that skip
        vector search can request this filter even on a store with an embedder."""
        if not mems or (self.embedder is not None and not lexical_only):
            return mems
        q_terms: dict[str, str] = {}
        for tok in T.tokens(query or ""):
            q_terms.setdefault(T._stem(tok), tok)
        if len(q_terms) < 3:
            return mems
        shared_terms = [q_terms.keys() & T.term_set(m.content + " " + " ".join(m.tags) + " " + (m.key or ""))
                        for m in mems]
        if all(len(shared) / len(q_terms) >= min_terms for shared in shared_terms):
            return mems  # no IDF score can disqualify a strong literal match
        active, aparams = self._recall_window(as_of, since, until)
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
        for m, shared in zip(mems, shared_terms):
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
    def _mmr(mems: list[Memory], penalty: float, pool: int = 100, *, limit: int | None = None) -> list[Memory]:
        """Greedy maximal-marginal-relevance re-rank on term overlap (no embeddings needed)."""
        head = mems[:pool]
        if not head:
            return mems
        top = head[0].score or 1.0
        terms = None
        picked: list[int] = []
        left = set(range(len(head)))
        max_sim = [0.0] * len(head)  # similarity to the closest already-picked result
        while left:
            best = max(left, key=lambda i: (head[i].score or 0) - penalty * top * max_sim[i])
            picked.append(best)
            if len(picked) == limit:
                return [head[i] for i in picked]
            if terms is None:
                terms = [T.term_set(m.content) for m in head]
            left.discard(best)
            for i in left:
                s = T.jaccard(terms[i], terms[best])
                if s > max_sim[i]:
                    max_sim[i] = s
        return [head[i] for i in picked] + mems[pool:]

    @staticmethod
    def _ordered_rows(c: sqlite3.Connection, scopes: Sequence[str], where: str, params: Sequence[Any], *,
                      chronological: bool = False, prompt_only: bool = False,
                      preview: bool = False) -> Iterator[sqlite3.Row]:
        # One cursor per index range. SQLite can otherwise sort every matching
        # row before producing even a short prompt, especially after ANALYZE.
        fields = "m.id,m.kind,m.content,m.meta,m.scope,m.pinned,m.importance,m.updated_at" if preview else "m.*"
        sql = f"SELECT {fields}, m.rowid FROM memories m WHERE m.scope=? AND {where}"
        if chronological:
            sql += " ORDER BY m.created_at DESC, m.id DESC"
            streams = (c.execute(sql, [scope, *params]) for scope in scopes)
            return heapq.merge(*streams, key=lambda r: (r["created_at"], r["id"]), reverse=True)

        groups = (1,) if prompt_only else (0, 1)
        sql += (f" AND {_CONTEXT_KIND}=?"
                " ORDER BY m.pinned DESC, m.importance DESC, m.updated_at DESC, m.rowid")
        streams = (c.execute(sql, [scope, *params, group]) for scope in scopes for group in groups)
        return heapq.merge(*streams, key=lambda r: (-r["pinned"], -r["importance"], -r["updated_at"],
                                                     r["scope"], r["rowid"]))

    @staticmethod
    def _browse_scopes(c: sqlite3.Connection, cap: int) -> list[str] | None:
        # Older stores may lack the ordering index.
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='ix_mem_browse'").fetchone():
            return None
        return MemoryStore._stored_scopes(c, cap)

    @staticmethod
    def _stored_scopes(c: sqlite3.Connection, cap: int) -> list[str] | None:
        # Seek past each entire scope via ix_mem_hash. Keep the stored names
        # verbatim, including empty strings and leading/trailing slashes.
        scopes = []
        row = c.execute("SELECT scope FROM memories ORDER BY scope LIMIT 1").fetchone()
        while row:
            if len(scopes) == cap:
                return None
            scopes.append(row[0])
            row = c.execute("SELECT scope FROM memories WHERE scope>? ORDER BY scope LIMIT 1",
                            (row[0],)).fetchone()
        return scopes

    def _browse(self, where, params, k, budget_tokens, touch, rest, native, *, limit,
                scopes=None, chronological=False, unpacked=False, discover=False) -> list[Memory]:
        # The last rowid only estimates whether opening two cursors per scope
        # will pay off. A stale estimate or gaps cannot change the results.
        cap = 0
        if discover:
            size = self._q("SELECT rowid FROM memories WHERE rowid>=512 ORDER BY rowid DESC LIMIT 1")
            if size:
                cap = min(16, size[0][0] // 512)
        if scopes is not None or cap:
            with self._snapshot() as c:
                if cap:
                    scopes = self._browse_scopes(c, cap)
                if scopes is not None:
                    rows = list(islice(self._ordered_rows(c, scopes, where, params, chronological=chronological),
                                       None if limit < 0 else limit))
        if scopes is None:
            order = ("created_at DESC, id DESC" if chronological else
                     "pinned DESC, importance DESC, updated_at DESC, scope, rowid")
            rows = self._q(f"SELECT * FROM memories m WHERE {where} ORDER BY {order} LIMIT ?", [*params, limit])
        mems = [Memory.from_row(r) for r in rows]
        if native:
            mems.extend(native)
            if chronological:
                mems.sort(key=lambda m: (m.created_at, m.id), reverse=True)
            else:
                mems.sort(key=lambda m: (m.pinned, m.importance, m.updated_at, m.id), reverse=True)
        if unpacked:
            return mems
        out = self._pack(mems if budget_tokens else mems[:k], k, budget_tokens)
        if touch:
            self._touch([m.id for m in out])
        if rest is not None:
            ids = {m.id for m in out}
            rest.extend(m for m in mems if m.id not in ids)
        return out

    @staticmethod
    def _pack(mems: list[Memory], k: int, budget_tokens: int | None) -> list[Memory]:
        if not budget_tokens:
            return mems[:k]
        out, used = [], 0
        for m in mems:
            display = _rendering.memory_content(m) if _lessons.fields(m.kind, m.meta) else m.content
            cost = T.estimate_tokens(display) + 8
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
            try:
                with self._write() as c:
                    touched = c.executemany(
                        "UPDATE memories SET access_count=access_count+1, accessed_at=? WHERE id=?",
                        [(self.clock(), i) for i in ids],
                    ).rowcount
                    # Only discount direct updates. Trigger and transaction
                    # side effects must still invalidate readers.
                    self._touch_changes += max(0, touched)
            except sqlite3.DatabaseError as exc:  # reads must not fail because a writer is busy or the file is damaged
                log.debug("touch skipped: %s", exc)
            finally:
                try:
                    self._conn.execute(f"PRAGMA busy_timeout={int(self._busy * 1000)}")
                except sqlite3.Error:
                    pass

    def ask(self, query: str, *, scope: str | Sequence[str] = "global", inherit: bool = True,
            limit: int = 5, budget_tokens: int = 800) -> dict:
        """Find current cited evidence locally. For an exact list of scopes, pass inherit=False."""
        from .answers import ask

        return ask(self, query, scope=scope, inherit=inherit, limit=limit, budget_tokens=budget_tokens)

    def project(self, scope: str, *, client: str | None = None):
        """Work with one exact project scope. A named client's grants are checked on every operation."""
        from .project import Project

        return Project(self, scope, client)

    def standing(self, scope: str | Sequence[str], *, inherit: bool = True, limit: int = 24,
                 profile_user_scope: str | None = None, shadowed_user_keys: Sequence[str] = ()) -> list["Memory"]:
        """Pinned rows plus keyed facts in the profile user scope and shared ``user`` scope.
        Active rows only, filtered by the same scope rules as recall. The trust
        gate is the caller's job, so rows a packet must explain (candidates, blocked rows) are
        returned, not filtered away. Episodes are never standing rows: past conversation has its
        own packet stage."""
        active, aparams = self._active_sql("m")
        scope_sql, sparams = self._scope_filter(scope, inherit, shadowed_user_keys=shadowed_user_keys)
        # Seek both kind groups of the browse index for pins, then use the
        # separate key index. ANALYZE averages pinned and unpinned counts
        # together, so hint that a pin is rare even in a single large scope.
        rows = self._q(
            f"WITH allowed AS (SELECT * FROM memories m WHERE m.kind != 'episode' AND {active} AND {scope_sql})"
            f" SELECT * FROM allowed WHERE unlikely(pinned=1) AND {_CONTEXT_KIND} IN (0,1)"
            " UNION ALL SELECT * FROM allowed WHERE pinned!=1 AND scope IN ('user', ?)"
            " AND key IS NOT NULL AND key != ''"
            " ORDER BY pinned DESC, importance DESC, created_at ASC, id LIMIT ?",
            [*aparams, *sparams, profile_user_scope, int(limit)],
        )
        return [Memory.from_row(r) for r in rows]

    def keyed_facts(self, scope: str | Sequence[str], *, inherit: bool = True, limit: int = 200,
                    shadowed_user_keys: Sequence[str] = ()) -> list["Memory"]:
        """Active keyed rows (not episodes or candidates) readable from ``scope``, newest first.
        Read-only: the packet builder checks past conversation against them (see ``stale``)."""
        active, aparams = self._active_sql("m")
        scope_sql, scopes = self._scope_filter(scope, inherit)
        select = ("SELECT m.* FROM memories m WHERE m.kind NOT IN ('episode', 'candidate')"
                  f" AND m.key IS NOT NULL AND m.key != '' AND {active}")
        # SQLite can merge ordered timeline ranges and stop at the packet limit.
        # Keep one statement (one snapshot) and bound the compound query size.
        limit = int(limit)
        ranges = [(scope_sql, scopes)]
        # Without the optional index (busy or read-only upgrade), ordered
        # ranges can walk every episode. Keep the original scope IN plan.
        if 1 < len(scopes) <= 16 and limit > 0 and self._q(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name='ix_mem_keyed_facts'"
        ):
            ranges = [("m.scope=?", [name]) for name in scopes]
        parts, params = [], []
        for predicate, names in ranges:
            params.extend([*aparams, *names])
            if "user" in names and shadowed_user_keys:
                fallback, keys = self._shared_user_fallback_sql(shadowed_user_keys)
                predicate += " AND " + fallback
                params.extend(keys)
            parts.append(select + " AND " + predicate)
        sql = " UNION ALL ".join(parts)
        rows = self._q(sql + " ORDER BY created_at DESC, id LIMIT ?", [*params, limit])
        return [Memory.from_row(r) for r in rows]

    def context(
        self, scope: str | Sequence[str] = "global", *, query: str = "", budget_tokens: int = 1200,
        inherit: bool = True, exclude_kinds: Sequence[str] = ("episode", "candidate"), touch: bool = True,
        include_background: bool = True, references: list[dict[str, str]] | None = None,
        profile_user_scope: str | None = None,
    ) -> str:
        """Build a prompt of whole records, counting the wrapper, headings and citations.

        Pins get first choice. Trailing unrelated blocks may yield to the first strong fact.
        Disable background to return only pins and task matches.
        If supplied, references receives the id, revision, scope and section of each
        included record, in prompt order. Only these records get access credit.
        """
        label = _rendering.prompt_label(scope if isinstance(scope, str) else ",".join(scope))
        opening = f'<memory scope="{label}">\n{_rendering.INJECT_LEAD}'
        closing = "\n</memory>"
        if T.estimate_tokens(opening + closing) >= budget_tokens:
            return ""

        from .decisions import support_reader
        from .evidence import standing_cuts

        def injectable(m: Memory) -> bool:
            return support(m.id) is not False and _prov.injectable(m.kind, m.content, m.meta, m.source)[0]

        query = (query or "").strip()
        fragments = [opening]
        chosen: set[str] = set()
        standing: list[Memory] = []
        min_line = len("\n- [] Recorded:  (id )")

        def fill(section: str, heading: str, memories: Iterable[Memory]) -> None:
            nonlocal remaining
            prefix = f"\n{heading}:" if heading else ""
            can_swap = section == "relevant" and len(standing) > 1
            if not can_swap and remaining < len(prefix) + min_line:
                return
            for m in memories:
                if m.id in chosen or not chosen.isdisjoint(_corrections(m)):
                    continue
                if m.id in parents and parents[m.id] not in chosen:
                    continue
                line = _rendering.recorded_line(m, max_chars=_rendering.context_limit(m), show_source=True)
                fragment = f"{prefix}\n{line}"
                if len(fragment) > remaining:
                    if not can_swap:
                        continue
                    # Keep the opening and first heading. Commit a shorter standing section
                    # only when the full direct fact fits, including its own heading.
                    room = remaining
                    for cut in standing_cuts(query, m, standing):
                        room += len(fragments[cut + 1])
                        if len(fragment) <= room:
                            break
                    else:
                        continue
                    remaining = room
                    del fragments[cut + 1:]
                    chosen.difference_update(pin.id for pin in standing[cut:])
                    if references is not None:
                        del references[cut - len(standing):]
                if section == "standing":
                    standing.append(m)
                can_swap = False
                fragments.append(fragment)
                remaining -= len(fragment)
                prefix = ""
                chosen.add(m.id)
                if references is not None:
                    references.append({"id": m.id, "scope": m.scope, "section": section, "revision": m.revision})
                if remaining < min_line:
                    return

        def candidates(c: sqlite3.Connection, pinned: bool) -> Iterator[Memory]:
            rows = self._ordered_rows(c, scopes, f"m.pinned=? AND {active}", [pinned, *aparams],
                                      prompt_only=prompt_only, preview=True)
            for row in rows if pinned else islice(rows, 200):
                if row["id"] in chosen:
                    continue
                # Reject only provably oversized rows. The date has at least
                # one year digit; source, key and extra notes can only add text.
                # Projected lessons may lose a search suffix when displayed.
                room = remaining - min_line - len(" 1-01-01")
                if (len(row["content"]) + len(row["kind"]) + len(row["id"]) > room
                        and not (row["kind"] in ("lesson", "candidate") and row["meta"] != "{}")):
                    body = _rendering.prompt_text(row["content"])
                    if (min(_rendering.CONTEXT_CHARS, len(body)) + len(_rendering.prompt_label(row["kind"]))
                            + len(_rendering.prompt_label(row["id"])) > room):
                        continue
                full = c.execute("SELECT * FROM memories WHERE rowid=?", [row["rowid"]]).fetchone()
                if injectable(m := Memory.from_row(full)):
                    yield m

        with self._snapshot() as c:
            active, aparams = self._active_sql()
            active += " AND m.source IS NOT ?"
            aparams.append(_capture.NATIVE)
            _, scopes = self._scope_filter(scope, inherit)
            shadow = self.user_fallback_keys(scopes, profile_user_scope)
            if shadow:
                fallback, params = self._shared_user_fallback_sql(shadow)
                active += " AND " + fallback
                aparams.extend(params)
            prompt_only = tuple(exclude_kinds or ()) == ("episode", "candidate")
            if exclude_kinds and not prompt_only:
                active += f" AND m.kind NOT IN ({','.join('?' * len(exclude_kinds))})"
                aparams.extend(exclude_kinds)

            support = support_reader(self, self._read_time())
            hits, parents = [], {}
            if query:
                matches = self.recall(query, scope=scope, inherit=inherit, k=50, shadowed_user_keys=shadow,
                                      exclude_kinds=exclude_kinds, touch=False)
                parents = {m.id: via for m in matches if (via := getattr(m, "_context_of", None))}
                strong = self.abstain_weak(query, matches, scope=scope, inherit=inherit)
                hits = [m for m in strong if injectable(m)]
                if not hits:
                    fragments[0] += "\n" + _rendering.NO_MATCH_NOTE

            # Pack in characters so each short line doesn't pay for a partially used token.
            remaining = budget_tokens * 4 - len(fragments[0]) - len(closing)
            fill("standing", "Standing profile", candidates(c, True))
            fill("relevant", "Relevant to task", hits)
            if include_background:
                background = candidates(c, False)
                if self.native_dialogue and "episode" not in (exclude_kinds or ()):
                    rows = self.recall("", scope=scope, inherit=inherit, k=200, shadowed_user_keys=shadow,
                                       exclude_kinds=exclude_kinds, touch=False)
                    background = (m for m in rows if injectable(m))
                fill("background", "Background" if chosen else "", background)

        if not chosen:
            return ""
        if touch:
            self._touch(list(chosen))
        return "".join(fragments) + closing

    def find(self, content: str, *, scope: str | None = None, exclude_kinds: Sequence[str] = (),
             prefer_source: str | None = None) -> Memory | None:
        """Find the newest active match, checking a preferred source first if supplied."""
        active, aparams = self._active_sql("m")
        sql = f"SELECT * FROM memories m WHERE content_hash IN (?,?) AND {active}"
        params: list[Any] = [T.content_hash(content), T.legacy_sync_hash(content), *aparams]
        if scope:
            sql += " AND scope=?"
            params.append(scope.strip("/"))
        if exclude_kinds:
            sql += f" AND kind NOT IN ({','.join('?' * len(exclude_kinds))})"
            params.extend(exclude_kinds)
        sql += " ORDER BY "
        if prefer_source is not None:
            sql += "(source IS ?) DESC, "
            params.append(prefer_source)
        with self._lock:
            self._ensure_fresh()
            rows = self._conn.execute(sql + "updated_at DESC", params)
            return next((Memory.from_row(r) for r in rows if T.same_fact(r["content"], content)), None)

    def feedback(self, memory_id: str, helpful: bool, *, step: float = 0.1, by: str | None = None,
                 verified: bool = False, outcome: str | None = None, agent: str | None = None,
                 session: str | None = None, where: str | None = None,
                 trusted_by: bool = True) -> dict[str, Any]:
        """Record backward-compatible helpful feedback plus an optional outcome.

        ``agent`` and ``session`` must come from trusted context (the host, not the model or an MCP
        argument); they feed the distinct-reporter counts. Without them, feedback still counts and
        confirms, but adds no distinct-reporter strength. ``by`` is display/verification only;
        pass ``trusted_by=False`` when it came from the caller, so it can never mark a memory verified."""
        outcome = outcome or ("helped" if helpful else "stale")
        # Caller-supplied identities land in meta: scrub them like any other stored text.
        # Non-strings are dropped, never stored as-is.
        by, agent, session, where = (_secrets.redact_secrets(v)[0] if isinstance(v, str) else None
                                     for v in (by, agent, session, where))
        if outcome not in {"helped", "stale", "wrong_here"}:
            raise ValueError("outcome must be helped, stale, or wrong_here")
        delta = step if outcome == "helped" else (-step if outcome == "stale" else 0.0)
        now = self.clock()
        with self._write() as c:
            row = c.execute("SELECT importance, meta FROM memories WHERE id=?", [memory_id]).fetchone()
            if row is None:
                raise KeyError(f"no memory {memory_id!r}")
            try:
                meta = json.loads(row["meta"] or "{}")
                if not isinstance(meta, dict): meta = {}
            except (ValueError, TypeError): meta = {}
            key = self._reporter_key(c)
            _t = lambda v: _tag(v, key)
            meta["last_feedback_at"] = now
            counts = meta.get("feedback_outcomes")
            if not isinstance(counts, dict): counts = {}
            meta["feedback_outcomes"] = counts
            counts[outcome] = _count(counts.get(outcome)) + 1
            if outcome == "helped":
                meta["helpful_count"] = _count(meta.get("helpful_count")) + 1
                meta["last_confirmed_at"] = now
                meta.pop("stale_count", None)  # fresh confirmation clears the confirm? prompt
                add_identity(meta, "helped_agents", _t(agent))
                add_identity(meta, "helped_sessions", _t(session))
                if verified or (trusted_by and by == "human"):  # an untrusted caller name never verifies
                    meta["verified_at"] = now
                    if by: meta["verified_by"] = by
            elif outcome == "stale":
                meta["stale_count"] = _count(meta.get("stale_count")) + 1
                meta["unhelpful_count"] = _count(meta.get("unhelpful_count")) + 1
            else:
                # Keyed by the reporting scope, then agent: "wrong here" is local, never global.
                if not isinstance(meta.get("wrong_here"), dict): meta["wrong_here"] = {}
                # Hashed (strength.tag), so a shared memory never reveals who reported or from where.
                place = meta["wrong_here"].get(_t(where))
                if not isinstance(place, dict): place = meta["wrong_here"][_t(where)] = {}
                place[_t(agent)] = now
                _bound_reports(meta["wrong_here"])
            c.execute("UPDATE memories SET importance=min(1.0,max(0.0,importance+?)), meta=? WHERE id=?", [delta, json.dumps(meta, sort_keys=True), memory_id])
        m = self.get(memory_id)
        return {"id": memory_id, "importance": round(m.importance, 3), "flagged": m.importance <= 0.1,
                "helpful_count": _count((m.meta or {}).get("helpful_count")), "verified_at": (m.meta or {}).get("verified_at"),
                "outcome": outcome, "stale_count": _count((m.meta or {}).get("stale_count"))}

    def resolve_conflict(self, keep_id: str, other_id: str, *, action: str = "keep",
                         allowed: Callable[[str], bool] | None = None) -> dict[str, Any]:
        """Resolve a conflict pair by keeping one memory (superseding the other) or dismissing the pair."""
        if keep_id == other_id:
            raise ValueError("conflict resolution needs two different memories")
        if action not in ("keep", "dismiss"):
            raise ValueError(f"unknown conflict action {action!r}")
        with self._write():
            m_keep, m_other = self.get(keep_id), self.get(other_id)
            now = self.clock()
            for m in (m_keep, m_other):
                if (m is None or m.retired or (m.expires_at is not None and m.expires_at <= now)
                        or (allowed is not None and not allowed(m.scope))):
                    raise KeyError("both memories must be active and different")
            if m_keep.scope != m_other.scope:
                raise ValueError("memories are in different scopes")
            if action == "dismiss":
                return {"action": "dismiss", "dismissed": self.dismiss_conflict(keep_id, other_id)}
            ok = self.supersede(other_id, keep_id)
            return {"action": "keep", "kept": keep_id, "superseded": other_id, "changed": ok}

    def conflicts(self, scope: str | Sequence[str] | None = None, *, limit: int = 20,
                  low: float = 0.3, high: float = 0.9,
                  allowed: Callable[[str], bool] | None = None) -> list[dict[str, Any]]:
        """Pairs of active memories that talk about the same thing but differ: likely contradictions or
        stale facts to resolve with a key, update, or forget. Lexical overlap between ``low`` and ``high``."""
        if limit <= 0:
            return []
        pairs, _ = self.conflict_page(scope, limit=limit, low=low, high=high, allowed=allowed)
        return [{"similarity": score, "newer": newer.to_dict(compact=True),
                 "older": older.to_dict(compact=True)} for score, newer, older in pairs]

    def conflict_page(self, scope: str | Sequence[str] | None = None, *, limit: int = 20, offset: int = 0,
                      low: float = 0.3, high: float = 0.9, allowed: Callable[[str], bool] | None = None,
                      matches: Callable[[Memory], bool] | None = None) -> tuple[list[tuple[float, Memory, Memory]], int]:
        """Return (score, newer, older) rows and the matching pair count among the latest 2,000 memories.
        A match on either side keeps the pair. Apply scope permissions before choosing candidates."""
        if type(limit) is not int or limit < 0 or type(offset) is not int or offset < 0:
            raise ValueError("limit and offset must be nonnegative integers")
        active, aparams = self._active_sql("m")
        scope_sql, sparams = self._scope_filter(scope, False)
        if allowed is not None:
            ok = [r[0] for r in self._q(
                f"SELECT DISTINCT m.scope FROM memories m WHERE {active} AND {scope_sql}", [*aparams, *sparams])
                  if allowed(r[0])]
            if not ok:
                return [], 0
            scope_sql, sparams = "m.scope IN (SELECT value FROM json_each(?))", [json.dumps(ok)]
        rows = self._q(
            f"SELECT * FROM memories m WHERE {active} AND {scope_sql} AND m.kind != 'episode' "
            "ORDER BY m.updated_at DESC, m.scope, m.rowid LIMIT 2000",
            [*aparams, *sparams],
        )
        by_scope: dict[str, list[int]] = {}
        by_key: dict[str, int] = {}
        matched = 0
        for i, r in enumerate(rows):
            by_scope.setdefault(r["scope"], []).append(i)
            if key := r["key"]:
                by_key[key] = by_key.get(key, 0) | (1 << i)
            if matches is None or matches(Memory.from_row(r)):
                matched |= 1 << i
        if not matched:
            return [], 0
        indexes = {r["id"]: i for i, r in enumerate(rows)}
        dismissed: dict[int, int] = {}
        for a, b in self._dismissed_conflicts(indexes):
            newer, older = sorted((indexes[a], indexes[b]))
            dismissed[newer] = dismissed.get(newer, 0) | (1 << older)

        def scored_groups(idxs: list[int]) -> Iterator[tuple[float, int, int]]:
            # Each bit identifies one of the 2000 rows, newest first. Group older rows by
            # shared term count and size so a common phrase can score thousands of pairs at once.
            postings: dict[str, int] = {}
            sizes: dict[int, int] = {}
            seen = 0
            for k in reversed(idxs):
                bit = 1 << k
                terms = T.term_set(rows[k]["content"])
                shared = {0: seen}
                for term in terms:
                    matches = postings.get(term, 0)
                    postings[term] = matches | bit
                    if not matches:
                        continue
                    # Move a row up one bucket per matching term, highest counts first.
                    for n in sorted(shared, reverse=True):
                        overlap = shared[n] & matches
                        if overlap:
                            shared[n] ^= overlap
                            if not shared[n]:
                                del shared[n]
                            shared[n + 1] = shared.get(n + 1, 0) | overlap
                for n, group in shared.items():
                    if n < 2:
                        continue
                    for size, mask in sizes.items():
                        eligible = group & mask
                        if not eligible:
                            continue
                        score = n / (size + len(terms) - n)
                        if low <= score < high:
                            yield round(score, 3), k, eligible
                seen |= bit
                sizes[len(terms)] = sizes.get(len(terms), 0) | bit

        # Keep older IDs packed for each (rounded score, newer row). A dense
        # tie can cover millions of pairs. Count and skip whole groups at once.
        ranked: dict[float, dict[int, int]] = {}
        total = 0
        for idxs in by_scope.values():
            if len(idxs) < 2:
                continue
            for score, i, eligible in scored_groups(idxs):
                eligible &= ~(by_key.get(rows[i]["key"], 0) | dismissed.get(i, 0))
                if not matched & (1 << i):
                    eligible &= matched
                if eligible:
                    group = ranked.setdefault(score, {})
                    group[i] = group.get(i, 0) | eligible
                    total += eligible.bit_count()

        pairs = []
        if not limit or offset >= total:
            return pairs, total
        for score in sorted(ranked, reverse=True):
            for i, eligible in sorted(ranked[score].items()):
                if offset >= (count := eligible.bit_count()):
                    offset -= count
                    continue
                while eligible:
                    first = eligible & -eligible
                    eligible ^= first
                    if offset:
                        offset -= 1
                        continue
                    k = first.bit_length() - 1
                    pairs.append((score, Memory.from_row(rows[i]), Memory.from_row(rows[k])))
                    if len(pairs) == limit:
                        return pairs, total
        return pairs, total

    _LOCAL_KEYS_DDL = "CREATE TABLE IF NOT EXISTS local_keys (name TEXT PRIMARY KEY, value BLOB NOT NULL)"

    def _reporter_key(self, c) -> bytes:
        """This database's secret for hashing feedback reporters; created once, never exported."""
        c.execute(self._LOCAL_KEYS_DDL)
        row = c.execute("SELECT value FROM local_keys WHERE name='reporter'").fetchone()
        if row is not None:
            return bytes(row[0])
        key = os.urandom(32)
        c.execute("INSERT INTO local_keys (name, value) VALUES ('reporter', ?)", [key])
        return key

    def reporter_tag(self, value: str | None) -> str:
        """The stored tag for a reporter id (agent, session or scope) in this database."""
        with self._write() as c:
            return _tag(value, self._reporter_key(c))

    @staticmethod
    def _save_review_marks(c: sqlite3.Connection, marks: Iterable[tuple[str, str]]) -> None:
        marks = set(marks)
        if marks:
            c.execute("CREATE TABLE IF NOT EXISTS review_marks (id TEXT, scope TEXT, PRIMARY KEY (id, scope))")
            c.executemany("INSERT OR IGNORE INTO review_marks VALUES (?, ?)", sorted(marks))

    @staticmethod
    def _review_marks(c: sqlite3.Connection, ids: Iterable[str]) -> set[tuple[str, str]]:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='review_marks' AND type='table'").fetchone():
            return set()
        ids = list(set(ids))
        out = set()
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            out.update(tuple(r) for r in c.execute(
                f"SELECT id, scope FROM review_marks WHERE id IN ({','.join('?' * len(batch))})", batch))
        return out

    def review_marks(self, ids: Iterable[str]) -> set[tuple[str, str]]:
        with self._lock:
            self._ensure_fresh()
            return self._review_marks(self._conn, ids)

    def _write_pending_review(self, c: sqlite3.Connection, mem: Memory, pending: dict[str, Any]) -> None:
        c.execute("DELETE FROM vectors WHERE memory_id=?", [mem.id])
        c.execute("DELETE FROM relations WHERE evidence_id=?", [mem.id])
        if (mem.kind, mem.tags, mem.meta, mem.importance, mem.expires_at) == (
                pending["kind"], pending["tags"], pending["meta"], pending["importance"], pending["expires_at"]):
            return
        c.execute("UPDATE memories SET kind=?, tags=?, meta=?, importance=?, expires_at=? WHERE id=?",
                  [pending["kind"], " ".join(pending["tags"]), json.dumps(pending["meta"], sort_keys=True),
                   pending["importance"], pending["expires_at"], mem.id])

    def dismiss_conflict(self, id_a: str, id_b: str) -> bool:
        """Record that two memories do not conflict. False when the pair was already dismissed."""
        from . import dismissals

        return dismissals.record(self, id_a, id_b)

    def conflict_dismissed(self, id_a: str, id_b: str) -> bool:
        """Check one pair, including a dismissal that left both memory revisions intact."""
        with self._snapshot():
            dismissed = self._dismissal_reader()
            return dismissed(id_a, id_b)

    def _dismissal_reader(self) -> Callable[[str, str], bool]:
        """Check only actual disagreements, inside the caller's snapshot."""
        if not self._q("SELECT 1 FROM sqlite_master WHERE type='table' AND name='conflict_dismissals'"):
            return lambda a, b: False

        def dismissed(a, b):
            row = self._conn.execute("SELECT 1 FROM conflict_dismissals WHERE a=? AND b=?", _pair(a, b))
            return row.fetchone() is not None

        return dismissed

    def _dismissed_conflicts(self, ids) -> Iterator[tuple[str, str]]:
        with self._snapshot() as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='conflict_dismissals'").fetchone():
                return
            # Seek on the leading column of the pair index. Testing both with IN can
            # make SQLite probe the full Cartesian product of up to 2,000 IDs.
            for a, b in conn.execute("SELECT a, b FROM conflict_dismissals WHERE a IN (SELECT value FROM json_each(?))",
                                     [json.dumps(list(ids))]):
                if b in ids:
                    yield a, b

    # ------------------------------------------------------------------ admin
    # --------------------------------------------------------------- entities
    @staticmethod
    def _discard_content_indexes(c: sqlite3.Connection, memory_id: str, old_content: str) -> None:
        """Invalidate derived data when a peer edits the text of an existing id in place."""
        # A pending job identifies the owning profile. Completion rechecks the text.
        c.execute("DELETE FROM vectors WHERE memory_id=?", [memory_id])
        c.execute("DELETE FROM relations WHERE evidence_id=?", [memory_id])
        # Retain manually attached links independent of the old text.
        for entity in _entities.extract(old_content):
            c.execute("DELETE FROM memory_entities WHERE memory_id=? AND entity_key=? AND explicit<=?",
                      [memory_id, entity.key, int(entity.explicit)])
            c.execute("DELETE FROM entities WHERE key=? AND NOT EXISTS"
                      " (SELECT 1 FROM memory_entities me WHERE me.entity_key=entities.key)", [entity.key])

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
        """Rebuild inferred links while preserving explicit links on surviving records."""
        count = 0
        with self._write() as c:
            c.execute("DELETE FROM memory_entities WHERE NOT explicit OR NOT EXISTS"
                      " (SELECT 1 FROM memories m WHERE m.id=memory_entities.memory_id AND m.deleted_at IS NULL)")
            c.execute("DELETE FROM entities WHERE NOT EXISTS"
                      " (SELECT 1 FROM memory_entities me WHERE me.entity_key=entities.key)")
            rows = c.execute("SELECT id, content, updated_at FROM memories WHERE deleted_at IS NULL")
            for count, r in enumerate(rows, 1):
                self._link_entities(c, r["id"], r["content"], r["updated_at"])
            # A manually weighted link may also be extracted from the text.
            c.execute("UPDATE entities SET mentions=(SELECT count(*) FROM memory_entities me"
                      " WHERE me.entity_key=entities.key) WHERE explicit")
            entities = c.execute("SELECT count(*) FROM entities").fetchone()[0]
        return {"memories": count, "entities": entities}

    # -------------------------------------------------------------- relations
    def _relation_sql(self, scope: str | Sequence[str] | None, inherit: bool,
                      predicates: Sequence[str] | None, *, shadowed_user_keys: Sequence[str] = ()) -> tuple[str, list[Any]]:
        active, aparams = self._active_sql("m")
        scope_sql, sparams = self._scope_filter(scope, inherit, shadowed_user_keys=shadowed_user_keys)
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
        where, params = self._relation_sql(None, False, predicates)
        if not where:
            return []
        scope_sql, scopes = self._scope_filter(scope, inherit)
        select = (
            "SELECT r.id, r.scope, r.subject, r.predicate, r.object, r.evidence_id, r.origin, r.created_at"
            f" FROM relations r JOIN memories m ON m.id=r.evidence_id WHERE {where}"
        )
        # SQLite can merge ordered index walks and stop at LIMIT. The scope filter
        # deduplicates overlapping chains and the join requires r.scope=m.scope.
        # Keep large lists within SQLite's compound SELECT and parameter limits.
        if 1 <= len(scopes) <= 16:
            sql = " UNION ALL ".join([select + " AND r.scope=? AND r.subject >= ''"] * len(scopes))
            args = [value for name in scopes for value in (*params, name)]
        else:
            sql = f"{select} AND {scope_sql}"
            args = [*params, *scopes]
        try:
            rows = self._q(sql + " ORDER BY predicate, subject, object, evidence_id LIMIT ?", [*args, limit])
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower() and "relations" in str(exc).lower():
                return []  # a read-only store opened before the relations migration can still serve recall
            raise
        return [dict(r) for r in rows]

    def relation_evidence(self, scope: str | Sequence[str] | None, predicates: Sequence[str], *,
                          inherit: bool = True, limit: int = 24,
                          shadowed_user_keys: Sequence[str] = ()) -> list[tuple[Memory, dict[str, Any]]]:
        """Live evidence rows backing relations of ``predicates``, in a deterministic order.

        Trust is deliberately not applied here: packet building must see blocked rows too so it can
        account for them in its drops.
        """
        limit = max(0, min(200, int(limit)))
        if not limit:
            return []
        where, params = self._relation_sql(scope, inherit, predicates, shadowed_user_keys=shadowed_user_keys)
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
        scanned = inserted = 0
        with self._write() as c:
            # Reading under the same lock prevents a concurrent forget from
            # being followed by reinsertion of the deleted row's relation.
            active, aparams = self._active_sql("m")
            now = self.clock()
            for r in c.execute(f"SELECT * FROM memories m WHERE m.kind != 'episode' AND {active}", aparams):
                scanned += 1
                mem = Memory.from_row(r)
                inserted += int(self._link_relations(c, mem.id, mem.scope, mem.kind, mem.content,
                                                     mem.meta, mem.source, now))
            return {"scanned": scanned, "inserted": inserted,
                    "relations": c.execute("SELECT count(*) FROM relations").fetchone()[0]}

    def unique_peers(self, anchor: Memory, *, shadowed_user_keys: Sequence[str] = ()) -> Iterator[Memory]:
        """Other end of an unambiguous entity link among active durable rows in the same scope."""
        active, params = self._active_sql('m')
        fallback, fallback_params = self._shared_user_fallback_sql(shadowed_user_keys if anchor.scope == "user" else ())
        keys = self._q('SELECT entity_key FROM memory_entities WHERE memory_id=? '
                       'ORDER BY weight DESC, entity_key LIMIT 4', [anchor.id])
        seen = set()
        for key in keys:
            # Only two endpoints qualify; stop looking as soon as a third exists.
            rows = self._q(f'SELECT m.* FROM memory_entities me JOIN memories m ON m.id=me.memory_id '
                           f'WHERE me.entity_key=? AND m.scope=? AND {active} AND {fallback} '
                           "AND m.kind NOT IN ('episode', 'candidate') LIMIT 3",
                           [key[0], anchor.scope, *params, *fallback_params])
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
        sparse = False
        for i in range(0, len(head), 500):
            chunk = [m.id for m in head[i:i + 500]]
            sql = ("SELECT me.memory_id, me.entity_key FROM memory_entities me"
                   f" WHERE me.memory_id IN ({','.join('?' * len(chunk))})")
            # Probe at most 65 index entries across all keys, before filtering for
            # visibility. The uncorrelated subquery runs once, even for a dense key.
            if len(head) == len(chunk):
                sql = (f"WITH head AS ({sql}) SELECT head.*, (SELECT count(*) FROM ("
                       "SELECT 1 FROM memory_entities INDEXED BY ix_me_entity"
                       " WHERE entity_key IN (SELECT entity_key FROM head) LIMIT 65)) FROM head")
            rows = self._q(sql, chunk)
            if rows and len(head) == len(chunk) and rows[0][2] <= 64:
                if rows[0][2] == len(rows):  # Every link already belongs to a head memory.
                    return scored
                sparse = True
            for r in rows:
                links.setdefault(r[0], []).append(r[1])
        cands = [(key, m.score or 0.0) for m in head for key in links.get(m.id, ())]
        found = sorted({key for key, _ in cands})
        if not found:
            return scored
        # Mentions and explicitness come from readable links only (the
        # entities table is database-wide). CROSS JOIN and the "+" make SQLite walk
        # the readable memories and look up each one's links; left to itself it probes every readable
        # memory once per key, and starting from the keys would also pay for unreadable rows.
        explicit = "me.explicit" if self._link_explicit else "0"
        scan = (" FROM memories m CROSS JOIN memory_entities me ON me.memory_id=m.id"
                f" WHERE +me.entity_key IN ({','.join('?' * len(found))}) AND {base_where}")
        select = f"SELECT me.memory_id, me.entity_key, me.weight, {explicit} AS explicit"
        sql = select + scan
        params = [*found, *base_params]
        top = scored[0].score or 1.0
        # A short prefix gives a lower bound on readable mentions. Skip an
        # inferred edge only if even weight 1 cannot reach the cutoff. Use
        # the scoring expression itself so ties survive (16 by default).
        peak = max(0.0, max(sc for _, sc in cands)) * w.entity_hop
        cutoff = next((count for count in range(2, 65)
                       if peak * (1.0 / math.log2(count)) < top * 0.05), None)
        if cutoff is not None and len(params) < 499 and self._link_explicit and len(found) * cutoff <= 64:
            # LIMIT 0 skips the readable scan only when every key is common and
            # no explicit link exists anywhere. Even a hidden link falls back
            # to the original scan and tie order, in the same SQLite snapshot.
            sql = ("WITH common AS (SELECT entity_key FROM (SELECT me.entity_key" + scan + " LIMIT 64)"
                   " GROUP BY entity_key HAVING count(*) >= ?) " + sql +
                   " AND (me.explicit OR +me.entity_key NOT IN (SELECT entity_key FROM common))"
                   " LIMIT CASE WHEN (SELECT count(*) FROM common)=?"
                   " AND EXISTS (SELECT 1 FROM sqlite_master WHERE name='ix_me_explicit')"
                   " AND NOT EXISTS (SELECT 1 FROM memory_entities WHERE explicit"
                   " AND entity_key IN (SELECT entity_key FROM common)) THEN 0 ELSE -1 END")
            params = [*params, cutoff, *params, len(found)]
        elif cutoff is not None and len(params) < 500:
            sql += (f" AND ({explicit} OR +me.entity_key NOT IN ("
                    "SELECT entity_key FROM (SELECT me.entity_key" + scan + " LIMIT 64)"
                    " GROUP BY entity_key HAVING count(*) >= ?))")
            params = [*params, *params, cutoff]
        if sparse:
            linked = self._q(select + " FROM memory_entities me INDEXED BY ix_me_entity"
                             " CROSS JOIN memories m ON m.id=me.memory_id"
                             f" WHERE me.entity_key IN ({','.join('?' * len(found))}) AND {base_where}"
                             " ORDER BY me.entity_key", [*found, *base_params])
        else:
            linked = self._q(sql, params)
        mentions = Counter(r["entity_key"] for r in linked)
        stated = {r["entity_key"] for r in linked if r["explicit"]}
        for key, sc in cands:
            if key in stated or mentions[key] >= w.entity_min_mentions:
                anchors[key] = max(anchors.get(key, 0.0), sc)
        if not anchors:
            return scored
        by_id = {m.id: m for m in scored}
        best: dict[str, tuple[float, str]] = {}
        for r in linked:
            ek = r["entity_key"]
            if ek not in anchors:
                continue
            spec = 1.0 if r["explicit"] else 1.0 / math.log2(max(2, mentions[ek]))
            cand = anchors[ek] * w.entity_hop * min(1.0, float(r["weight"])) * spec
            prev = best.get(r["memory_id"])
            if prev is None or cand > prev[0]:
                best[r["memory_id"]] = (cand, ek)
        hops = {mid: hit for mid, hit in best.items() if mid not in by_id and hit[0] >= top * 0.05}
        # A stable score sort inherits the readable scan's order, which depends on
        # SQLite's chosen memories index. Recover that order only for actual ties.
        if sparse and len({score for score, _ in hops.values()}) < len(hops):
            hops = {r[0]: hops[r[0]] for r in self._q(sql, params) if r[0] in hops}
        # Capped like every other channel (an entity can link thousands of rows), best first; plus any
        # linked row that corrects one already in the results, so that one is still ranked below it.
        wanted = sorted(hops, key=lambda mid: -hops[mid][0])[:max(w.candidates, k * 3)]
        fixes = [mid for m in scored for mid in _corrections(m)]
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
                fixes.extend(_corrections(mem))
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
        found: dict[str, Memory] = {}
        if missing:
            # Without ANALYZE, SQLite can scan the whole scope for an IN list.
            # At most 20 replies need a primary-key lookup.
            sql = f"SELECT m.* FROM memories m WHERE m.id=? AND {base_where} AND m.source IS NOT ?"
            for mid in missing:
                rows = self._q(sql, [mid, *base_params, _capture.NATIVE])
                if rows:
                    found[mid] = Memory.from_row(rows[0])
            if self.native_dialogue:
                ids = f"m.id IN ({','.join('?' * len(missing))})"
                found.update((m.id, m) for m in self.native_dialogue.read(
                    f"{ids} AND {base_where}", [*missing, *base_params], limit=len(missing)))
        for mid, (cand, via) in best.items():
            mem = by_id.get(mid)
            if mem is None:
                if mid not in found:
                    continue
                mem = found[mid]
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
        with self._lock:
            # A previous attempt to open a replacement file may have closed _conn.
            self._ensure_fresh()
            standalone = not self._conn.in_transaction
            with self._snapshot() as c:
                return self._stats(c, allowed, standalone)

    def _stats(self, c: sqlite3.Connection, allowed: Callable[[str], bool] | None,
               standalone: bool) -> dict[str, Any]:
        now = self.clock()
        # Skip whole unreadable scopes before fetching memory rows. Bound the
        # index seeks and SQL parameters, falling back to filtering groups.
        stored = None
        where = ""
        readable = None
        params: list[Any] = [now]
        if allowed is not None and c.execute("SELECT 1 FROM sqlite_master WHERE name='ix_mem_hash'").fetchone():
            stored = self._stored_scopes(c, 512)
            if stored is not None:
                readable = [scope for scope in stored if allowed(scope)]
                if not readable:
                    where = " WHERE 0"
                elif len(readable) < len(stored):
                    where = " WHERE scope IN (" + ",".join("?" * len(readable)) + ")"
                    params.extend(readable)
        # Recheck grants above even on a hit. Never publish totals from a transaction
        # that could roll back, or when the readable scope set was too large to bound.
        slot = None
        if standalone and readable is not None and c.execute(
                "SELECT 1 FROM sqlite_master WHERE name='ix_mem_expiry'").fetchone():
            slot = (c.total_changes, c.execute("PRAGMA data_version").fetchone()[0],
                    c.execute("PRAGMA schema_version").fetchone()[0], tuple(readable))
            if self._last_totals and self._last_totals[0] == slot:
                _, previous, totals = self._last_totals
                # The clock can move in either direction without a database change.
                if not c.execute("SELECT 1 FROM memories WHERE expires_at > ? AND expires_at <= ? LIMIT 1",
                                 sorted((previous, now))).fetchone():
                    return self._stats_result(*totals)
        rows = self._q(
            "SELECT scope, count(*) total,"
            " sum(superseded_by IS NULL AND deleted_at IS NULL AND (expires_at IS NULL OR expires_at > ?)) active,"
            " sum(superseded_by IS NOT NULL) superseded, sum(deleted_at IS NOT NULL) deleted,"
            f" sum(superseded_by IS NULL AND deleted_at IS NULL) live FROM memories{where} GROUP BY scope",
            params,
        )
        if allowed is not None and stored is None:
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
        totals = ({**row, "vectors": vecs, "entities": ents, "links": links}, scopes)
        if slot is not None:
            self._last_totals = slot, now, totals
        return self._stats_result(*totals)

    def _stats_result(self, counts, scopes):
        return {"path": str(self.path), **counts,
                "embedder": self.embedder.name if self.embedder else None, "scopes": dict(scopes)}

    def retrieval_multipliers(self) -> dict[str, float]:
        """Return current per-store hybrid multipliers; omitted channels use 1."""
        with self._lock:
            self._ensure_fresh()
            if not self._local_ranking:
                return {}
            return _retrieval_feedback.multipliers(self._q("SELECT channel, adjustment FROM retrieval_weights"))

    def record_retrieval_feedback(self, *, used: Sequence[Memory] = (),
                                  corrected: Sequence[Memory] = ()) -> int:
        """Credit trusted reports using original live recall results from `explain=True`."""
        if not self.adaptive_retrieval:
            raise ValueError("adaptive retrieval must be enabled to record ranking feedback")
        return _retrieval_feedback.record(self, used, corrected)

    def consolidate_batch(self, *, limit: int = 16, time_budget_s: float = 0.05) -> dict[str, int | bool]:
        """Process one resumable idle slice without invoking an embedder or changing claims."""
        return _consolidation.batch(self, limit=limit, time_budget_s=time_budget_s)

    def run_idle_consolidation(self, stop: threading.Event, is_idle: Callable[[], bool], *,
                               poll_s: float = 0.25) -> None:
        """Run on a host-owned worker thread; check host idleness between SQLite slices."""
        if not 0 < poll_s <= 60:
            raise ValueError("poll_s must be positive and at most 60")
        while not stop.is_set():
            if is_idle():
                try:
                    self.consolidate_batch()
                except sqlite3.OperationalError as exc:
                    code = getattr(exc, "sqlite_errorcode", None)
                    if ((code is not None and code & 0xff not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED))
                            or (code is None and str(exc) not in ("database is locked", "database table is locked"))):
                        raise
            stop.wait(poll_s)

    def consolidation_conflicts(self, scope: str | Sequence[str], *, limit: int = 64) -> list[tuple[str, str]]:
        """Return active same-scope candidate conflicts for review, not resolved corrections."""
        return _consolidation.conflicts(self, scope, limit)

    def maintain(self, *, purge_deleted_days: float = 30.0, vacuum: bool = False) -> dict[str, int]:
        """Hard-delete expired and long-soft-deleted memories; optimize the indexes."""
        now = self.clock()
        with self._write() as c:
            doomed = c.execute(
                "SELECT id, expires_at IS NOT NULL AND expires_at <= ? FROM memories"
                " WHERE expires_at <= ? OR deleted_at <= ?", [now, now, now - purge_deleted_days * DAY],
            ).fetchall()
            expired = sum(r[1] for r in doomed)
            purged = len(doomed) - expired
            if doomed:
                self._hard_delete(c, (r[0] for r in doomed), cascade=False)
            else:
                c.execute("DELETE FROM entities WHERE NOT EXISTS"
                          " (SELECT 1 FROM memory_entities me WHERE me.entity_key=entities.key)")
            # Sweep orphaned relation text left by earlier releases too.
            orphans = c.execute("DELETE FROM relations WHERE NOT EXISTS"
                                " (SELECT 1 FROM memories m WHERE m.id=relations.evidence_id)").rowcount
            if doomed or orphans:
                self._pending_scrub = True
            else:
                c.execute("INSERT INTO memories_fts(memories_fts) VALUES ('optimize')")
                c.execute("INSERT INTO memories_tri(memories_tri) VALUES ('optimize')")
        if vacuum:
            with self._lock:
                self._conn.execute("VACUUM")
        return {"expired": expired, "purged": purged}

    def pending_embeddings(self, owner: str, batch: int = 32, *, after: str = "", ids: Sequence[str] | None = None,
                           allowed: Callable[[str], bool] | None = None) -> list[tuple[str, str]]:
        id_filter = "" if ids is None else " AND m.id IN (SELECT value FROM json_each(?))"
        params = [] if ids is None else [json.dumps(ids)]
        sql = (
            "SELECT m.id, m.content, m.scope FROM pending_embeddings p JOIN memories m ON m.id=p.memory_id "
            "WHERE p.owner=? AND m.deleted_at IS NULL AND m.superseded_by IS NULL "
            "AND (m.expires_at IS NULL OR m.expires_at>?) "
            f"AND m.kind!='candidate'{id_filter} AND p.memory_id>? ORDER BY p.memory_id LIMIT ?"
        )
        args = [owner, self.clock(), *params]
        # Negative batches slice the full permitted result from the end.
        if allowed is None or batch <= 0:
            rows = self._q(sql, [*args, after, batch])
            return [(r["id"], r["content"]) for r in rows if allowed is None or allowed(r["scope"])][:batch]

        # Page past denied jobs too. Keep callbacks outside _q's lock and
        # grow the page on long denied runs to amortize repeated queries.
        result = []
        limit = min(batch, 1024)
        with self._lock:
            self._ensure_fresh()
            conn = self._conn
            changes = conn.total_changes - self._touch_changes
            version = conn.execute("PRAGMA data_version").fetchone()[0]
            rows = self._q(sql, [*args, after, limit])
        while True:
            for row in rows:
                if allowed(row["scope"]):
                    result.append((row["id"], row["content"]))
                    if len(result) == batch:
                        return result
            if limit == -1 or len(rows) < limit:
                return result
            cursor = rows[-1]["id"]
            limit = min(limit * 2, 1024)
            with self._lock:
                rows = self._q(sql, [*args, cursor, limit])
                # A callback or another writer may have changed the queue.
                # Never combine pages across a reopen, local write or external
                # commit. Fall back once to a single statement to avoid livelock.
                if (self._conn is not conn or conn.total_changes - self._touch_changes != changes
                        or conn.execute("PRAGMA data_version").fetchone()[0] != version):
                    limit = -1
                    rows = self._q(sql, [*args, after, limit])
                    result.clear()

    def queue_own_approved(self, owner: str, profile: str, *,
                           allowed: Callable[[str], bool] | None = None) -> int:
        """Queue approved rows this profile learned that have no vector and no job yet.

        Covers candidates learned before owners were recorded. Rows another profile owns or
        learned are never claimed; rows still in quarantine are never queued."""
        with self._write() as c:
            rows = c.execute(
                "SELECT m.id, m.scope FROM memories m "
                "WHERE m.deleted_at IS NULL AND m.superseded_by IS NULL AND m.kind!='candidate' "
                "AND (m.expires_at IS NULL OR m.expires_at>?) "
                "AND json_extract(m.meta, '$.promoted_by') IS NOT NULL "
                "AND json_extract(m.meta, '$.profile') = ? "
                "AND IFNULL(json_extract(m.meta, '$.embedding_owner'), ?) = ? "
                "AND NOT EXISTS (SELECT 1 FROM vectors v WHERE v.memory_id=m.id) "
                "AND NOT EXISTS (SELECT 1 FROM pending_embeddings p WHERE p.memory_id=m.id)",
                [self.clock(), profile, owner, owner])
            requested = [(r["id"], owner) for r in rows if allowed is None or allowed(r["scope"])]
            return c.executemany("INSERT OR IGNORE INTO pending_embeddings(memory_id, owner) VALUES (?, ?)",
                                 requested).rowcount

    def queue_embedding(self, memory_id: str, owner: str) -> bool:
        """Ask ``owner``'s indexer to embed a row that has no vector yet. Idempotent."""
        with self._write() as c:
            return bool(c.execute(
                "INSERT OR IGNORE INTO pending_embeddings(memory_id, owner) SELECT id, ? FROM memories "
                "WHERE id=? AND deleted_at IS NULL AND NOT EXISTS (SELECT 1 FROM vectors WHERE memory_id=?)",
                [owner, memory_id, memory_id]).rowcount)

    def complete_embeddings(self, owner: str, model: str, vectors: list[tuple[str, str, bytes]], *,
                            allowed: Callable[[str], bool] | None = None) -> None:
        with self._write() as c:
            if allowed is not None:
                vectors = [(mid, content, vec) for mid, content, vec in vectors
                           if (mem := self.get(mid)) is not None and allowed(mem.scope)]
            c.executemany(
                "INSERT OR REPLACE INTO vectors(memory_id, model, vec) "
                "SELECT m.id, ?, ? FROM pending_embeddings p JOIN memories m ON m.id=p.memory_id "
                "WHERE m.id=? AND p.owner=? AND m.content=? AND m.deleted_at IS NULL "
                "AND m.superseded_by IS NULL AND m.kind!='candidate' "
                "AND (m.expires_at IS NULL OR m.expires_at>?)",
                [(model, vec, mid, owner, content, self.clock()) for mid, content, vec in vectors],
            )
            # A row that went back to quarantine keeps its job until it is approved again.
            # Check the queued id directly. Listing all ids with matching content scans
            # the entire store once per vector while holding the write transaction.
            c.executemany("DELETE FROM pending_embeddings WHERE memory_id=? AND owner=? AND EXISTS "
                          "(SELECT 1 FROM memories WHERE id=pending_embeddings.memory_id "
                          "AND kind!='candidate' AND content=?)",
                          [(mid, owner, content) for mid, content, _ in vectors])

    def embed_missing(self, batch: int = 32) -> int:
        """Backfill vectors (after enabling an embedder or an outage)."""
        if not self.embedder:
            raise RuntimeError("no embedder configured (set TERESIS_EMBED)")
        done = 0
        # Profile-owned captures and learned rows are indexed by their Hermes profile.
        unowned = (
            " AND json_extract(m.meta, '$.embedding_owner') IS NULL"
            " AND (json_extract(m.meta, '$.profile') IS NULL OR json_extract(m.meta, '$.promoted_by') IS NULL)"
            " AND NOT EXISTS (SELECT 1 FROM pending_embeddings p WHERE p.memory_id=m.id)"
        )
        after = ""
        retry = False
        while True:
            rows = self._q(
                "SELECT m.id, m.content FROM memories m LEFT JOIN vectors v ON v.memory_id=m.id AND v.model=? "
                "WHERE m.id>? AND v.memory_id IS NULL AND m.deleted_at IS NULL AND m.kind!='candidate'"
                + unowned + " ORDER BY m.id LIMIT ?",
                [self.embedder.name, after, batch],
            )
            if not rows:
                return done
            vecs = _embed.pack_batch(self.embedder.embed([r["content"] for r in rows]), len(rows))
            with self._write() as c:
                written = c.executemany(  # recheck: a row sent back to quarantine meanwhile gets no vector
                    "INSERT OR REPLACE INTO vectors(memory_id, model, vec) SELECT m.id, ?, ? FROM memories m "
                    "WHERE m.id=? AND m.content=? AND m.deleted_at IS NULL AND m.kind!='candidate'" + unowned,
                    [(self.embedder.name, v, r["id"], r["content"]) for r, v in zip(rows, vecs)],
                ).rowcount
            done += max(written, 0)
            # Retry a changed batch once. A continuously edited record must
            # not prevent backfill from reaching the rest of the store.
            retry = written < len(rows) and not retry
            if not retry:
                after = rows[-1]["id"]

    def export(self, *, scope: str | Sequence[str] | None = None, portable: bool = False) -> Iterator[dict[str, Any]]:
        where, params = self._scope_filter(scope, False)
        keys_by_id: dict[str, list[str]] = {}
        query = f"SELECT m.* FROM memories m WHERE {where} ORDER BY m.created_at, m.rowid"
        with ExitStack() as resources:
            with self._lock, ExitStack() as selection:
                self._ensure_fresh()
                c = self._conn
                streaming = bool(self._snapshot_depth)
                # Only reopen ordinary file stores outside a transaction. A separate
                # connection cannot see uncommitted rows or an in-memory database.
                if self._ident and not self.read_only and not streaming and not c.in_transaction:
                    # Keep the small result and its size probe in one snapshot.
                    c = selection.enter_context(self._snapshot())
                    if c.execute(f"SELECT 1 FROM memories m WHERE {where} LIMIT 1 OFFSET 128", params).fetchone():
                        selection.close()
                        c = self._reader()
                        resources.callback(c.close)
                        c.execute("BEGIN")
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='hermes_source_keys'").fetchone():
                    for mid, key in c.execute(
                        f"SELECT h.memory_id, h.key FROM hermes_source_keys h JOIN memories m ON m.id=h.memory_id WHERE {where}",
                        params,
                    ):
                        keys_by_id.setdefault(mid, []).append(key)
                if c is not self._conn:
                    # Copy in rowid order to preserve ties. Sort only the narrow
                    # timestamp index instead of spilling the full payload twice.
                    selected = ""
                    if scope is not None:
                        selected = f"WHERE rowid IN (SELECT m.rowid FROM memories m WHERE {where})"
                    c.execute(f"CREATE TEMP TABLE exported AS SELECT * FROM memories {selected} ORDER BY rowid", params)
                    c.execute("COMMIT")
                    c.execute("CREATE INDEX temp.export_order ON exported(created_at)")
                    rows = c.execute("SELECT * FROM temp.exported ORDER BY created_at, rowid")
                else:
                    cursor = c.execute(query, params)
                    rows = cursor if streaming else cursor.fetchall()
            for row in rows:
                # Each row owns newly decoded tags and metadata. No deep copy needed.
                d = vars(Memory.from_row(row))
                if keys := keys_by_id.get(d["id"]):
                    d["hermes_source_keys"] = keys
                yield _prov.portable_record(d) if portable else d

    def import_(self, records: Iterable[dict[str, Any]]) -> int:
        """Restore an export, preserving ids and history. Learned proposals need local approval."""
        n = 0
        records = list(records)
        tombs = [r for r in records if isinstance(r, dict) and r.get("tombstone")]
        records = [_import_record(r) for r in records
                   if isinstance(r, dict) and not r.get("tombstone")]
        claims: dict[str, str] = {}
        for t in tombs:
            if claim := claim_hash_of(t.get("claim_hash")):
                claims.setdefault(str(t["tombstone"]), claim)
        with self._write() as c:
            marks = {(d["id"], d["scope"]) for d in records
                     if _prov.requires_review(d.get("meta"), d.get("source"))}
            for tomb in tombs:
                marks.update(_prov.tombstone_review_marks(tomb, _tomb_scopes(tomb.get("scope"))))
            marks.update(self._review_marks(c, [d["id"] for d in records]))
            self._save_review_marks(c, marks)
            prune: list[str] = []
            revoked: set[tuple[str, str]] = set()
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
                    portable = Memory(**_prov.portable_record(mem.to_dict()))
                    if local_review := _prov.local_review(mem.meta):
                        if _prov.deletion_covers_review(local_review, revs, rcut):
                            revoked.add((mid, mem.scope))
                    covered_by_cut = rcut is not None and rupd <= rcut
                    covered_by_rev = bool(revs) and (
                        portable.revision in revs or mem.revision in revs
                        or any(h in revs and rupd <= rbounds.get(h, leg_bound)
                               for h in (*mem.legacy_revisions, *portable.legacy_revisions))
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
                _capture.save_source_keys(c, mid, t.get("hermes_source_keys"))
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
                    upd = d["updated_at"]
                    rscope = str(d.get("scope") or "global").strip("/") or "global"
                    t_cut = _cutoff_for_scope(t_cuts, rscope)
                    if t_cut is not None and (t_scope is None or rscope in _tomb_scopes(t_scope)):
                        if upd <= t_cut:
                            continue  # hard-forgotten here: a stale backup must not bring it back
                        self._clear_tombstone_scope_cutoff(c, str(d.get("id")), rscope)
                        # Refresh cached state for any later duplicate record in this same batch.
                        t_cuts = {k: v for k, v in t_cuts.items() if k not in (rscope, "")}
                        state[str(d.get("id"))] = (t_cuts, t_scope, t_revs, t_rbounds, t_fallback)
                d = {**d, "content": _secrets.redact_secrets(d["content"])[0], "meta": dict(d.get("meta") or {})}
                d["meta"].pop("local_review", None)
                successor = d["meta"].pop("local_review_successor", None)
                if successor and successor == d.get("superseded_by"):
                    d.update(superseded_by=None, superseded_at=None)
                if (d["id"], d["scope"]) in marks:
                    d = _prov.pending_review(d)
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
                        new_del = d.get("deleted_at") if local["deleted_at"] is None else None
                        if new_sup or new_del is not None:
                            self._invalidate_episode_successors(c, [d["id"]])
                            c.execute(
                                "UPDATE memories SET superseded_by=COALESCE(superseded_by, ?),"
                                " superseded_at=COALESCE(superseded_at, ?), deleted_at=COALESCE(deleted_at, ?)"
                                " WHERE id=?",
                                [new_sup, d.get("superseded_at") if new_sup else None, new_del, d["id"]],
                            )
                            if (d["id"], d["scope"]) in marks:
                                revoked.add((d["id"], d["scope"]))
                        _capture.save_source_keys(c, d["id"], d.get("hermes_source_keys"))
                    continue
                tags = d.get("tags") or []
                inserted = c.execute(
                    "INSERT OR IGNORE INTO memories (id, scope, kind, key, content, tags, meta, source, importance,"
                    " pinned, content_hash, created_at, updated_at, accessed_at, access_count, expires_at,"
                    " superseded_by, superseded_at, deleted_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        d["id"], d["scope"], d.get("kind", "fact"), d.get("key"), d["content"],
                        " ".join(tags) if isinstance(tags, list) else tags, json.dumps(d.get("meta") or {}),
                        d.get("source"), d.get("importance", 0.5), int(bool(d.get("pinned"))),
                        T.content_hash(d["content"]), d["created_at"], d["updated_at"],
                        d.get("accessed_at"), d.get("access_count", 0), d.get("expires_at"),
                        d.get("superseded_by"), d.get("superseded_at"), d.get("deleted_at"),
                    ],
                ).rowcount
                n += inserted
                if inserted:
                    _capture.save_source_keys(c, d["id"], d.get("hermes_source_keys"))
                    self._link_entities(c, d["id"], d["content"], d.get("updated_at") or self.clock())
                    self._link_relations(c, d["id"], d["scope"], d.get("kind", "fact"), d["content"],
                                         d.get("meta") or {}, d.get("source"), self.clock())
            for mid, scope in marks | revoked:
                row = c.execute("SELECT * FROM memories WHERE id=? AND scope=?", [mid, scope]).fetchone()
                if row is not None:
                    mem = Memory.from_row(row)
                    if (mid, scope) in revoked or not _prov.local_review(mem.meta):
                        self._write_pending_review(c, mem, _prov.pending_review(mem.to_dict(), local=True))
        return n
