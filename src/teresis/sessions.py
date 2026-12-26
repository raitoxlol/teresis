"""Past coding-agent sessions (Claude Code, Codex, Hermes) indexed into the local store.

The owner runs ``teresis sessions sync``: transcripts already under ``~/.claude`` and
``~/.codex`` and the ``state.db`` files under ``~/.hermes`` are read (never modified),
secret-redacted, and stored in ``past_*`` tables separate from ``memories``. Named
clients need a read grant on ``sessions/<harness>``; a grant on ``sessions`` covers
every harness. The tables are created lazily by sync — read paths return empty on a
store that never synced.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import secrets as _secrets
from . import text as _text
from .schema import _execute_schema, _PORTER_TOKENIZER
from .temporal import parse_as_of

MAX_MESSAGE_CHARS = 16_000
_TITLE_CHARS = 80
_SNIPPET_CHARS = 240

HARNESSES = ("claude-code", "codex", "hermes")
HARNESS_NAMES = {"claude-code": "Claude Code", "codex": "Codex", "hermes": "Hermes"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS past_sessions (
    id INTEGER PRIMARY KEY,
    harness TEXT NOT NULL,
    session_id TEXT NOT NULL,
    path TEXT NOT NULL,
    project TEXT,
    scope TEXT NOT NULL,
    title TEXT,
    started_at REAL,
    ended_at REAL,
    size INTEGER NOT NULL,
    mtime REAL NOT NULL,
    offset INTEGER NOT NULL DEFAULT 0,
    messages INTEGER NOT NULL DEFAULT 0,
    forgotten INTEGER,
    forget_stamp BLOB,
    stamp BLOB,
    UNIQUE(harness, session_id)
);
CREATE INDEX IF NOT EXISTS past_sessions_path ON past_sessions(harness, path);
CREATE INDEX IF NOT EXISTS past_sessions_recent
    ON past_sessions(harness, coalesce(ended_at, started_at, mtime) DESC, path)
    WHERE messages > 0;
CREATE TABLE IF NOT EXISTS past_messages (
    id INTEGER PRIMARY KEY,
    session INTEGER NOT NULL REFERENCES past_sessions(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    role TEXT NOT NULL,
    at REAL,
    text TEXT NOT NULL,
    source_id INTEGER,
    uid_key BLOB,
    UNIQUE(session, seq)
);
CREATE VIRTUAL TABLE IF NOT EXISTS past_messages_fts USING fts5(
    text, content='past_messages', content_rowid='id',
    """ + _PORTER_TOKENIZER + """
);
CREATE TRIGGER IF NOT EXISTS past_msg_ai AFTER INSERT ON past_messages BEGIN
    INSERT INTO past_messages_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS past_msg_ad AFTER DELETE ON past_messages BEGIN
    INSERT INTO past_messages_fts(past_messages_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TABLE IF NOT EXISTS past_retired (
    harness TEXT NOT NULL,
    ref_key BLOB NOT NULL,
    next_seq INTEGER NOT NULL,
    PRIMARY KEY(harness, ref_key)
);
CREATE TABLE IF NOT EXISTS past_forgotten_uids (
    uid_key BLOB PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS past_sources (
    home TEXT PRIMARY KEY,
    harnesses TEXT NOT NULL
);
"""

_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
_REF = re.compile(r"^session://([^/]+)/([^#\s]+?)(?:#(\d+))?$")


def _installed(conn) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='past_sessions'").fetchone())


def _install(conn):
    _execute_schema(conn, _SCHEMA)
    if not conn.execute("SELECT 1 FROM pragma_table_info('past_sessions') WHERE name='forgotten'").fetchone():
        conn.execute("ALTER TABLE past_sessions ADD COLUMN forgotten INTEGER")
        conn.execute("ALTER TABLE past_sessions ADD COLUMN forget_stamp BLOB")
        conn.execute("ALTER TABLE past_sessions ADD COLUMN stamp BLOB")
        conn.execute("ALTER TABLE past_messages ADD COLUMN source_id INTEGER")
        # Old releases kept a zero-message row and no separate forget boundary.
        conn.execute("UPDATE past_sessions SET forgotten=offset WHERE messages=0 AND offset>0")
    if not conn.execute("SELECT 1 FROM pragma_table_info('past_messages') WHERE name='uid_key'").fetchone():
        conn.execute("ALTER TABLE past_messages ADD COLUMN uid_key BLOB")
        # Resolve pre-UID bookmarks on the next successful source read.
        conn.execute("UPDATE past_sessions SET stamp=NULL WHERE harness='hermes' AND forgotten IS NOT NULL")


def _ref_key(session_id):
    return hashlib.sha256(session_id.encode()).digest()


def _retire_refs(conn, row):
    """Never make an old citation open a different message, even after a tail rewind."""
    high = conn.execute("SELECT max(seq) FROM past_messages WHERE session=?", (row["id"],)).fetchone()[0]
    if high is not None:
        conn.execute("INSERT INTO past_retired VALUES(?,?,?) ON CONFLICT(harness, ref_key)"
                     " DO UPDATE SET next_seq=max(next_seq, excluded.next_seq)",
                     (row["harness"], _ref_key(row["session_id"]), high + 1))


def _discard(conn, row):
    _retire_refs(conn, row)
    floor = row["forgotten"]
    if floor is None and row["stamp"] is None and row["offset"] > 0:
        # If a legacy transcript disappeared before its first reconciliation,
        # we cannot tell how much of its prefix the owner had forgotten.
        floor = row["offset"]
    if floor is None:
        conn.execute("DELETE FROM past_sessions WHERE id=?", (row["id"],))
    else:
        # A restored source must still honour forget, even after post-forget messages.
        conn.execute("DELETE FROM past_messages WHERE session=?", (row["id"],))
        conn.execute("UPDATE past_sessions SET messages=0, title=NULL, started_at=NULL, ended_at=NULL,"
                     " project=NULL, size=-1, mtime=0, offset=?, forgotten=?, stamp=NULL WHERE id=?",
                     (floor, floor, row["id"]))


def _legacy_file_boundary(conn, row, path, messages, positions):
    """Old stores lost the forget offset after indexing a subsequent append.

    Don't infer consent to index an unseen prefix. If it precedes the first
    surviving match, remember that boundary for future moves and rewinds.
    """
    for i, m in enumerate(messages):
        start = m["start"]
        if start >= row["offset"] or (None, m["role"], m["at"], _clean(m["text"])) in positions:
            if not i:
                return messages
            break
    else:
        start, i = row["offset"], len(messages)
    floor = min(start, row["offset"])
    conn.execute("UPDATE past_sessions SET forgotten=?, forget_stamp=? WHERE id=?",
                 (floor, _file_stamp(path, floor), row["id"]))
    return messages[i:]


