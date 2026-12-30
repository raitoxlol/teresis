"""The SQLite schema of a memory store, and the helpers that create or locate it."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .storage_paths import default_db_path as default_db_path

SCHEMA_VERSION = 5
_PORTER_TOKENIZER = "tokenize='porter unicode61 remove_diacritics 2'"

# Only integer row addresses survive in the change window, including after a hard delete.
# A reader that falls behind the window rebuilds from its own visible snapshot.
INDEX_CHANGE_WINDOW = 2048
INDEX_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS index_changes (
    seq INTEGER PRIMARY KEY,
    rid INTEGER NOT NULL,
    tag INTEGER NOT NULL DEFAULT (random()),
    deleted INTEGER NOT NULL DEFAULT 0
);
CREATE TRIGGER IF NOT EXISTS index_changes_trim AFTER INSERT ON index_changes BEGIN
    DELETE FROM index_changes WHERE seq = new.seq - {INDEX_CHANGE_WINDOW};
END;
-- REPLACE can delete a different rowid without firing its DELETE trigger
-- when recursive_triggers is off (SQLite's default on other connections).
CREATE TRIGGER IF NOT EXISTS index_mem_replace BEFORE INSERT ON memories BEGIN
    INSERT INTO index_changes(rid, deleted) SELECT rowid, 1 FROM memories WHERE id=new.id;
END;
CREATE TRIGGER IF NOT EXISTS index_mem_rekey BEFORE UPDATE OF id ON memories WHEN old.id IS NOT new.id BEGIN
    INSERT INTO index_changes(rid, deleted) SELECT rowid, 1 FROM memories WHERE id=new.id;
END;
CREATE TRIGGER IF NOT EXISTS index_mem_insert AFTER INSERT ON memories BEGIN
    INSERT INTO index_changes(rid) VALUES(new.rowid);
END;
CREATE TRIGGER IF NOT EXISTS index_mem_delete AFTER DELETE ON memories BEGIN
    INSERT INTO index_changes(rid, deleted) VALUES(old.rowid, 1);
END;
-- Changing the source can exclude an otherwise unchanged row from ordinary recall.
CREATE TRIGGER IF NOT EXISTS index_mem_source AFTER UPDATE OF source ON memories
WHEN old.source IS NOT new.source BEGIN
    INSERT INTO index_changes(rid) VALUES(new.rowid);
END;
CREATE TRIGGER IF NOT EXISTS index_mem_update AFTER UPDATE OF rowid, oid, _rowid_, id, scope, kind,
    content, tags, key, expires_at, created_at, deleted_at, superseded_at, superseded_by ON memories
WHEN old.rowid IS NOT new.rowid OR old.id IS NOT new.id OR old.scope IS NOT new.scope
  OR old.kind IS NOT new.kind OR old.content IS NOT new.content OR old.tags IS NOT new.tags
  OR old.key IS NOT new.key OR old.expires_at IS NOT new.expires_at
  OR old.created_at IS NOT new.created_at OR old.deleted_at IS NOT new.deleted_at
  OR old.superseded_at IS NOT new.superseded_at OR old.superseded_by IS NOT new.superseded_by
BEGIN
    INSERT INTO index_changes(rid, deleted) SELECT old.rowid, 1 WHERE old.rowid != new.rowid;
    INSERT INTO index_changes(rid) VALUES(new.rowid);
END;
"""

# These indexes can be added to older stores without changing their file format.
_ACTIVE = "WHERE superseded_by IS NULL AND deleted_at IS NULL"
_CONTEXT_KIND = "(kind NOT IN ('episode', 'candidate'))"
_READ_INDEXES = {
    "ix_mem_scope_active": f"(scope) {_ACTIVE}",
    # The full key index also contains every retired version needed by history.
    "ix_mem_live_key": f"(scope, key) {_ACTIVE} AND key IS NOT NULL",
    "ix_mem_superseded": "(superseded_by, created_at) WHERE superseded_by IS NOT NULL",
    "ix_mem_episode_time": "(scope, created_at) WHERE kind='episode'",
    # Historical snapshots also need rows deleted or superseded after the cutoff.
    # Match the explicit time predicate in historical browse. An unconditional
    # index can take over keyed history and reverse its rowid tie order.
    "ix_mem_history": "(scope, created_at DESC) WHERE created_at IS NOT NULL",
    "ix_mem_timeline": f"(scope, created_at DESC) {_ACTIVE}",
    "ix_mem_keyed_facts": (f"(scope, created_at DESC, id) {_ACTIVE} AND {_CONTEXT_KIND}"
                           " AND key IS NOT NULL AND key != ''"),
    "ix_mem_browse": f"(scope, {_CONTEXT_KIND}, pinned DESC, importance DESC, updated_at DESC) {_ACTIVE}",
    "ix_mem_expiry": "(expires_at) WHERE expires_at IS NOT NULL",
    "ix_mem_conflict_links": """(scope) WHERE instr(meta,'"conflicts_with"')""",
    # Keep the same traversal order as the active timeline index.
    "ix_mem_vault_claims": f"""(scope, created_at DESC) {_ACTIVE} AND instr(meta,'"vault_root"')""",
}


