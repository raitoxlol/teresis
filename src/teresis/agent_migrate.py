"""One-time, owner-initiated transfer to the standalone C++ and Blood journal."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from . import mmap_migrate as migration
from .store import MemoryStore


def _batches(conn, select, args, *, validate=False):
    """Keep replacements in separate commits so every imported version is readable."""
    batch = {}
    waiting = {}
    heads = set()
    for content, key, expiry, origin, mid, meta, successor in conn.execute(select, args):
        if validate:
            migration._validate_fact(content, key, expiry, origin, mid, meta)
        if len(content) > 4000 or "\0" in content:
            raise ValueError("fact exceeds the standalone agent text limits")
        previous = waiting.pop(mid, None)
        if key:
            if (not key.strip() or len(key) > 4000 or len(key.encode()) > 4096 or "\0" in key
                    or key.startswith(("@relation/", "@import/"))):
                raise ValueError("unsupported or reserved agent key")
        else:
            if previous is not None and not previous.startswith("@import/"):
                raise ValueError("changed key in fact history")
            # Never expose an arbitrary source ID as agent instructions or a path.
            key = previous or "@import/" + hashlib.sha256(mid.encode()).hexdigest()
        if previous is not None and previous != key:
            raise ValueError("changed key in fact history")
        if previous is None and key in heads:
            raise ValueError("disconnected key history or duplicate live key")
        heads.add(key)
        if successor is not None:
            if not isinstance(successor, str) or not successor or successor in waiting:
                raise ValueError("ambiguous fact history")
            waiting[successor] = key
        if len(batch) == 512 or key in batch:
            yield batch
            batch = {}
        batch[key] = content
    if waiting:
        raise ValueError("incomplete or out-of-order fact history")
    if batch:
        yield batch


def _copy(conn, select, args, staged, count):
    from .agent_store import AgentStore, Entry

    revisions = []
    with AgentStore(staged) as journal:
        for number, batch in enumerate(_batches(conn, select, args)):
            result = journal.write(f"import/{number}", [Entry(k, v) for k, v in batch.items()])
            revisions.append(result.revision)
        if journal.checkpoint() != count:
            raise RuntimeError("incomplete agent checkpoint")
        written = staged.lstat()
    # Replay the actual log, without a derived index from staging.
    Path(str(staged) + "-index").unlink(missing_ok=True)
    return revisions, written


def _verify(conn, select, args, staged, revisions):
    from ._mmap_native import AgentEngine
    from .agent_store import AgentStore

    last_revision = AgentEngine.verify_file(str(staged))
    if last_revision <= revisions[-1]:
        raise RuntimeError("missing agent checkpoint")
    with AgentStore(staged) as journal:
        expected = 0
        for revision, batch in zip(revisions, _batches(conn, select, args), strict=True):
            for key, content in batch.items():
                expected += 1
                record = journal.get(key, at=revision)
                if record.id != expected or record.text != content or record.key != key:
                    raise RuntimeError("agent journal failed verification")


def migrate_agent(source: Path, destination: Path, scope: str, *, dry_run: bool = False,
                  with_history: bool = False, facts_only: bool = False) -> dict:
    """Copy one trusted scope. Preserve the SQLite source for rollback."""
    migration._validate_scope(scope)
    if destination.suffix != ".agent":
        raise ValueError("use a new .agent journal")
    if os.path.lexists(destination) or os.path.lexists(str(destination) + "-index"):
        raise FileExistsError("destination or its index already exists")
    if not source.is_file():
        raise ValueError("source must be an existing SQLite database")
    original = source.stat()
    if not dry_run:
        migration._require_writable(source, original)
    with MemoryStore(source, read_only=True, embedder=None, reranker=None) as store, store._snapshot() as conn:
        active, params = store._active_sql()
        args = [scope, *params]
        where = f"m.scope=? COLLATE BINARY AND {active}"
        other = conn.execute(f"SELECT count(*) FROM memories m WHERE {where} AND m.kind!='fact'", args).fetchone()[0]
        if other and not facts_only and not dry_run:
            raise ValueError("other live records in scope, use --dry-run and opt into --facts-only to exclude them")
        facts, keyed = conn.execute(
            f"SELECT count(*), count(nullif(m.key,'')) FROM memories m WHERE {where} AND m.kind='fact'",
            args).fetchone()
        if not facts:
            raise ValueError("no active facts in the selected scope")
        if with_history:
            where = """m.scope=? COLLATE BINARY AND m.deleted_at IS NULL
                       AND (m.expires_at IS NULL OR m.expires_at > ?)"""
        select = f"""SELECT m.content, m.key, m.expires_at, m.source, m.id, m.meta, m.superseded_by
                     FROM memories m WHERE {where} AND m.kind='fact' ORDER BY m.rowid"""
        migration._check_review_marks(conn, scope, select, args)
        count = sum(map(len, _batches(conn, select, args, validate=True)))
        summary = dict(scope=scope, facts=facts, generated_keys=facts - keyed, historical=count - facts,
                       other_live_records=other, dry_run=dry_run, verified=False,
                       requires_facts_only=bool(other and not facts_only))
        if dry_run:
            return summary

        with tempfile.TemporaryDirectory(dir=destination.parent) as folder:
            staged = Path(folder) / "snapshot.agent"
            revisions, written = _copy(conn, select, args, staged, count)
            with os.fdopen(os.open(staged, os.O_RDWR | os.O_NOFOLLOW), "r+b", buffering=0) as output:
                if not migration._same_snapshot(staged, written) or not os.path.samestat(
                        written, os.fstat(output.fileno())):
                    raise RuntimeError("agent journal changed after checkpoint")
                os.fchmod(output.fileno(), 0o600)
                os.fsync(output.fileno())
                identity = os.fstat(output.fileno())
                digest = migration._digest(output, identity.st_size)
                _verify(conn, select, args, staged, revisions)
                # Also detect an episode or candidate added after preflight when
                # the owner has not agreed to leave those records behind.
                compare = select
                if not facts_only:
                    compare = f"""SELECT * FROM ({select}) UNION ALL
                        SELECT NULL, NULL, NULL, NULL, id, NULL, NULL FROM memories m
                        WHERE m.scope=? AND m.kind!='fact' AND {active}"""
                    args = [*args, scope, *params]
                migration._publish(source, original, conn, compare, args, staged, destination,
                                   output, identity, digest)
        return {**summary, "verified": True, "revisions": len(revisions)}