def _reconcile(conn, row, path, messages):
    """Reuse citations for an ordered subsequence. Only write the changed suffix.

    Legacy Hermes rows at or below the old cursor must already be in the
    index. An upgrade cannot recover a forgotten prefix from the source.
    """
    old = conn.execute("SELECT seq, role, at, text, source_id FROM past_messages WHERE session=? ORDER BY seq",
                       (row["id"],)).fetchall()
    legacy = row["stamp"] is None and row["forgotten"] is None
    positions = {}
    for m in reversed(old):
        key = m["source_id"], m["role"], m["at"], m["text"]
        positions.setdefault(key, []).append(m["seq"])
    if legacy and old and row["harness"] != "hermes":
        messages = _legacy_file_boundary(conn, row, path, messages, positions)
    keep, added, visible = set(), [], []
    last = -1
    for m in messages:
        source_id = m.get("id")
        key = (None if legacy else source_id, m["role"], m["at"], _clean(m["text"]))
        matches = positions.get(key)
        while matches and matches[-1] <= last:
            matches.pop()
        if source_id is not None and source_id > row["offset"]:
            added.append(m)
        elif not added and matches:
            last = matches.pop()
            keep.add(last)
            if legacy and source_id is not None:
                conn.execute("UPDATE past_messages SET source_id=?, uid_key=? WHERE session=? AND seq=?",
                             (source_id, m.get("uid_key"), row["id"], last))
        elif source_id is None or not legacy:
            added.append(m)
        else:
            continue
        visible.append(m)
    if len(keep) != len(old):
        _retire_refs(conn, row)
        conn.executemany("DELETE FROM past_messages WHERE session=? AND seq=?",
                         ((row["id"], m["seq"]) for m in old if m["seq"] not in keep))
    first, last = _at_bounds(visible)
    title = row["title"] if len(keep) == len(old) and row["title"] else _title(visible)
    conn.execute("UPDATE past_sessions SET messages=?, title=?, started_at=?, ended_at=? WHERE id=?",
                 (len(visible), title, first, last, row["id"]))
    return _add_messages(conn, row["id"], added)


def _iso_to_ts(value) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        text = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.timestamp()


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def _clean(text: str) -> str:
    text, _ = _secrets.redact_secrets(text or "")
    return text[:MAX_MESSAGE_CHARS]


def _claude_message(obj: dict, state: dict) -> dict | None:
    """One kept line, or None for tool/meta/injected content."""
    if obj.get("type") not in ("user", "assistant") or obj.get("isSidechain") or obj.get("isMeta") \
            or obj.get("isCompactSummary"):
        return None
    if isinstance(obj.get("sessionId"), str) and obj["sessionId"] and not state.get("session_id"):
        state["session_id"] = obj["sessionId"]
    if isinstance(obj.get("cwd"), str) and obj["cwd"] and not state.get("cwd"):
        state["cwd"] = obj["cwd"]
    content = (obj.get("message") or {}).get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text = "".join(p.get("text", "") for p in content
                       if isinstance(p, dict) and p.get("type") == "text")
    else:
        return None
    if obj["type"] == "user":
        text = _REMINDER.sub("", text).strip()
        if not text or text.startswith("<") or text.startswith("Caveat:"):
            return None
    if not text.strip():
        return None
    return {"role": obj["type"], "at": _iso_to_ts(obj.get("timestamp")), "text": text}


def _codex_message(obj: dict, state: dict) -> dict | None:
    if obj.get("type") == "session_meta":
        payload = obj.get("payload") or {}
        if isinstance(payload, dict):
            if isinstance(payload.get("id"), str) and payload["id"] and not state.get("session_id"):
                state["session_id"] = payload["id"]
            if isinstance(payload.get("cwd"), str) and payload["cwd"] and not state.get("cwd"):
                state["cwd"] = payload["cwd"]
        return None
    if obj.get("type") != "response_item":
        return None
    payload = obj.get("payload") or {}
    if payload.get("type") != "message" or payload.get("role") not in ("user", "assistant"):
        return None
    text = "".join(p.get("text", "") for p in (payload.get("content") or [])
                   if isinstance(p, dict) and p.get("type") in ("input_text", "output_text"))
    lead = text.lstrip()
    if (not text.strip() or (payload["role"] == "user" and (lead.startswith("<")
            or lead.startswith("# AGENTS.md instructions for")))):
        return None
    return {"role": payload["role"], "at": _iso_to_ts(obj.get("timestamp")), "text": text}


_READERS = {"claude-code": _claude_message, "codex": _codex_message}


def _parse_file(path: Path, harness: str, offset: int, digest=None):
    """Stream messages after byte ``offset``. Returns (messages, state, consumed_bytes, stamp).

    Lines are consumed one at a time; an incomplete or invalid-JSON final line is left for a
    later sync. ``state`` carries session_id/cwd seen on the parsed lines.
    """
    # Extend the verified prefix with exactly the bytes we consume, including
    # skipped malformed lines but excluding a tail that needs another try.
    if digest is None:
        digest = _file_digest(path, offset) if offset else hashlib.sha256()
    state: dict = {}
    messages = []
    read = _READERS[harness]
    consumed = 0
    with open(path, "rb") as f:
        f.seek(offset)
        size = f.seek(0, 2)
        f.seek(offset)
        while True:
            raw = f.readline()
            if not raw or not raw.endswith(b"\n"):
                break  # incomplete last line: picked up once complete
            last = f.tell() == size
            try:
                obj = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                if last:  # invalid JSON at EOF: retry it on the next sync
                    break
                obj = None
            digest.update(raw)
            consumed = f.tell() - offset
            if isinstance(obj, dict):
                state["valid"] = True  # older rollouts can start with an untyped header
                try:
                    m = read(obj, state)
                except (AttributeError, TypeError, KeyError):
                    m = None
                if m:
                    m["start"] = f.tell() - len(raw)
                    messages.append(m)
            if last:
                break
    return messages, state, consumed, digest.digest()


def _roots(home, harness):
    if harness == "claude-code":
        return (home / ".claude/projects",)
    if harness == "codex":
        return (home / ".codex/sessions", home / ".codex/archived_sessions")
    return (home / ".hermes",)


