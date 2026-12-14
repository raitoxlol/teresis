"""Past coding-agent sessions (Claude Code, Codex) indexed into the local store.

The owner runs ``teresis sessions sync``: transcripts already under ``~/.claude`` and
``~/.codex`` are read (never modified), secret-redacted, and stored in ``past_*`` tables
separate from ``memories``. Named clients need a read grant on ``sessions/<harness>``;
a grant on ``sessions`` covers both harnesses. The tables are created lazily by sync —
read paths return empty on a store that never synced.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import secrets as _secrets
from . import text as _text
from .schema import _execute_schema, _PORTER_TOKENIZER
from .temporal import parse_as_of

MAX_MESSAGE_CHARS = 16_000
_TITLE_CHARS = 80
_SNIPPET_CHARS = 240

HARNESSES = ("claude-code", "codex")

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
    if obj.get("sessionId") and not state.get("session_id"):
        state["session_id"] = obj["sessionId"]
    if obj.get("cwd") and not state.get("cwd"):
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
            if payload.get("id") and not state.get("session_id"):
                state["session_id"] = payload["id"]
            if payload.get("cwd") and not state.get("cwd"):
                state["cwd"] = payload["cwd"]
        return None
    if obj.get("type") != "response_item":
        return None
    payload = obj.get("payload") or {}
    if payload.get("type") != "message" or payload.get("role") not in ("user", "assistant"):
        return None
    text = "".join(p.get("text", "") for p in (payload.get("content") or [])
                   if isinstance(p, dict) and p.get("type") in ("input_text", "output_text"))
    if not text.strip() or (payload["role"] == "user" and text.lstrip().startswith("<")):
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
                m = read(obj, state)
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
    conn.execute(
        "UPDATE past_sessions SET size=?, mtime=?, offset=?, messages=messages+?,"
        " started_at=CASE WHEN started_at IS NULL THEN ? ELSE started_at END,"
        " ended_at=CASE WHEN ? IS NULL THEN ended_at"
        "              WHEN ended_at IS NULL OR ? > ended_at THEN ? ELSE ended_at END"
        " WHERE id=?",
        (size, mtime, offset + consumed, len(messages), first_at, last_at, last_at, last_at, row_id))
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


def sync(store, *, home=None, only=None) -> dict:
    """Index session transcripts under ``home`` into this store. Source files are never written."""
    base = Path(home).expanduser() if home else Path.home()
    wanted = [h for h in (only or HARNESSES) if h in HARNESSES]
    stats = {h: {"files": 0, "sessions": 0, "messages_added": 0,
                 "duplicates": 0, "unreadable": 0} for h in wanted}
    with store.transaction() as conn:
        _execute_schema(conn, _SCHEMA)
    for harness in wanted:
        for path in sorted(_files(base, harness)):
            try:
                st = path.stat()
                with store.transaction() as conn:
                    file_stats = _index_file(conn, harness, path, st.st_size, st.st_mtime)
            except (OSError, ValueError, sqlite3.IntegrityError):
                stats[harness]["files"] += 1
                stats[harness]["unreadable"] += 1
                continue
            for k, v in file_stats.items():
                stats[harness][k] += v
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


def _fts_rows(conn, query: str, where: str, params: tuple, fetch: int):
    return conn.execute(
        "SELECT m.session, m.seq, m.role, m.at, s.harness, s.session_id, s.project, s.scope, s.title,"
        " snippet(past_messages_fts, 0, '', '', '…', 48) AS snippet"
        " FROM past_messages_fts f JOIN past_messages m ON m.id = f.rowid"
        " JOIN past_sessions s ON s.id = m.session"
        f" WHERE past_messages_fts MATCH ? AND {where}"
        " ORDER BY bm25(past_messages_fts), m.at DESC LIMIT ?",
        (query, *params, fetch)).fetchall()


def search(store, query, *, harness=None, project=None, since=None, until=None,
           limit=8, can_read=None) -> list[dict]:
    """FTS5 keyword search over past session messages. At most 2 hits per session."""
    query = (query or "").strip()
    if not query:
        return []
    allowed = _visible_harnesses(can_read)
    if harness and harness not in allowed:
        return []
    picked = [harness] if harness else allowed
    if not picked:
        return []
    and_q, or_q = _match_queries(query)
    with store._snapshot() as conn:
        if not _installed(conn):
            return []
        where, params = ["s.harness IN (%s)" % ",".join("?" * len(picked))], list(picked)
        if project:
            where.append("instr(coalesce(s.project,''), ?) > 0")
            params.append(project)
        if since is not None:
            where.append("m.at >= ?")
            params.append(parse_as_of(since, field="since"))
        if until is not None:
            where.append("m.at < ?")
            params.append(parse_as_of(until, field="until"))
        where_sql = " AND ".join(where)
        rows = _fts_rows(conn, and_q, where_sql, params, limit * 8)
        if not rows and and_q != or_q:
            rows = _fts_rows(conn, or_q, where_sql, params, limit * 8)
    hits, per_session = [], {}
    for r in rows:
        if per_session.get(r["session"], 0) >= 2:
            continue
        per_session[r["session"]] = per_session.get(r["session"], 0) + 1
        snippet = " ".join((r["snippet"] or "").split())[:_SNIPPET_CHARS]
        hits.append({"ref": f"{_ref(r)}#{r['seq']}", "harness": r["harness"],
                     "session_id": r["session_id"], "project": r["project"], "title": r["title"],
                     "at": _iso(r["at"]), "role": r["role"], "snippet": snippet})
        if len(hits) >= limit:
            break
    return hits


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
        s = conn.execute("SELECT * FROM past_sessions WHERE harness=? AND session_id=?",
                         (harness, session_id)).fetchone()
        if s is None:
            raise ValueError(f"no such session: {ref!r}")
        if can_read is not None and not can_read(s["scope"]):
            raise PermissionError(f"no read grant covers {s['scope']}")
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
    with store.transaction() as conn:
        if not _installed(conn):
            return 0
        where, params = ["1=1"], []
        if harness:
            where.append("harness=?")
            params.append(harness)
        if session_id:
            where.append("session_id=?")
            params.append(session_id)
        sql_where = " AND ".join(where)
        conn.execute(f"DELETE FROM past_messages WHERE session IN"
                     f" (SELECT id FROM past_sessions WHERE {sql_where})", params)
        return conn.execute(f"DELETE FROM past_sessions WHERE {sql_where}", params).rowcount


def ask_pointer(store, query, *, can_read=None) -> dict | None:
    """Count of past-session hits for an unanswered ask, or None when unreadable/unmatched."""
    if not _visible_harnesses(can_read):
        return None
    hits = search(store, query, limit=20, can_read=can_read)
    if not hits:
        return None
    return {"matches": len(hits), "harnesses": sorted({h["harness"] for h in hits})}
