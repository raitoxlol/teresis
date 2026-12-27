"""One-time, owner-initiated transfer to the standalone C++ and Blood journal."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path

from . import mmap_migrate as migration
from .store import MemoryStore


def _batches(conn, select, args, *, validate=False, profile=None):
    """Keep replacements in separate commits so every imported version is readable."""
    batch = {}
    waiting = {}
    heads = set()
    for content, key, expiry, origin, mid, meta, successor in conn.execute(select, args):
        if validate:
            migration._validate_fact(content, key, expiry, origin, mid, meta)
            if profile is not None:
                fields = json.loads(meta)
                if (fields.get("profile", profile) != profile or fields.get("client")
                        or any(name in fields for name in ("capture_id", "native_digest", "local_review_successor"))
                        or (key or "").startswith(("@hermes/", "block."))):
                    raise ValueError("keep this profile on SQLite for bound references, blocks or client records")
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
    return _migrate(source, destination, scope, dry_run=dry_run, with_history=with_history, facts_only=facts_only)


def _profile_settings(config: Path) -> dict:
    # The runtime's config reader uses the active profile, which may be a
    # different home. The setup helper only handles simple block-style YAML.
    if not os.path.lexists(config):
        return {}
    info = config.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or info.st_mode & 0o022):
        raise PermissionError("use an owner-controlled Hermes config.yaml without links")
    try:
        import yaml
    except ImportError:
        raise ImportError("run this command in the Hermes Python environment with PyYAML to check config.yaml") from None

    class StrictLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            mapping = super().construct_mapping(node, deep)
            if len(mapping) != len(node.value):
                raise yaml.YAMLError("duplicate key")
            return mapping

    try:
        data = yaml.load(config.read_text(encoding="utf-8"), Loader=StrictLoader)
        plugins = data.get("plugins", {}) if data is not None else {}
        settings = plugins.get("teresis", {})
        if not isinstance(settings, dict):
            raise ValueError
        return settings
    except (yaml.YAMLError, AttributeError, TypeError, ValueError, RecursionError):
        # Parser exceptions can echo config fragments containing credentials.
        raise ValueError("check config.yaml for invalid or duplicate settings under plugins.teresis") from None


def _profile_paths(home: Path, scope: str) -> tuple[Path, Path]:
    from .hermes_agent import journal_path, validate_settings
    from .hermes_setup import profile_db_path
    from .journal_memory import _private

    # Check before resolving anything. A link can change which profile the path names.
    if home.resolve() != home:
        raise PermissionError("use the real Hermes home path without symbolic links")
    for folder in ((home, home.parent) if home.parent.name == "profiles" else (home,)):
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise PermissionError("select a Hermes profile directory owned and writable only by its owner")
    settings = _profile_settings(home / "config.yaml")
    source = profile_db_path(home)
    if settings.pop("db_path", "") not in ("", str(source), "$HERMES_HOME/teresis/memory.db",
                                           "${HERMES_HOME}/teresis/memory.db"):
        raise ValueError("select a profile using its private $HERMES_HOME/teresis/memory.db")
    if settings.pop("scope", "") not in ("", scope):
        raise ValueError("keep profiles with custom Hermes scopes on SQLite")
    validate_settings(settings)
    # memory.agent participates in automatic provider selection. Staging a
    # verified copy must leave an unpinned SQLite profile working as before.
    destination = journal_path(home, "$HERMES_HOME/teresis/migrated.agent")
    for suffix in ("", "-wal", "-shm", "-journal"):
        _private(Path(str(source) + suffix))
    return source, destination


def migrate_hermes(home: Path, *, dry_run: bool = False, with_history: bool = False,
                   facts_only: bool = False) -> dict:
    """Copy this profile's own fact scope in place without activating the new journal."""
    home = Path(home).expanduser().absolute()
    if ".." in home.parts:
        raise ValueError("specify a direct Hermes home path")
    profile = home.name if home.parent.name == "profiles" else "default"
    # Hermes labels noncanonical names "custom", not the directory basename.
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", profile):
        raise ValueError("invalid Hermes profile name, cannot infer a private scope")
    scope = f"hermes/{profile}"
    source, destination = _profile_paths(home, scope)
    return _migrate(source, destination, scope, dry_run=dry_run, with_history=with_history,
                    facts_only=facts_only, profile=profile)