def _missing(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        pass
    return False


def _files(home, harness):
    def fail(exc):
        raise exc

    for root in _roots(home, harness):
        if _missing(root):
            continue
        for parent, _, files in os.walk(root, onerror=fail):
            for name in files:
                if name.endswith(".jsonl") and (harness == "claude-code" or name.startswith("rollout-")):
                    yield Path(parent) / name


def _source_path(path):
    """Older indexes stored the path under the owner's original home alias."""
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return path


def _can_adopt(row, home, path):
    old = Path(row["path"])
    if not row["offset"]:
        return False
    if old == path or _source_path(old) == _source_path(path):
        return True
    return _missing(old) and any(old.is_relative_to(root) or _source_path(old).is_relative_to(_source_path(root))
                                 for root in _roots(home, row["harness"]))


def _file_digest(path, offset):
    """Growth can include earlier edits. Verify the entire indexed prefix."""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while offset > 0:
            chunk = f.read(min(offset, 1024 * 1024))
            if not chunk:
                break
            digest.update(chunk)
            offset -= len(chunk)
    return digest


def _file_stamp(path, offset):
    return _file_digest(path, offset).digest()


def _forget_boundary(conn, row, path, size):
    """Never read at an old byte offset if a rewrite shifted the forgotten text."""
    floor = row["forgotten"]
    if floor > size:
        return floor
    stamp = _file_stamp(path, floor) if floor >= 0 else None
    if floor < 0 or row["forget_stamp"] not in (None, stamp):
        floor = max(row["offset"], size)
        stamp = _file_stamp(path, floor)
    if row["forget_stamp"] != stamp:
        conn.execute("UPDATE past_sessions SET forgotten=?, forget_stamp=? WHERE id=?",
                     (floor, stamp, row["id"]))
    return floor


def _index_file(conn, home: Path, harness: str, path: Path, size: int, mtime: float) -> dict:
    stat = {"files": 1, "sessions": 0, "messages_added": 0, "duplicates": 0, "unreadable": 0}
    row = conn.execute("SELECT * FROM past_sessions WHERE harness=? AND path=? AND offset!=0"
                       " ORDER BY size DESC LIMIT 1", (harness, str(path))).fetchone()
    offset = 0
    prefix = None
    if row:
        if row["stamp"] is not None and row["size"] == size and row["mtime"] == mtime:
            stat["sessions"] = 1
            return stat
        if size > row["size"] >= row["offset"] > 0 and row["stamp"] is not None:
            candidate = _file_digest(path, row["offset"])
            if candidate.digest() == row["stamp"]:
                offset = row["offset"]
                prefix = candidate
    messages, state, consumed, stamp = _parse_file(path, harness, offset, prefix)
    if size == 0:
        if row:
            _discard(conn, row)
        return stat
    if offset and state.get("session_id", row["session_id"]) != row["session_id"]:
        offset = 0
        messages, state, consumed, stamp = _parse_file(path, harness, offset)
    if not offset:
        if not state.get("valid"):
            raise ValueError("no complete transcript records")
        session_id = state.get("session_id") or path.stem
        if row and row["session_id"] != session_id:
            _discard(conn, row)
            row = None
        if row is None:
            row = conn.execute("SELECT * FROM past_sessions WHERE harness=? AND session_id=?",
                               (harness, session_id)).fetchone()
            if row:
                if not _can_adopt(row, home, path):
                    stat["duplicates"] = 1
                    return stat
                conn.execute("UPDATE past_sessions SET path=? WHERE id=?", (str(path), row["id"]))
        if row and row["forgotten"] is not None:
            offset = _forget_boundary(conn, row, path, size)
            messages, state, consumed, stamp = _parse_file(path, harness, offset)
        if row:
            stat["messages_added"] = _reconcile(conn, row, path, messages)
            if state.get("cwd"):
                conn.execute("UPDATE past_sessions SET project=? WHERE id=?", (state["cwd"], row["id"]))
            conn.execute("UPDATE past_sessions SET offset=?, size=?, mtime=?, stamp=? WHERE id=?",
                         (offset + consumed, size, mtime, stamp, row["id"]))
            stat["sessions"] = 1
            return stat
    if not consumed:
        stat["sessions"] = int(row is not None)
        return stat
    if row is None:
        row_id = _open_session(conn, harness, session_id, str(path), state.get("cwd"),
                               _title(messages), size, mtime)
    else:
        row_id = row["id"]
        if state.get("cwd") and not row["project"]:
            conn.execute("UPDATE past_sessions SET project=? WHERE id=?", (state["cwd"], row_id))
        if not row["title"] and messages:
            conn.execute("UPDATE past_sessions SET title=? WHERE id=?", (_title(messages), row_id))
    added = _add_messages(conn, row_id, messages)
    first_at, last_at = _at_bounds(messages)
    _bump_session(conn, row_id, "size=?, mtime=?, offset=?, stamp=?",
                  (size, mtime, offset + consumed, stamp),
                  added, first_at, last_at)
    stat["messages_added"], stat["sessions"] = added, 1
    return stat


def _title(messages) -> str | None:
    first_user = next((m for m in messages if m["role"] == "user"), None)
    return " ".join(_clean(first_user["text"]).split())[:_TITLE_CHARS] if first_user else None


def _at_bounds(messages) -> tuple:
    times = [m["at"] for m in messages if m["at"] is not None]
    return (min(times), max(times)) if times else (None, None)


def _open_session(conn, harness: str, session_id: str, path: str, project: str | None,
                  title: str | None, size: int, mtime: float) -> int:
    return conn.execute(
        "INSERT INTO past_sessions(harness, session_id, path, project, scope, title,"
        " started_at, ended_at, size, mtime, offset, messages) VALUES(?,?,?,?,?,?,?,?,?,?,?,0)",
        (harness, session_id, path, project, f"sessions/{harness}", title,
         None, None, size, mtime, 0)).lastrowid


def _add_messages(conn, row_id: int, messages) -> int:
    if not messages:
        return 0
    row = conn.execute("SELECT harness, session_id FROM past_sessions WHERE id=?", (row_id,)).fetchone()
    seq = conn.execute("SELECT coalesce(max(seq), -1) + 1 FROM past_messages WHERE session=?",
                       (row_id,)).fetchone()[0]
    retired = conn.execute("SELECT next_seq FROM past_retired WHERE harness=? AND ref_key=?",
                           (row["harness"], _ref_key(row["session_id"]))).fetchone()
    if retired:
        seq = max(seq, retired[0])
    for m in messages:
        conn.execute("INSERT INTO past_messages(session, seq, role, at, text, source_id, uid_key)"
                     " VALUES(?,?,?,?,?,?,?)",
                     (row_id, seq, m["role"], m["at"], _clean(m["text"]), m.get("id"), m.get("uid_key")))
        seq += 1
    return len(messages)


def _bump_session(conn, row_id: int, head: str, head_params, added: int, first_at, last_at):
    head = head + ", " if head else ""
    conn.execute(
        f"UPDATE past_sessions SET {head}messages=messages+?,"
        " started_at=CASE WHEN started_at IS NULL THEN ? ELSE started_at END,"
        " ended_at=CASE WHEN ? IS NULL THEN ended_at"
        "              WHEN ended_at IS NULL OR ? > ended_at THEN ? ELSE ended_at END"
        " WHERE id=?",
        (*head_params, added, first_at, last_at, last_at, last_at, row_id))


_HERMES_ROLES = ("user", "assistant")


def _hermes_dbs(home: Path):
    base = home / ".hermes"
    for candidate in [base / "state.db", *sorted(base.glob("profiles/*/state.db"))]:
        if candidate.is_file():
            yield candidate


def _hermes_turn(role, text, summary):
    return (role in _HERMES_ROLES and not summary and isinstance(text, str) and bool(text.strip())
            and not (role == "user" and text.lstrip().startswith("<")))


def _legacy_hermes_floor(conn, src, row, cols):
    """Find the prefix missing from an old index before filtering for visibility.

    An inactive original can become live again or already have a live copy
    in another session. Match even inactive retained rows so a rewind alone
    doesn't turn a retained message into a forgotten one.
    """
    retained = {tuple(m) for m in conn.execute(
        "SELECT role, at, text FROM past_messages WHERE session=?", (row["id"],))}
    # A rewrite can move the first retained turn past the old cursor.
    summary = "_compressed_summary" if "_compressed_summary" in cols else "0"
    previous, unseen = None, False
    for mid, role, at, text, compressed in src.execute(
            f"SELECT id, role, timestamp, content, {summary} FROM messages"
            " WHERE session_id=? ORDER BY id", (row["session_id"],)):
        if _hermes_turn(role, text, compressed):
            if (role, at, _clean(text)) in retained:
                # Track the actual predecessor across interleaved IDs. Tool
                # records alone are no evidence that a turn was forgotten.
                return previous if unseen else None
            # Old indexes can't distinguish a missing inherited copy from
            # a forgotten turn. Keep that prefix hidden in this branch.
            unseen = True
        previous = mid
    return row["offset"]


def _hermes_boundary(src, sid, floor, cols, *, legacy=False):
    """Identify a forgotten prefix even when Hermes rewrites it under new IDs."""
    # Visibility changes should refresh search without advancing the bookmark
    # over later retained messages. Accept earlier candidate digests once.
    names = ("active", "compacted", "message_uid") if legacy else ("message_uid",)
    extra = "".join(f", {c}" for c in names if c in cols)
    tail, fields = src.execute(
        "SELECT max(id), CAST(group_concat(fields) AS BLOB) FROM ("
        "SELECT id, json_array(id, role, timestamp" + extra + ") AS fields"
        " FROM messages WHERE session_id=? AND id<=? ORDER BY id)", (sid, floor)).fetchone()
    return tail, hashlib.sha256(fields or b"").digest()


def _original_uids(src, floors):
    """Capture only original turns in forgotten prefixes, never inherited branch copies."""
    if not floors:
        return set()
    # SQLite returns the session_id belonging to the single minimum id.
    rows = src.execute("SELECT session_id, min(id), message_uid FROM messages"
                       " WHERE message_uid IS NOT NULL GROUP BY message_uid")
    return {_ref_key(str(uid)) for sid, mid, uid in rows
            if sid in floors and (floors[sid] == -1 or mid <= floors[sid])}


def _hermes_snapshot(conn, src, indexed, db_path, forgotten, home):
    """Read one consistent view. Check visibility even when max(id) didn't change.

    Hash ordered row metadata through the previous cursor. Only a changed
    prefix (or an older store without a stamp) needs its message bodies again.
    """
    src.row_factory = sqlite3.Row
    src.execute("BEGIN")
    cols = {r[1] for r in src.execute("PRAGMA table_info(messages)")}
    extra = "".join(f", {c}" for c in ("_compressed_summary", "active", "compacted", "message_uid")
                    if c in cols)
    if "content" not in cols:
        raise ValueError("unknown Hermes messages schema")
    metas = {r["id"]: r for r in src.execute("SELECT id, title, cwd FROM sessions")}
    floors = {}
    for sid, row in indexed.items():
        if row["stamp"] is not None and row["forgotten"] != -1:
            continue
        if not _can_adopt(row, home, db_path):
            continue
        floor = row["forgotten"]
        if floor is None and row["messages"]:
            floor = _legacy_hermes_floor(conn, src, row, cols)
        if floor is not None:
            floors[sid] = floor
    min_uid = {}
    recovered = set()
    if "message_uid" in cols:
        # Deferred and pre-upgrade forgets could not capture identities at
        # forget time. Recover them before choosing any visible copies.
        recovered = _original_uids(src, floors)
        forgotten.update(recovered)
        # Compaction can mark the original inactive and carry a live copy
        # forward. A copy can also become canonical when a parent disappears.
        visible = ["message_uid IS NOT NULL", "session_id IN (SELECT id FROM sessions)",
                   "role IN ('user','assistant')", "content IS NOT NULL", "content != ''"]
        if "active" in cols:
            visible.append("(active OR compacted)" if "compacted" in cols else "active")
        if "_compressed_summary" in cols:
            visible.append("NOT coalesce(_compressed_summary, 0)")
        min_uid = dict(src.execute("SELECT message_uid, min(id) FROM messages WHERE "
                                   + " AND ".join(visible) + " GROUP BY message_uid"))
        # Forget follows the identity across compaction and branches, even
        # after the original row disappears and another copy becomes primary.
        if forgotten:
            for uid in min_uid:
                if _ref_key(str(uid)) in forgotten:
                    min_uid[uid] = None
        src.create_function("primary_copy", 2, lambda uid, mid: mid == min_uid.get(uid, mid))
        extra_stamp = ", primary_copy(message_uid, id)"
    else:
        extra_stamp = ""
    # For Hermes, size is the byte length of the ordered metadata, and stamp
    # is its digest. Compare just the old prefix to distinguish a pure append.
    scan = ("SELECT session_id, max(id), CAST(group_concat(fields) AS BLOB) FROM ("
            "SELECT session_id, id, json_array(id, role, timestamp, length(CAST(content AS BLOB))" + extra + extra_stamp +
            ") AS fields FROM messages ORDER BY id) GROUP BY session_id")
    present, changed = set(), {}
    for sid, tail, fields in src.execute(scan):
        if sid not in metas:
            continue
        present.add(sid)
        row = indexed.get(sid)
        stamp = hashlib.sha256(fields).digest()
        if row and row["path"] == str(db_path) and row["stamp"] == stamp:
            continue
        rebuild = row is not None and (row["path"] != str(db_path) or
                                       row["stamp"] != hashlib.sha256(fields[:row["size"]]).digest())
        floor = floors.get(sid, row["forgotten"]) if row else None
        boundary = row["forget_stamp"] if row else None
        if floor is not None and rebuild:
            previous, digest = _hermes_boundary(src, sid, floor, cols)
            if (floor < 0 or previous != floor or
                    (boundary not in (None, digest) and
                     boundary != _hermes_boundary(src, sid, floor, cols, legacy=True)[1])):
                # The ID cutoff no longer separates old text from new. As for
                # a rewritten JSONL file, don't import an unverifiable prefix.
                floor = max(tail, floor)
                _, digest = _hermes_boundary(src, sid, floor, cols)
            boundary = digest
        start = (floor or 0) if rebuild else (row["offset"] if row else 0)
        kept = []
        for m in src.execute("SELECT id, role, content, timestamp" + extra +
                             " FROM messages WHERE session_id=? AND id>? ORDER BY id", (sid, start)):
            text = m["content"]
            if (not _hermes_turn(m["role"], text, "_compressed_summary" in cols and m["_compressed_summary"])
                    or ("active" in cols and not m["active"] and not ("compacted" in cols and m["compacted"]))
                    or ("message_uid" in cols and m["message_uid"] is not None
                        and m["id"] != min_uid.get(m["message_uid"], m["id"]))):
                continue
            uid = m["message_uid"] if "message_uid" in cols else None
            kept.append({"id": m["id"], "role": m["role"],
                         "at": m["timestamp"], "text": text,
                         "uid_key": _ref_key(str(uid)) if uid is not None else None})
        changed[sid] = (metas[sid], max(tail, floor or 0), len(fields), stamp, rebuild, kept, floor, boundary)
    return present, changed, recovered


def _index_hermes(conn, home: Path, db_path: Path) -> dict:
    stat = {"files": 1, "sessions": 0, "messages_added": 0, "duplicates": 0, "unreadable": 0}
    indexed = {r["session_id"]: r for r in conn.execute(
        "SELECT * FROM past_sessions WHERE harness='hermes'")}
    try:
        resolved_db = db_path.resolve()
        src = sqlite3.connect(f"{resolved_db.as_uri()}?mode=ro", uri=True)
        try:
            forgotten = {r[0] for r in conn.execute("SELECT uid_key FROM past_forgotten_uids")}
            present, changed, recovered = _hermes_snapshot(conn, src, indexed, db_path, forgotten, home)
        finally:
            src.close()
    except (sqlite3.Error, OSError, ValueError):
        stat["unreadable"] = 1
        return stat

    if recovered:
        conn.executemany("INSERT OR IGNORE INTO past_forgotten_uids VALUES(?)", ((key,) for key in recovered))
    # Sessions share profile paths. Recheck aliases on each database scan.
    same_db = {str(db_path): True}
    for sid, row in indexed.items():
        if not row["offset"] or sid in present or not row["messages"]:
            continue
        path = row["path"]
        if path not in same_db:
            same_db[path] = _source_path(Path(path)) == resolved_db
        if same_db[path]:
            _discard(conn, row)
    for sid, (meta, tail, size, stamp, rebuild, kept, floor, boundary) in changed.items():
        row = indexed.get(sid)
        if row and (row["path"] != str(db_path) or not row["offset"]):
            if not _can_adopt(row, home, db_path):
                stat["duplicates"] += 1
                continue
            conn.execute("UPDATE past_sessions SET path=? WHERE id=?", (str(db_path), row["id"]))
        if row is None:
            if not kept:
                continue
            title = (" ".join(_clean(str(meta["title"])).split())[:_TITLE_CHARS]
                     if meta["title"] else None) or _title(kept)
            row_id = _open_session(conn, "hermes", sid, str(db_path), meta["cwd"], title, 0, 0.0)
        else:
            row_id = row["id"]
        if rebuild:
            added = _reconcile(conn, row, db_path, kept)
            conn.execute("UPDATE past_sessions SET offset=?, size=?, stamp=?, project=?,"
                         " forgotten=?, forget_stamp=? WHERE id=?",
                         (tail, size, stamp, meta["cwd"], floor, boundary, row_id))
        else:
            added = _add_messages(conn, row_id, kept)
            first_at, last_at = _at_bounds(kept)
            _bump_session(conn, row_id, "offset=?, size=?, stamp=?", (tail, size, stamp), added, first_at, last_at)
        stat["messages_added"] += added
        stat["sessions"] += 1
    return stat


def _prune_files(store, base, harness, missing):
    # Wait for moves (especially Codex archive moves) to adopt their old rows.
    # A missing directory may be an unmounted home or a partial copy.
    roots = _roots(base, harness)
    resolved = tuple(_source_path(root) for root in roots)
    candidates = [p for p in missing if any(p.is_relative_to(root) for root in roots)
                  or any(_source_path(p).is_relative_to(root) for root in resolved)]
    if not candidates:
        return
    with store.transaction() as conn:
        for path in candidates:
            try:
                if not path.parent.is_dir() or not _missing(path):
                    continue
            except OSError:
                continue
            row = conn.execute("SELECT * FROM past_sessions WHERE harness=? AND path=?"
                               " AND messages>0 AND offset!=0", (harness, str(path))).fetchone()
            if row:
                _discard(conn, row)


def sync(store, *, home=None, only=None, _refresh=False) -> dict:
    """Index session transcripts under ``home`` into this store. Source files are never written."""
    base = (Path(home).expanduser() if home else Path.home()).resolve()
    wanted = [h for h in HARNESSES if only is None or h in only]
    stats = {h: {"files": 0, "sessions": 0, "messages_added": 0,
                 "duplicates": 0, "unreadable": 0} for h in wanted}
    with store.transaction() as conn:
        _install(conn)
        if wanted and not _refresh:
            key = str(base)
            existing = conn.execute("SELECT harnesses FROM past_sources WHERE home=?", (key,)).fetchone()
            have = set(wanted) | (set(existing["harnesses"].split(",")) if existing else set())
            merged = ",".join(h for h in HARNESSES if h in have)
            conn.execute("INSERT INTO past_sources(home, harnesses) VALUES(?, ?)"
                         " ON CONFLICT(home) DO UPDATE SET harnesses=excluded.harnesses", (key, merged))
    for harness in wanted:
        seen = {}
        if harness != "hermes":
            with store._snapshot() as conn:
                seen = {Path(r["path"]): (r["size"], r["mtime"]) if r["stamped"] else None for r in conn.execute(
                    "SELECT path, size, mtime, stamp IS NOT NULL AS stamped FROM past_sessions WHERE harness=? AND offset!=0",
                    (harness,))}
        paths = []
        try:
            paths.extend(_hermes_dbs(base) if harness == "hermes" else _files(base, harness))
        except OSError:
            stats[harness]["unreadable"] += 1
        if harness != "hermes":
            paths.sort(key=lambda p: ("/archived_sessions/" in str(p), str(p)))
        for path in paths:
            try:
                if harness != "hermes":
                    st = path.stat()
                    if seen.pop(path, None) == (st.st_size, st.st_mtime):
                        stats[harness]["files"] += 1
                        stats[harness]["sessions"] += 1
                        continue
                with store.transaction() as conn:
                    if _refresh:
                        src = conn.execute("SELECT harnesses FROM past_sources WHERE home=?",
                                           (str(base),)).fetchone()
                        if not src or harness not in src["harnesses"].split(","):
                            break  # owner forgot this source during discovery
                    if harness == "hermes":
                        file_stats = _index_hermes(conn, base, path)
                    else:
                        file_stats = _index_file(conn, base, harness, path, st.st_size, st.st_mtime)
                        if path.stat().st_mtime_ns != st.st_mtime_ns:
                            raise OSError("transcript changed during sync")
            except (OSError, ValueError, sqlite3.IntegrityError):
                stats[harness]["files"] += 1
                stats[harness]["unreadable"] += 1
                continue
            for k, v in file_stats.items():
                stats[harness][k] += v
        if seen and not stats[harness]["unreadable"]:
            _prune_files(store, base, harness, seen)
    return {"harnesses": stats, "messages": sum(s["messages_added"] for s in stats.values())}


def record(store, *, harness: str, session_id: str, path: str, messages, project=None,
           title=None, size=0, mtime=0.0) -> str:
    """Insert already-parsed ``messages`` ({role, at, text}) for one session.

    Same redaction, caps and FTS upkeep as ``sync``; used to seed the Studio demo.
    ``at`` is a Unix timestamp or None. Returns the session ref.
    """
    if harness not in HARNESSES:
        raise ValueError(f"unknown harness: {harness!r}")
    prepared = [{"role": m["role"], "at": m.get("at"), "text": m["text"]} for m in messages]
    with store.transaction() as conn:
        _install(conn)
        row = conn.execute("SELECT * FROM past_sessions WHERE harness=? AND session_id=?",
                           (harness, session_id)).fetchone()
        if row is None:
            row_id = _open_session(conn, harness, session_id, path, project,
                                   title or _title(prepared), size, mtime)
        else:
            row_id = row["id"]
        added = _add_messages(conn, row_id, prepared)
        first_at, last_at = _at_bounds(prepared)
        conn.execute(
            "UPDATE past_sessions SET messages=messages+?,"
            " started_at=CASE WHEN started_at IS NULL THEN ? ELSE started_at END,"
            " ended_at=CASE WHEN ? IS NULL THEN ended_at"
            "              WHEN ended_at IS NULL OR ? > ended_at THEN ? ELSE ended_at END"
            " WHERE id=?", (added, first_at, last_at, last_at, last_at, row_id))
    return f"session://{harness}/{session_id}"


def _ref(row) -> str:
    return f"session://{row['harness']}/{row['session_id']}"


def _session_dict(row) -> dict:
    return {"harness": row["harness"], "session_id": row["session_id"], "project": row["project"],
            "scope": row["scope"], "title": row["title"], "started_at": row["started_at"],
            "ended_at": row["ended_at"], "messages": row["messages"], "ref": _ref(row)}


def _visible_harnesses(can_read) -> list[str]:
    return [h for h in HARNESSES if can_read is None or can_read(f"sessions/{h}")]


def _quoted(terms) -> str:
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in terms)