def _has_link_explicit(conn: sqlite3.Connection) -> bool:
    return any(row[1] == "explicit" for row in conn.execute("PRAGMA table_info(memory_entities)"))


def _read_indexes(conn: sqlite3.Connection) -> bool:
    """Install optional read indexes and report whether the explicit column exists."""
    existing = {row[1] for row in conn.execute("PRAGMA index_list(memories)")}
    for name, definition in _READ_INDEXES.items():
        if name not in existing:
            conn.execute(f"CREATE INDEX IF NOT EXISTS {name} ON memories{definition}")
    # Older stores may still need the per-link explicit column added on open.
    has_explicit = _has_link_explicit(conn)
    if has_explicit:
        conn.execute("CREATE INDEX IF NOT EXISTS ix_me_explicit ON memory_entities(entity_key) WHERE explicit")
    # Keep the display index out of evidence ranking. Every TEXT subject sorts
    # at or after '', but unlike IS NOT NULL this condition survives SQLite's
    # simplification of predicates on NOT NULL columns.
    conn.execute("CREATE INDEX IF NOT EXISTS ix_rel_browse ON relations(scope, predicate, subject, object, evidence_id)"
                 " WHERE subject >= ''")
    return has_explicit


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
CREATE INDEX IF NOT EXISTS ix_mem_key ON memories(scope, key) WHERE key IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_mem_hash ON memories(scope, content_hash);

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
""" + INDEX_SCHEMA + """
CREATE TABLE IF NOT EXISTS consolidation_state (
    singleton INTEGER PRIMARY KEY CHECK (singleton=1),
    cursor INTEGER NOT NULL,
    ceiling INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS consolidation_dirty (
    memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS consolidation_links (
    source TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    target TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('bridge', 'conflict')),
    strength REAL NOT NULL,
    PRIMARY KEY (source, kind, target)
);
CREATE INDEX IF NOT EXISTS consolidation_target ON consolidation_links(target, kind, strength DESC, source);
CREATE TABLE IF NOT EXISTS retrieval_weights (
    channel TEXT PRIMARY KEY,
    adjustment REAL NOT NULL
);
"""

CONSOLIDATION_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS consolidation_insert AFTER INSERT ON memories BEGIN
    INSERT INTO consolidation_dirty VALUES(new.id) ON CONFLICT(memory_id) DO NOTHING;
END;
CREATE TRIGGER IF NOT EXISTS consolidation_update AFTER UPDATE OF content, scope, kind, source,
    key, expires_at, deleted_at, superseded_by, created_at ON memories
WHEN (
    old.content IS NOT new.content OR old.scope IS NOT new.scope OR old.kind IS NOT new.kind
    OR old.source IS NOT new.source OR old.key IS NOT new.key OR old.expires_at IS NOT new.expires_at
    OR old.deleted_at IS NOT new.deleted_at OR old.superseded_by IS NOT new.superseded_by
    OR old.created_at IS NOT new.created_at
) BEGIN
    DELETE FROM consolidation_links WHERE source=old.id OR target=old.id;
    INSERT INTO consolidation_dirty VALUES(new.id) ON CONFLICT(memory_id) DO NOTHING;
END;
""" + "".join(
    f"""
CREATE TRIGGER IF NOT EXISTS consolidation_{table}_{action} AFTER {action} ON {table} BEGIN
    DELETE FROM consolidation_links WHERE source={row}.memory_id OR target={row}.memory_id;
    INSERT INTO consolidation_dirty SELECT id FROM memories WHERE id={row}.memory_id
    ON CONFLICT(memory_id) DO NOTHING;
END;
"""
    for table in ("vectors", "memory_entities")
    for action, row in (("INSERT", "new"), ("UPDATE", "new"), ("DELETE", "old"))
)


def _add_link_explicit(conn: sqlite3.Connection) -> None:
    """Upgrade old databases. Only the opening probe may defer a failed migration."""
    try:
        conn.execute("ALTER TABLE memory_entities ADD COLUMN explicit INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError as exc:
        if "duplicate column" not in str(exc).lower():
            raise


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


def check_output_path(out: Path, db: Path | None) -> None:
    """A backup or bundle must never replace a live SQLite file, even via an alias."""
    if out.is_symlink():
        raise ValueError(f"refusing to write through symlink {out}")
    check_database_overlap(out, db)


def check_database_overlap(path: Path, db: Path | None) -> None:
    """Check before opening SQLite. It can remove a journal even on first open."""
    if db is None or str(db) == ":memory:":
        return
    target = path.resolve()
    for base in {db.resolve(), db.parent.resolve() / db.name}:
        for suffix in ("", "-wal", "-shm", "-journal"):
            protected = Path(f"{base}{suffix}")
            try:
                if target == protected or target.samefile(protected):
                    what = "a database sidecar" if suffix else "the database itself"
                    raise ValueError(f"{path} is {what}")
            except FileNotFoundError:
                continue
