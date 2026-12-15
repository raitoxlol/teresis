"""Past coding-agent sessions (Claude Code, Codex, Hermes) indexed into the local store.

The owner runs ``teresis sessions sync``: transcripts already under ``~/.claude`` and
``~/.codex`` and the ``state.db`` files under ``~/.hermes`` are read (never modified),
secret-redacted, and stored in ``past_*`` tables separate from ``memories``. Named
clients need a read grant on ``sessions/<harness>``; a grant on ``sessions`` covers
every harness. The tables are created lazily by sync — read paths return empty on a
store that never synced.
"""

from __future__ import annotations

import json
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
    UNIQUE(harness, session_id)
);
CREATE TABLE IF NOT EXISTS past_messages (
    id INTEGER PRIMARY KEY,
    session INTEGER NOT NULL REFERENCES past_sessions(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    role TEXT NOT NULL,
    at REAL,
    text TEXT NOT NULL,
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
CREATE TABLE IF NOT EXISTS past_sources (
    home TEXT PRIMARY KEY,
    harnesses TEXT NOT NULL
);
"""

_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
_REF = re.compile(r"^session://([^/]+)/([^#\s]+?)(?:#(\d+))?$")


def _installed(conn) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='past_sessions'").fetchone())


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


def _parse_file(path: Path, harness: str, offset: int):
    """Stream messages after byte ``offset``. Returns (messages, state, consumed_bytes).

    Lines are consumed one at a time; an incomplete or invalid-JSON final line is left for a
    later sync. ``state`` carries session_id/cwd seen on the parsed lines.
    """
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
                consumed = f.tell() - offset
                continue
            consumed = f.tell() - offset
            if isinstance(obj, dict):
                try:
                    m = read(obj, state)
                except (AttributeError, TypeError, KeyError):
                    m = None
                if m:
                    messages.append(m)
            if last:
                break
    return messages, state, consumed


def _files(home: Path, harness: str):
    if harness == "claude-code":
        base = home / ".claude" / "projects"
        if base.is_dir():
            yield from base.glob("**/*.jsonl")
    else:
        for sub in ("sessions", "archived_sessions"):
            base = home / ".codex" / sub
            if base.is_dir():
                yield from base.glob("**/rollout-*.jsonl")


def _adopt_or_skip(conn, harness: str, path: Path, session_id: str, size: int):
    """A transcript carrying ``session_id`` already indexed from another path.

    Moved file (old path gone): adopt the row and continue incrementally; shrink re-indexes.
    Copy (old path still there): return "duplicate" so the caller skips it.
    """
    dup = conn.execute("SELECT * FROM past_sessions WHERE harness=? AND session_id=?",
                       (harness, session_id)).fetchone()
    if dup is None:
        return None
    if Path(dup["path"]).exists():
        return "duplicate"
    conn.execute("UPDATE past_sessions SET path=? WHERE id=?", (str(path), dup["id"]))
    if size < dup["size"]:
        conn.execute("DELETE FROM past_sessions WHERE id=?", (dup["id"],))
        return None
    return dup


def _index_file(conn, harness: str, path: Path, size: int, mtime: float) -> dict:
    """One file: skip unchanged, re-index shrunken ones, continue grown ones."""
    stat = {"files": 1, "sessions": 0, "messages_added": 0, "duplicates": 0, "unreadable": 0}
    row = conn.execute("SELECT * FROM past_sessions WHERE harness=? AND path=?",
                       (harness, str(path))).fetchone()
    offset = 0
    if row:
        if row["size"] == size and row["mtime"] == mtime:
            stat["sessions"] = 1
            return stat
        if size < row["size"]:
            conn.execute("DELETE FROM past_sessions WHERE id=?", (row["id"],))
            row = None
        else:
            offset = row["offset"]
    messages, state, consumed = _parse_file(path, harness, offset)
    if row and state.get("session_id") and state["session_id"] != row["session_id"]:
        conn.execute("DELETE FROM past_sessions WHERE id=?", (row["id"],))
        row, offset = None, 0
        messages, state, consumed = _parse_file(path, harness, 0)
    if row is None:
        session_id = state.get("session_id") or path.stem
        adopted = _adopt_or_skip(conn, harness, path, session_id, size)
        if adopted == "duplicate":
            stat["duplicates"] = 1
            return stat
        if adopted is not None:
            row, offset = adopted, adopted["offset"]
            if offset:
                messages, state, consumed = _parse_file(path, harness, offset)
    else:
        session_id = row["session_id"]
    if not consumed and not messages:
        if row:
            stat["sessions"] = 1
        return stat
    if row is None:
        row_id = _open_session(conn, harness, session_id, str(path), state.get("cwd"),
                               _title(messages), size, mtime)
        seq = 0
    else:
        row_id = row["id"]
        seq = conn.execute("SELECT coalesce(max(seq), -1) + 1 FROM past_messages WHERE session=?",
                           (row_id,)).fetchone()[0]
        if state.get("cwd") and not row["project"]:
            conn.execute("UPDATE past_sessions SET project=? WHERE id=?", (state["cwd"], row_id))
        if not row["title"]:
            title = _title(messages)
            if title:
                conn.execute("UPDATE past_sessions SET title=? WHERE id=?", (title, row_id))
    added = _add_messages(conn, row_id, seq, messages)
    first_at, last_at = _at_bounds(messages)
    _bump_session(conn, row_id, "size=?, mtime=?, offset=?", (size, mtime, offset + consumed),
                  len(messages), first_at, last_at)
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


def _add_messages(conn, row_id: int, seq: int, messages) -> int:
    for m in messages:
        conn.execute("INSERT INTO past_messages(session, seq, role, at, text) VALUES(?,?,?,?,?)",
                     (row_id, seq, m["role"], m["at"], _clean(m["text"])))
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


def _index_hermes(conn, db_path: Path) -> dict:
    """Index new rows of one Hermes ``state.db`` (opened strictly read-only)."""
    stat = {"files": 1, "sessions": 0, "messages_added": 0, "duplicates": 0, "unreadable": 0}
    offsets = {r["session_id"]: r["offset"] for r in conn.execute(
        "SELECT session_id, offset FROM past_sessions WHERE harness='hermes'")}
    try:  # phase 1: read the source; any source-side failure counts the whole db unreadable
        src = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            src.isolation_level = None
            src.execute("BEGIN")  # one snapshot for the uid map and every message read
            src.row_factory = sqlite3.Row
            cols = {r[1] for r in src.execute("PRAGMA table_info(messages)")}
            summary_col = "_compressed_summary" in cols
            active_col = "active" in cols and "compacted" in cols
            uid_col = "message_uid" in cols
            extra = [c for c in ("_compressed_summary", "active", "compacted", "message_uid")
                     if c in cols]
            min_uid = ({r[0]: r[1] for r in src.execute(
                "SELECT message_uid, min(id) FROM messages WHERE message_uid IS NOT NULL"
                " GROUP BY message_uid")} if uid_col else {})
            max_ids = dict(src.execute("SELECT session_id, max(id) FROM messages"
                                       " GROUP BY session_id"))
            metas = {r["id"]: r for r in
                     src.execute("SELECT id, title, cwd FROM sessions")}
            sel = ("SELECT id, session_id, role, content, timestamp" +
                   "".join(f", {c}" for c in extra) +
                   " FROM messages WHERE session_id=? AND id>? ORDER BY id")
            new_rows = {}
            for sid, max_id in max_ids.items():
                if sid in metas and max_id > offsets.get(sid, 0):
                    new_rows[sid] = src.execute(sel, (sid, offsets.get(sid, 0))).fetchall()
        finally:
            src.close()
    except (sqlite3.Error, OSError):
        stat["unreadable"] = 1
        return stat
    for sid, rows in new_rows.items():  # phase 2: store writes propagate like everywhere else
        meta, kept = metas[sid], []
        max_src = offsets.get(sid, 0)
        for r in rows:
            max_src = r["id"]
            text = r["content"]
            if (r["role"] not in _HERMES_ROLES or not isinstance(text, str) or not text.strip()
                    or (r["role"] == "user" and text.lstrip().startswith("<"))
                    or (summary_col and r["_compressed_summary"])
                    or (active_col and not r["active"] and not r["compacted"])
                    or (uid_col and r["message_uid"] is not None
                        and r["id"] != min_uid.get(r["message_uid"], r["id"]))):
                continue
            kept.append({"role": r["role"], "at": r["timestamp"], "text": text})
        row = conn.execute("SELECT * FROM past_sessions WHERE harness='hermes' AND session_id=?",
                           (sid,)).fetchone()
        if row and row["path"] != str(db_path):
            if Path(row["path"]).exists():
                stat["duplicates"] += 1
                continue
            conn.execute("UPDATE past_sessions SET path=? WHERE id=?", (str(db_path), row["id"]))
        if row is None:
            if not kept:
                continue
            title = (" ".join(_clean(str(meta["title"])).split())[:_TITLE_CHARS]
                     if meta["title"] else None) or _title(kept)
            row_id = _open_session(conn, "hermes", sid, str(db_path), meta["cwd"],
                                   title, 0, 0.0)
            seq = 0
        else:
            row_id = row["id"]
            seq = conn.execute("SELECT coalesce(max(seq), -1) + 1 FROM past_messages"
                               " WHERE session=?", (row_id,)).fetchone()[0]
            if not kept:
                _bump_session(conn, row_id, "offset=?", (max_src,), 0, None, None)
                stat["sessions"] += 1
                continue
        stat["messages_added"] += _add_messages(conn, row_id, seq, kept)
        first_at, last_at = _at_bounds(kept)
        _bump_session(conn, row_id, "offset=?", (max_src,), len(kept), first_at, last_at)
        stat["sessions"] += 1
    return stat


def sync(store, *, home=None, only=None) -> dict:
    """Index session transcripts under ``home`` into this store. Source files are never written."""
    base = Path(home).expanduser() if home else Path.home()
    wanted = [h for h in (only or HARNESSES) if h in HARNESSES]
    stats = {h: {"files": 0, "sessions": 0, "messages_added": 0,
                 "duplicates": 0, "unreadable": 0} for h in wanted}
    with store.transaction() as conn:
        _execute_schema(conn, _SCHEMA)
    for harness in wanted:
        if harness == "hermes":
            paths = _hermes_dbs(base)
        else:
            with store._snapshot() as conn:
                seen = {} if not _installed(conn) else {
                    r["path"]: (r["size"], r["mtime"]) for r in conn.execute(
                        "SELECT path, size, mtime FROM past_sessions WHERE harness=?", (harness,))}
            paths = sorted(_files(base, harness),
                           key=lambda p: ("/archived_sessions/" in str(p), str(p)))
        for path in paths:
            try:
                if harness == "hermes":
                    with store.transaction() as conn:
                        file_stats = _index_hermes(conn, path)
                else:
                    st = path.stat()
                    if seen.get(str(path)) == (st.st_size, st.st_mtime):
                        file_stats = {"files": 1, "sessions": 1, "messages_added": 0,
                                      "duplicates": 0, "unreadable": 0}
                    else:
                        with store.transaction() as conn:
                            file_stats = _index_file(conn, harness, path, st.st_size, st.st_mtime)
            except (OSError, ValueError, sqlite3.IntegrityError):
                stats[harness]["files"] += 1
                stats[harness]["unreadable"] += 1
                continue
            for k, v in file_stats.items():
                stats[harness][k] += v
    with store.transaction() as conn:
        key = str(base.resolve())
        existing = conn.execute("SELECT harnesses FROM past_sources WHERE home=?", (key,)).fetchone()
        have = set(wanted) | (set(existing["harnesses"].split(",")) if existing else set())
        merged = ",".join(h for h in HARNESSES if h in have)
        conn.execute("INSERT INTO past_sources(home, harnesses) VALUES(?, ?)"
                     " ON CONFLICT(home) DO UPDATE SET harnesses=excluded.harnesses", (key, merged))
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
        _execute_schema(conn, _SCHEMA)
        row = conn.execute("SELECT * FROM past_sessions WHERE harness=? AND session_id=?",
                           (harness, session_id)).fetchone()
        if row is None:
            row_id = _open_session(conn, harness, session_id, path, project,
                                   title or _title(prepared), size, mtime)
            seq = 0
        else:
            row_id = row["id"]
            seq = conn.execute("SELECT coalesce(max(seq), -1) + 1 FROM past_messages"
                               " WHERE session=?", (row_id,)).fetchone()[0]
        added = _add_messages(conn, row_id, seq, prepared)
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


def _selection(harness, project, since, until, can_read, *, exact=False):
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
        selection = _selection(harness, project, since, until, can_read)
        if not selection or not _installed(conn):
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
        where, params = ["s.messages > 0", "s.harness IN (%s)" % ",".join("?" * len(picked))], list(picked)
        if project:
            where.append("instr(coalesce(s.project,''), ?) > 0")
            params.append(project)
        rows = conn.execute(
            f"SELECT s.* FROM past_sessions s WHERE {' AND '.join(where)}"
            " ORDER BY coalesce(ended_at, started_at, mtime) DESC LIMIT ?",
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
        lo, hi = (0, before + after) if seq is None else (max(0, seq - before), seq + after)
        rows = conn.execute(
            "SELECT seq, role, at, text FROM past_messages WHERE session=? AND seq BETWEEN ? AND ?"
            " ORDER BY seq", (s["id"], lo, hi)).fetchall()
        bounds = conn.execute("SELECT min(seq) AS lo, max(seq) AS hi FROM past_messages WHERE session=?",
                              (s["id"],)).fetchone()
    return {"session": _session_dict(s),
            "messages": [{"seq": r["seq"], "role": r["role"], "at": _iso(r["at"]), "text": r["text"]}
                         for r in rows],
            "more_before": bool(rows) and bounds["lo"] is not None and rows[0]["seq"] > bounds["lo"],
            "more_after": bool(rows) and bounds["hi"] is not None and rows[-1]["seq"] < bounds["hi"]}


def forget(store, *, harness=None, session_id=None, all: bool = False) -> int:
    """Remove indexed sessions (and their messages/FTS rows). A filter or ``all=True`` is required."""
    if not all and not harness and not session_id:
        raise ValueError("forget needs a harness, a session id or all=True")
    has_sources = lambda c: c.execute(
        "SELECT 1 FROM sqlite_master WHERE name='past_sources'").fetchone()
    with store.transaction() as conn:
        if not _installed(conn):
            return 0
        if session_id and not all:
            # Forget the content, keep a 0-message bookmark so refresh/sync never re-reads it.
            sql = "SELECT id, harness, path, session_id, messages FROM past_sessions WHERE session_id=?"
            params = [session_id]
            if harness:
                sql += " AND harness=?"
                params.append(harness)
            rows = conn.execute(sql, params).fetchall()
            for row in rows:
                conn.execute("DELETE FROM past_messages WHERE session=?", (row["id"],))
                conn.execute("UPDATE past_sessions SET messages=0, title=NULL, started_at=NULL,"
                             " ended_at=NULL WHERE id=?", (row["id"],))
                # Push the offset past text written to the source since the last sync,
                # so a forgotten session cannot creep back through a grown transcript.
                path = Path(row["path"])
                if row["harness"] == "hermes":
                    try:
                        src = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
                        try:
                            max_id = src.execute("SELECT max(id) FROM messages WHERE session_id=?",
                                                 (row["session_id"],)).fetchone()[0]
                        finally:
                            src.close()
                        if max_id is not None:
                            conn.execute("UPDATE past_sessions SET offset=? WHERE id=?",
                                         (max_id, row["id"]))
                    except (sqlite3.Error, OSError):
                        pass
                elif path.is_file():
                    st = path.stat()
                    conn.execute("UPDATE past_sessions SET offset=?, size=?, mtime=? WHERE id=?",
                                 (st.st_size, st.st_size, st.st_mtime, row["id"]))
            return sum(1 for row in rows if row["messages"] > 0)
        where, params = ["1=1"], []
        if harness:
            where.append("harness=?")
            params.append(harness)
        sql_where = " AND ".join(where)
        conn.execute(f"DELETE FROM past_messages WHERE session IN"
                     f" (SELECT id FROM past_sessions WHERE {sql_where})", params)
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
            res = sync(store, home=row["home"], only=row["harnesses"].split(","))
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
        if not _installed(conn):
            return None
        counts = _match_counts(conn, query, allowed)
    if not counts:
        return None
    return {"matches": sum(counts.values()), "harnesses": sorted(counts)}