def _match_queries(query: str) -> tuple[str, str]:
    """(AND, OR) phrase queries. Content words first; if none survive, use the raw words."""
    terms = _text.tokens(query)
    if not terms:
        terms = _text.tokens(query, keep_stopwords=True) or [query.strip()]
    return " AND ".join('"' + t.replace('"', '""') + '"' for t in terms), _quoted(terms)


def _searchable(conn, allowed):
    if not _installed(conn):
        return False
    # A restricted search can otherwise walk every matching FTS posting in
    # other harnesses, even twice on AND/OR fallback. Probe the session index
    # in the same snapshot. Keep unrestricted searches on their usual path.
    if len(allowed) == len(HARNESSES):
        return True
    return conn.execute(
        "SELECT 1 FROM past_sessions WHERE messages > 0 AND harness IN (%s) LIMIT 1"
        % ",".join("?" * len(allowed)), allowed).fetchone() is not None


def _selection(conn, harness, project, since, until, can_read, *, exact=False):
    """Filter both indexed matches and their surrounding messages before ranking."""
    allowed = _visible_harnesses(can_read)
    if harness:
        allowed = [harness] if harness in allowed else []
    if not allowed:
        return None
    where = ["s.harness IN (%s)" % ",".join("?" * len(allowed))]
    params = list(allowed)
    if project:
        where.append("s.project=?" if exact else "instr(coalesce(s.project,''), ?) > 0")
        params.append(project)
    if since is not None:
        where.append("m.at >= ?")
        params.append(parse_as_of(since, field="since"))
    if until is not None:
        where.append("m.at < ?")
        params.append(parse_as_of(until, field="until"))
    if not _searchable(conn, allowed):
        return None
    return " AND ".join(where), tuple(params)