def _profile_guard(conn, select, args):
    """Guard lazily created tables too, including during the final SQLite writer lock."""
    guards = []
    bindings = []
    for table, check, params in (
        ("client_grants", "SELECT 1 FROM client_grants", []),
        ("hermes_native_refs", f"SELECT 1 FROM hermes_native_refs r JOIN ({select}) f ON r.memory_id=f.id", args),
    ):
        exists = "SELECT 1 FROM sqlite_master WHERE name=? COLLATE NOCASE"
        if not conn.execute(exists, [table]).fetchone():
            check, params = exists, [table]
        if conn.execute(check, params).fetchone():
            raise ValueError("keep this profile on SQLite to preserve client grants and native references")
        guards.append(f"EXISTS ({check})")
        bindings.extend(params)
    return " OR ".join(guards), bindings


def _migrate(source: Path, destination: Path, scope: str, *, dry_run: bool, with_history: bool,
             facts_only: bool, profile: str | None = None) -> dict:
    if destination.suffix != ".agent":
        raise ValueError("use a new .agent journal")
    if os.path.lexists(destination) or os.path.lexists(str(destination) + "-index"):
        raise FileExistsError("destination or its index already exists, inspect the existing journal before retrying")
    if not source.is_file():
        raise ValueError("select an existing SQLite database or a Hermes home containing teresis/memory.db")
    original = source.stat()
    if not dry_run:
        migration._require_writable(source, original)
    with MemoryStore(source, read_only=True, embedder=None, reranker=None) as store, store._snapshot() as conn:
        active, params = store._active_sql()
        args = [scope, *params]
        where = f"m.scope=? COLLATE BINARY AND {active}"
        excluded = f"m.scope=? AND m.kind!='fact' AND {active}"
        excluded_args = args
        if profile is not None:
            preferences = conn.execute(f"SELECT count(*) FROM memories m WHERE {where}",
                                       [scope + "/user", *params]).fetchone()[0]
            excluded = f"((m.scope=? AND m.kind!='fact') OR m.scope=?) AND {active}"
            excluded_args = [scope, scope + "/user", *params]
        other = conn.execute(f"SELECT count(*) FROM memories m WHERE {excluded}", excluded_args).fetchone()[0]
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
            if profile is not None:
                # Forgetting by ID can leave a chain of older versions pointing
                # to the removed fact. Exclude that whole prefix, even when a
                # new fact now uses the key. Truly dangling links still fail.
                where += """ AND m.rowid NOT IN (
                    WITH RECURSIVE removed(rid, id) AS (
                        SELECT rowid, id FROM memories WHERE scope=? AND kind='fact'
                          AND (deleted_at IS NOT NULL OR expires_at <= ?)
                        UNION
                        -- Start with each removed ID to use the superseded_by index.
                        SELECT p.rowid, p.id FROM removed r CROSS JOIN memories p ON p.superseded_by=r.id
                        WHERE p.scope=? AND p.kind='fact'
                    ) SELECT rid FROM removed)"""
                args = [*args, scope, *params, scope]
        select = f"""SELECT m.content, m.key, m.expires_at, m.source, m.id, m.meta, m.superseded_by
                     FROM memories m WHERE {where} AND m.kind='fact' ORDER BY m.rowid"""
        if profile is not None:
            policy, policy_args = _profile_guard(conn, select, args)
        migration._check_review_marks(conn, scope, select, args)
        count = sum(map(len, _batches(conn, select, args, validate=True, profile=profile)))
        summary = dict(scope=scope, facts=facts, generated_keys=facts - keyed, historical=count - facts,
                       other_live_records=other, dry_run=dry_run, verified=False,
                       requires_facts_only=bool(other and not facts_only))
        if profile is not None:
            summary.update(excluded_preferences=preferences, destination=str(destination))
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
                compare = f"SELECT * FROM ({select})"
                if not facts_only:
                    compare += f""" UNION ALL
                        SELECT NULL, NULL, NULL, NULL, id, NULL, NULL FROM memories m WHERE {excluded}"""
                    args = [*args, *excluded_args]
                if profile is not None:
                    compare += f" UNION ALL SELECT NULL,NULL,NULL,NULL,NULL,NULL,NULL WHERE {policy}"
                    args = [*args, *policy_args]

                def recheck_paths():
                    if profile is not None and _profile_paths(source.parent.parent, scope) != (source, destination):
                        raise RuntimeError("Hermes profile path changed during migration")
                    if os.path.lexists(str(destination) + "-index"):
                        raise FileExistsError("destination index already exists")

                # Check before reopening SQLite writable and again after the wait for its writer lock.
                recheck_paths()
                migration._publish(source, original, conn, compare, args, staged, destination,
                                   output, identity, digest, before_publish=recheck_paths)
        return {**summary, "verified": True, "revisions": len(revisions)}
