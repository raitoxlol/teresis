"""Copy the current facts of one owner-selected scope into a fresh native file."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from . import clients, hermes_capture, secrets, threats
from .store import MemoryStore


def migrate_facts(source: Path, destination: Path, scope: str, *, dry_run: bool = False) -> dict:
    """Leave the source authoritative. Publish only a fully verified, independent snapshot."""
    if not scope or clients.clean_scope(scope) != scope:
        raise ValueError("specify one exact scope, such as global or project/atlas")
    if destination.suffix != ".teresis":
        raise ValueError("destination must end in .teresis")
    if os.path.lexists(destination):
        raise FileExistsError("destination already exists")
    if not source.is_file():
        raise ValueError("source must be an existing SQLite database")

    with MemoryStore(source, read_only=True, embedder=None, reranker=None) as store, store._snapshot() as conn:
        active, params = store._active_sql()
        # Never inherit parent/global rows or resolve profile-bound references.
        select = f"""SELECT m.content, m.key, m.expires_at, m.source FROM memories m
                     WHERE m.scope=? AND m.kind='fact' AND {active} ORDER BY m.rowid"""
        args = [scope, *params]
        keys = set()
        count = 0
        for content, key, expiry, origin in conn.execute(select, args):
            if not isinstance(content, str) or not content.strip() or (key is not None and not isinstance(key, str)):
                raise ValueError("invalid fact text or key")
            if expiry is not None:
                raise ValueError("cannot make expiring facts permanent")
            if origin == hermes_capture.NATIVE:
                raise ValueError("cannot copy profile-bound references")
            if key and key in keys:
                raise ValueError("duplicate live key in scope")
            if key:
                keys.add(key)
            for field in (content, key or ""):
                if secrets.contains_secret(field) or threats.first_threat(field):
                    raise ValueError("unsafe content or key, no facts copied")
            count += 1
        if not count:
            raise ValueError("no active facts in the selected scope")
        other = conn.execute(f"SELECT count(*) FROM memories m WHERE m.scope=? AND m.kind!='fact' AND {active}",
                             args).fetchone()[0]
        summary = {"scope": scope, "facts": count, "other_live_records": other,
                   "keyed": len(keys), "dry_run": dry_run,
                   "fields": ["content", "key"], "verified": False}
        if dry_run:
            return summary

        from .mmap_store import MmapStore

        # Private sibling directory keeps the data and writer lock together.
        # A hard link publishes atomically and refuses a concurrent creator.
        with tempfile.TemporaryDirectory(dir=destination.parent) as folder:
            staged = Path(folder) / "snapshot.teresis"
            with MmapStore(staged) as native:
                for content, key, _, _ in conn.execute(select, args):
                    native.add(content, key=key or "")
                native.checkpoint()
            staged.chmod(0o600)
            with MmapStore(staged, read_only=True) as reader:
                if reader.quarantined_bytes or len(reader) != count:
                    raise RuntimeError("native snapshot did not reopen cleanly")
                for i, (content, key, _, _) in enumerate(conn.execute(select, args), 1):
                    node = reader.get(i)
                    if (node.content != content or node.key != (key or "") or node.superseded_by
                            or (key and reader.lookup(key) != i)):
                        raise RuntimeError("native snapshot verification failed")
            os.link(staged, destination)
        return {**summary, "verified": True}