def _ranked_rows(conn, query, selection, fetch):
    # Avoid running FTS5 snippet() for every row entering the top-k sorter, e.g.
    # thousands of equally scored messages arriving in increasing date order.
    where, params = selection
    return conn.execute(
        "SELECT m.id, m.session, m.seq, -bm25(past_messages_fts) AS score"
        " FROM past_messages_fts f JOIN past_messages m ON m.id = f.rowid"
        " JOIN past_sessions s ON s.id = m.session"
        f" WHERE past_messages_fts MATCH ? AND {where}"
        " ORDER BY score DESC, m.at DESC, m.id LIMIT ?",
        (query, *params, fetch)).fetchall()


def _hit(row, snippet):
    return {"ref": f"{_ref(row)}#{row['seq']}", "harness": row["harness"],
            "session_id": row["session_id"], "project": row["project"], "title": row["title"],
            "at": _iso(row["at"]), "role": row["role"], "snippet": snippet}


def search(store, query, *, harness=None, project=None, since=None, until=None,
           limit=8, can_read=None) -> list[dict]:
    """FTS5 keyword search over past session messages. At most 2 hits per session."""
    query = (query or "").strip()
    if not query:
        return []
    with store._snapshot() as conn:
        selection = _selection(conn, harness, project, since, until, can_read)
        if not selection:
            return []
        for match in dict.fromkeys(_match_queries(query)):
            rows = _ranked_rows(conn, match, selection, limit * 8)
            if rows:
                break
        if not rows:
            return []
        ids, per_session = [], {}
        for r in rows:
            if per_session.get(r["session"], 0) >= 2:
                continue
            per_session[r["session"]] = per_session.get(r["session"], 0) + 1
            ids.append(r["id"])
            if len(ids) >= limit:
                break
        shown = conn.execute(
            "SELECT m.id, m.seq, m.role, m.at, s.harness, s.session_id, s.project, s.title,"
            " snippet(past_messages_fts, 0, '', '', '…', 48) AS snippet"
            " FROM past_messages_fts f JOIN past_messages m ON m.id=f.rowid"
            " JOIN past_sessions s ON s.id=m.session"
            " WHERE past_messages_fts MATCH ? AND f.rowid IN (SELECT value FROM json_each(?))",
            (match, json.dumps(ids)))
        hits = {r["id"]: _hit(r, " ".join((r["snippet"] or "").split())[:_SNIPPET_CHARS]) for r in shown}
        return [hits[mid] for mid in ids]


