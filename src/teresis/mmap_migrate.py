"""Copy the current facts of one owner-selected scope into a fresh native file."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from itertools import zip_longest
from pathlib import Path
from typing import BinaryIO, Callable

from . import clients, hermes_capture, provenance, secrets, threats
from .store import MemoryStore


def _require_writable(source: Path, info: os.stat_result) -> None:
    if not (info.st_mode & 0o222) or not os.access(source, os.W_OK):
        raise PermissionError("publication needs a writable source for the final lock, use --dry-run to inspect")


def _rename_exclusive(staged: Path, destination: Path) -> None:
    from . import _mmap_native

    _mmap_native._rename_exclusive(os.fsencode(staged), os.fsencode(destination))


def _digest(file: BinaryIO, size: int) -> bytes:
    # Same-size edits can share a timestamp on coarse filesystems.
    file.seek(0)
    digest = hashlib.sha256()
    while size:
        chunk = file.read(min(size, 1024 * 1024))
        if not chunk:
            raise RuntimeError("native snapshot changed during verification")
        digest.update(chunk)
        size -= len(chunk)
    return digest.digest()


def _same_snapshot(path: Path, verified: os.stat_result, *, renamed: bool = False) -> bool:
    current = path.lstat()
    # Renaming can change ctime, but must preserve the exact inode and data.
    return (os.path.samestat(verified, current) and current.st_nlink == 1
            and current.st_mode == verified.st_mode and current.st_size == verified.st_size
            and current.st_mtime_ns == verified.st_mtime_ns
            and (renamed or current.st_ctime_ns == verified.st_ctime_ns))


def _publish(source: Path, original: os.stat_result, snapshot: sqlite3.Connection, select: str,
             args: list, staged: Path, destination: Path, output: BinaryIO,
             identity: os.stat_result, digest: bytes, *, before_publish: Callable[[], None] | None = None) -> None:
    """Reserve the writer only for the final check and publication, without changing SQLite."""
    current_file = source.stat()
    if not os.path.samestat(original, current_file):
        raise RuntimeError("SQLite source was replaced during migration")
    _require_writable(source, current_file)
    # A read-only SQLite connection can accept BEGIN IMMEDIATE without actually
    # excluding writers. Open the existing database in rw mode for this lock.
    uri = source.resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as guard:
        guard.execute("BEGIN IMMEDIATE")
        guard.execute("PRAGMA query_only=ON")
        # Compare only this scope. Updates to other profiles, access counters,
        # and unrelated tables should not make a long copy impossible to finish.
        for old, current in zip_longest(snapshot.execute(select, args), guard.execute(select, args)):
            if old is None or tuple(old) != current:
                raise RuntimeError("source facts changed during migration, retry the copy")
        _check_review_marks(guard, args[0], select, args)
        if not os.path.samestat(original, source.stat()):
            raise RuntimeError("SQLite source was replaced during migration")
        directory = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            if _digest(output, identity.st_size) != digest or not _same_snapshot(staged, identity):
                raise RuntimeError("native snapshot changed after verification")
            if before_publish is not None:
                before_publish()
            _rename_exclusive(staged, destination)
            try:
                os.fsync(directory)
                if not os.path.samestat(original, source.stat()):
                    raise RuntimeError("SQLite source was replaced during migration")
                if not _same_snapshot(destination, identity, renamed=True):
                    raise RuntimeError("native destination changed during migration")
            except BaseException:
                if os.path.samestat(identity, destination.lstat()):
                    destination.unlink()
                    os.fsync(directory)
                raise
        finally:
            os.close(directory)


def _validate_scope(scope: str) -> None:
    if not scope or clients.clean_scope(scope) != scope:
        raise ValueError("specify one exact scope, such as global or project/atlas")
    if scope == "hermes" or scope.startswith("hermes/"):
        raise ValueError("cannot move private Hermes scopes into a file without profile isolation")


def _check_review_marks(conn: sqlite3.Connection, scope: str, select: str, args: list) -> None:
    # The table is created lazily and can appear while we stage the copy.
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='review_marks' COLLATE NOCASE AND type='table'").fetchone():
        if conn.execute(f"""SELECT 1 FROM ({select}) AS f JOIN review_marks AS r
                            ON r.id=f.id AND r.scope=? LIMIT 1""", [*args, scope]).fetchone():
            raise ValueError("cannot transfer facts marked for local review")


def _validate_fact(content: str, key: str | None, expiry: float | None, origin: str | None,
                   mid: str, raw_meta: str) -> None:
    if not isinstance(mid, str) or not mid:
        raise ValueError("invalid source fact ID")
    if not isinstance(content, str) or not content.strip() or (key is not None and not isinstance(key, str)):
        raise ValueError("invalid fact text or key")
    if expiry is not None:
        raise ValueError("cannot make expiring facts permanent")
    if origin == hermes_capture.NATIVE:
        raise ValueError("cannot copy profile-bound references")
    try:
        meta = json.loads(raw_meta)
    except (ValueError, TypeError, RecursionError):
        raise ValueError("invalid fact metadata") from None
    if not isinstance(meta, dict) or (origin is not None and not isinstance(origin, str)):
        raise ValueError("invalid fact metadata")
    # Approval is local to the source. A file without a review queue
    # cannot safely receive a proposal as an unconditional fact.
    if provenance.requires_review(meta, origin):
        raise ValueError("cannot transfer facts requiring local review")
    if not provenance.injectable("fact", content, meta, origin, full=True)[0] or secrets.contains_secret(content):
        raise ValueError("unsafe content, no facts copied")
    if key and (secrets.contains_secret(key) or threats.first_threat(key, full=True)):
        raise ValueError("unsafe key, no facts copied")


def _select_facts(store: MemoryStore, conn: sqlite3.Connection, scope: str) -> tuple[str, list, dict]:
    """Validate a single read snapshot. Keep all trust inputs in the final comparison."""
    _validate_scope(scope)
    active, params = store._active_sql()
    select = f"""SELECT m.content, m.key, m.expires_at, m.source, m.id, m.meta FROM memories m
                 WHERE m.scope=? COLLATE BINARY AND m.kind='fact' AND {active} ORDER BY m.rowid"""
    args = [scope, *params]
    _check_review_marks(conn, scope, select, args)
    keys = set()
    count = 0
    for row in conn.execute(select, args):
        _validate_fact(*row)
        key = row[1]
        if key:
            if key in keys:
                raise ValueError("duplicate live key in scope")
            keys.add(key)
        count += 1
    if not count:
        raise ValueError("no active facts in the selected scope")
    other = conn.execute(f"SELECT count(*) FROM memories m WHERE m.scope=? AND m.kind!='fact' AND {active}",
                         args).fetchone()[0]
    summary = {"scope": scope, "facts": count, "other_live_records": other,
               "keyed": len(keys), "fields": ["content", "key"], "verified": False}
    return select, args, summary


def migrate_facts(source: Path, destination: Path, scope: str, *, dry_run: bool = False) -> dict:
    """Leave the source authoritative. Publish only a fully verified, independent snapshot."""
    _validate_scope(scope)
    if destination.suffix != ".teresis":
        raise ValueError("destination must end in .teresis")
    if os.path.lexists(destination):
        raise FileExistsError("destination already exists")
    if not source.is_file():
        raise ValueError("source must be an existing SQLite database")
    original = source.stat()
    if not dry_run:
        _require_writable(source, original)

    with MemoryStore(source, read_only=True, embedder=None, reranker=None) as store, store._snapshot() as conn:
        select, args, summary = _select_facts(store, conn, scope)
        summary["dry_run"] = dry_run
        if dry_run:
            return summary

        count = summary["facts"]
        from .mmap_store import MmapStore
        from ._mmap_native import _stage_migration_log

        # Private sibling directory keeps the data and writer lock together.
        with tempfile.TemporaryDirectory(dir=destination.parent) as folder:
            staged = Path(folder) / "snapshot.teresis"
            _stage_migration_log(os.fsencode(folder),
                                 ((row[0], row[1] or "") for row in conn.execute(select, args)))
            with MmapStore(staged) as native:
                if native.quarantined_bytes or len(native) != count:
                    raise RuntimeError("incomplete native migration log")
                native.checkpoint()
            # Pin this inode through verification, the SQLite wait and rollback.
            with os.fdopen(os.open(staged, os.O_RDWR | os.O_NOFOLLOW), "r+b", buffering=0) as output:
                os.fchmod(output.fileno(), 0o600)
                os.fsync(output.fileno())
                identity = os.fstat(output.fileno())
                digest = _digest(output, identity.st_size)
                with MmapStore(staged, read_only=True) as reader:
                    if reader.quarantined_bytes or len(reader) != count:
                        raise RuntimeError("native snapshot did not reopen cleanly")
                    for i, (content, key, _, _, _, _) in enumerate(conn.execute(select, args), 1):
                        node = reader.get(i)
                        if (node.id != i or node.content != content or node.key != (key or "")
                                or node.superseded_by or node.stale_hops
                                or (key and reader.lookup(key) != i)):
                            raise RuntimeError("native snapshot verification failed")
                _publish(source, original, conn, select, args, staged, destination, output, identity, digest)
        return {**summary, "verified": True}