def recent(store, *, harness=None, project=None, limit=10, can_read=None) -> list[dict]:
    """Indexed sessions, most recently active first."""
    allowed = _visible_harnesses(can_read)
    if harness and harness not in allowed:
        return []
    picked = [harness] if harness else allowed
    if not picked:
        return []
    with store._snapshot() as conn:
        if not _installed(conn):
            return []
        # Merge one ordered stream per permitted harness so LIMIT can stop
        # each index walk early. Preserve the old harness/path scan's tie order.
        query = ("SELECT s.*, coalesce(ended_at, started_at, mtime) AS activity"
                 " FROM past_sessions s WHERE s.messages > 0 AND s.harness = ?")
        params = []
        if project:
            query += " AND instr(coalesce(s.project,''), ?) > 0"
        for name in picked:
            params.append(name)
            if project:
                params.append(project)
        rows = conn.execute(
            " UNION ALL ".join([query] * len(picked))
            + " ORDER BY activity DESC, harness, path, id LIMIT ?",
            (*params, limit)).fetchall()
    return [_session_dict(r) for r in rows]


def _parse_ref(ref: str) -> tuple[str, str, int | None]:
    m = _REF.match(str(ref or "").strip())
    if not m:
        raise ValueError(f"not a session ref: {ref!r} (expected session://<harness>/<session_id>[#<seq>])")
    return m.group(1), m.group(2), int(m.group(3)) if m.group(3) else None


def show(store, ref, *, before=3, after=3, can_read=None) -> dict:
    """The message window centred on ``ref``'s seq (from the start when no seq)."""
    harness, session_id, seq = _parse_ref(ref)
    with store._snapshot() as conn:
        if not _installed(conn):
            raise ValueError("no past sessions indexed; run `teresis sessions sync`")
        if can_read is not None and not can_read(f"sessions/{harness}"):
            raise ValueError(f"no such session: {ref!r}")  # same as an unknown ref: no existence leak
        s = conn.execute("SELECT * FROM past_sessions WHERE harness=? AND session_id=?",
                         (harness, session_id)).fetchone()
        if s is None or not s["messages"]:
            raise ValueError(f"no such session: {ref!r}")
        select = "SELECT seq, role, at, text FROM past_messages WHERE session=?"
        if seq is None:
            rows = conn.execute(select + " ORDER BY seq LIMIT ?", (s["id"], before + after + 1)).fetchall()
        else:
            rows = conn.execute(select + " AND seq>=? ORDER BY seq LIMIT ?",
                                (s["id"], seq, after + 1)).fetchall()
            if not rows or rows[0]["seq"] != seq:
                raise ValueError(f"no such session: {ref!r}")
            prior = conn.execute(select + " AND seq<? ORDER BY seq DESC LIMIT ?",
                                 (s["id"], seq, before)).fetchall()
            rows = prior[::-1] + rows
        # Retired citations leave gaps. Seek to the next live row in this
        # snapshot rather than guessing its number from the last quote.
        earlier = rows and conn.execute("SELECT 1 FROM past_messages WHERE session=? AND seq<? LIMIT 1",
                                        (s["id"], rows[0]["seq"])).fetchone()
        later = rows and conn.execute("SELECT seq FROM past_messages WHERE session=? AND seq>? ORDER BY seq LIMIT 1",
                                      (s["id"], rows[-1]["seq"])).fetchone()
    return {"session": _session_dict(s),
            "messages": [{"seq": r["seq"], "role": r["role"], "at": _iso(r["at"]), "text": r["text"]}
                         for r in rows],
            "more_before": bool(earlier), "more_after": bool(later),
            **({"next_ref": f"{_ref(s)}#{later[0]}"} if later else {})}


def _forget_session(conn, row):
    """Hide even unsynced content. Defer the cutoff if the source cannot be read."""
    _retire_refs(conn, row)
    if row["harness"] == "hermes":
        conn.execute("INSERT OR IGNORE INTO past_forgotten_uids SELECT uid_key FROM past_messages"
                     " WHERE session=? AND uid_key IS NOT NULL", (row["id"],))
    conn.execute("DELETE FROM past_messages WHERE session=?", (row["id"],))
    path = Path(row["path"])
    offset, size, mtime = row["offset"], -1, 0
    stamp = None
    floor = -1
    if offset:  # record() rows don't own a source
        try:
            if row["harness"] == "hermes":
                src = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
                try:
                    src.execute("BEGIN")
                    tail = src.execute("SELECT max(id) FROM messages WHERE session_id=?",
                                       (row["session_id"],)).fetchone()[0]
                    cols = {r[1] for r in src.execute("PRAGMA table_info(messages)")}
                    _, stamp = _hermes_boundary(src, row["session_id"], max(offset, tail or 0), cols)
                    if "message_uid" in cols:
                        # Cover unsynced turns and older indexes without UID hashes.
                        # A branch must not forget an earlier original in its parent.
                        originals = _original_uids(src, {row["session_id"]: max(offset, tail or 0)})
                        conn.executemany("INSERT OR IGNORE INTO past_forgotten_uids VALUES(?)",
                                         ((key,) for key in originals))
                finally:
                    src.close()
                floor = max(offset, tail or 0)
            else:
                st = path.stat()
                stamp = _file_stamp(path, st.st_size)
                size, mtime = st.st_size, st.st_mtime
                floor = max(offset, size)
        except (sqlite3.Error, OSError):
            pass
    conn.execute("UPDATE past_sessions SET messages=0, title=NULL, started_at=NULL, ended_at=NULL,"
                 " offset=?, forgotten=?, size=?, mtime=?, stamp=?, forget_stamp=? WHERE id=?",
                 (max(offset, floor), floor, size, mtime, stamp, stamp, row["id"]))


def forget(store, *, harness=None, session_id=None, all: bool = False) -> int:
    """Remove indexed sessions (and their messages/FTS rows). A filter or ``all=True`` is required."""
    if not all and not harness and not session_id:
        raise ValueError("forget needs a harness, a session id or all=True")
    has_sources = lambda c: c.execute(
        "SELECT 1 FROM sqlite_master WHERE name='past_sources'").fetchone()
    with store.transaction() as conn:
        if not _installed(conn):
            return 0
        _install(conn)
        if session_id and not all:
            sql = "SELECT * FROM past_sessions WHERE session_id=?"
            params = [session_id]
            if harness:
                sql += " AND harness=?"
                params.append(harness)
            rows = conn.execute(sql, params).fetchall()
            for row in rows:
                _forget_session(conn, row)
            return sum(1 for row in rows if row["messages"] > 0)
        where, params = ["1=1"], []
        if harness:
            where.append("harness=?")
            params.append(harness)
        sql_where = " AND ".join(where)
        conn.execute(f"DELETE FROM past_messages WHERE session IN"
                     f" (SELECT id FROM past_sessions WHERE {sql_where})", params)
        conn.execute(f"DELETE FROM past_retired WHERE {sql_where}", params)
        if not harness or harness == "hermes":
            conn.execute("DELETE FROM past_forgotten_uids")
        removed = conn.execute(f"DELETE FROM past_sessions WHERE {sql_where}", params).rowcount
        if all:
            if has_sources(conn):
                conn.execute("DELETE FROM past_sources")
        elif harness and has_sources(conn):  # the forgotten harness leaves every recorded home
            for src in conn.execute("SELECT home, harnesses FROM past_sources").fetchall():
                keep = [h for h in src["harnesses"].split(",") if h != harness]
                if keep:
                    conn.execute("UPDATE past_sources SET harnesses=? WHERE home=?",
                                 (",".join(keep), src["home"]))
                else:
                    conn.execute("DELETE FROM past_sources WHERE home=?", (src["home"],))
        return removed


_REFRESHED: dict[str, float] = {}
_REFRESH_LOCK = threading.Lock()


def refresh(store, *, max_age: float = 60.0) -> dict | None:
    """Re-sync the homes the owner already indexed; throttled per store path.

    Returns the merged sync result, or None when nothing should run: read-only
    store, no recorded sources, or a refresh inside the last ``max_age`` seconds.
    """
    if store.read_only:
        return None
    key, now = str(store.path), time.monotonic()
    with _REFRESH_LOCK:
        if now - _REFRESHED.get(key, float("-inf")) < max_age:
            return None
        _REFRESHED[key] = now
    with store._snapshot() as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='past_sources'").fetchone():
            rows = []
        else:
            rows = conn.execute("SELECT home, harnesses FROM past_sources").fetchall()
    if not rows:
        with _REFRESH_LOCK:
            if _REFRESHED.get(key) == now:
                del _REFRESHED[key]
        return None
    merged = {"harnesses": {}, "messages": 0}
    try:
        for row in rows:
            if not Path(row["home"]).is_dir():
                continue
            res = sync(store, home=row["home"], only=row["harnesses"].split(","), _refresh=True)
            merged["messages"] += res["messages"]
            for h, s in res["harnesses"].items():
                acc = merged["harnesses"].setdefault(h, dict.fromkeys(s, 0))
                for k, v in s.items():
                    acc[k] += v
    except sqlite3.OperationalError:
        return None
    return merged


def _match_counts(conn, query: str, allowed) -> dict:
    """{harness: matching message count} under the same AND-then-OR match as search()."""
    and_q, or_q = _match_queries(query)
    where = "s.harness IN (%s)" % ",".join("?" * len(allowed))
    sql = ("SELECT s.harness AS h, count(*) AS n FROM past_messages_fts f"
           " JOIN past_messages m ON m.id = f.rowid"
           " JOIN past_sessions s ON s.id = m.session"
           f" WHERE past_messages_fts MATCH ? AND {where} GROUP BY s.harness")
    rows = conn.execute(sql, (and_q, *allowed)).fetchall()
    if not rows and and_q != or_q:
        rows = conn.execute(sql, (or_q, *allowed)).fetchall()
    return {r["h"]: r["n"] for r in rows}


def ask_pointer(store, query, *, can_read=None) -> dict | None:
    """Count of past-session hits for an unanswered ask, or None when unreadable/unmatched."""
    query = (query or "").strip()
    allowed = _visible_harnesses(can_read)
    if not query or not allowed:
        return None
    with store._snapshot() as conn:
        if not _searchable(conn, allowed):
            return None
        counts = _match_counts(conn, query, allowed)
    if not counts:
        return None
    return {"matches": sum(counts.values()), "harnesses": sorted(counts)}
