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
from datetime import datetime, timezone
from pathlib import Path

from . import secrets as _secrets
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
_USER_SKIP = re.compile(r"(<command-name>|<local-command-|Caveat:)")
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
    if obj.get("type") not in ("user", "assistant") or obj.get("isSidechain") or obj.get("isMeta"):
        return None
    for k in ("sessionId", "cwd"):
        if obj.get(k) and not state.get("session_id" if k == "sessionId" else k):
            state["session_id" if k == "sessionId" else k] = obj[k]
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
        if not text or _USER_SKIP.match(text):
            return None
    if not text.strip():
        return None
    return {"role": obj["type"], "at": _iso_to_ts(obj.get("timestamp")), "text": text}


def _codex_message(obj: dict, state: dict) -> dict | None:
    if obj.get("type") == "session_meta":
        payload = obj.get("payload") or {}
        if isinstance(payload, dict):
            for k in ("id", "cwd"):
                if payload.get(k) and not state.get("session_id" if k == "id" else k):
                    state["session_id" if k == "id" else k] = payload[k]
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
    """Messages after byte ``offset``. Returns (messages, state, consumed_bytes, skipped).

    Consumed bytes stop before the last line when it has no trailing newline or is invalid
    JSON at EOF, so a later sync picks it up once complete. ``state`` carries session_id/cwd.
    """
    state: dict = {}
    messages, skipped = [], 0
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read()
    end = data.rfind(b"\n")
    chunk = data[:end + 1] if end >= 0 else b""
    lines = chunk.split(b"\n")[:-1]
    bad_tail = False
    for i, raw in enumerate(lines):
        try:
            obj = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            skipped += 1
            if i == len(lines) - 1:  # invalid JSON at EOF: retry it on the next sync
                bad_tail = True
            continue
        if isinstance(obj, dict):
            m = _READERS[harness](obj, state)
            if m:
                messages.append(m)
    consumed = len(chunk) - (len(lines[-1]) + 1 if bad_tail and lines else 0)
    return messages, state, consumed, skipped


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


def _index_file(conn, harness: str, path: Path, size: int, mtime: float) -> dict:
    """One file: skip unchanged, re-index shrunken ones, continue grown ones."""
    stat = {"files": 1, "sessions": 0, "messages_added": 0, "skipped": 0}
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
    try:
        messages, state, consumed, skipped = _parse_file(path, harness, offset)
    except OSError:
        stat["skipped"] += 1
        return stat
    if not consumed and not messages:
        stat["skipped"] += skipped
        if row:
            stat["sessions"] = 1
        return stat
    if row and state.get("session_id") and state["session_id"] != row["session_id"]:
        conn.execute("DELETE FROM past_sessions WHERE id=?", (row["id"],))
        row, offset = None, 0
        messages, state, consumed, skipped = _parse_file(path, harness, 0)
    stat["skipped"] += skipped
    session_id = (row["session_id"] if row else None) or state.get("session_id") or path.stem
    if row is None:
        first_user = next((m for m in messages if m["role"] == "user"), None)
        title = " ".join(first_user["text"].split())[:_TITLE_CHARS] if first_user else None
        row_id = conn.execute(
            "INSERT INTO past_sessions(harness, session_id, path, project, scope, title,"
            " started_at, ended_at, size, mtime, offset, messages) VALUES(?,?,?,?,?,?,?,?,?,?,?,0)",
            (harness, session_id, str(path), state.get("cwd"), f"sessions/{harness}", title,
             None, None, size, mtime, 0)).lastrowid
        seq = 0
    else:
        row_id = row["id"]
        seq = conn.execute("SELECT coalesce(max(seq), -1) + 1 FROM past_messages WHERE session=?",
                           (row_id,)).fetchone()[0]
        if state.get("cwd") and not row["project"]:
            conn.execute("UPDATE past_sessions SET project=? WHERE id=?", (state["cwd"], row_id))
        if not row["title"]:
            first_user = next((m for m in messages if m["role"] == "user"), None)
            if first_user:
                conn.execute("UPDATE past_sessions SET title=? WHERE id=?",
                             (" ".join(first_user["text"].split())[:_TITLE_CHARS], row_id))
    times = [m["at"] for m in messages if m["at"] is not None]
    first_at, last_at = (min(times), max(times)) if times else (None, None)
    for m in messages:
        conn.execute("INSERT INTO past_messages(session, seq, role, at, text) VALUES(?,?,?,?,?)",
                     (row_id, seq, m["role"], m["at"], _clean(m["text"])))
        seq += 1
        stat["messages_added"] += 1
    conn.execute(
        "UPDATE past_sessions SET size=?, mtime=?, offset=?, messages=messages+?,"
        " started_at=CASE WHEN started_at IS NULL THEN ? ELSE started_at END,"
        " ended_at=CASE WHEN ? IS NULL THEN ended_at"
        "              WHEN ended_at IS NULL OR ? > ended_at THEN ? ELSE ended_at END"
        " WHERE id=?",
        (size, mtime, offset + consumed, len(messages), first_at, last_at, last_at, last_at, row_id))
    stat["sessions"] = 1
    return stat


def sync(store, *, home=None, only=None) -> dict:
    """Index session transcripts under ``home`` into this store. Source files are never written."""
    base = Path(home).expanduser() if home else Path.home()
    wanted = [h for h in (only or HARNESSES) if h in HARNESSES]
    stats = {h: {"files": 0, "sessions": 0, "messages_added": 0, "skipped": 0} for h in wanted}
    with store.transaction() as conn:
        _execute_schema(conn, _SCHEMA)
        for harness in wanted:
            for path in sorted(_files(base, harness)):
                st = path.stat()
                for k, v in _index_file(conn, harness, path, st.st_size, st.st_mtime).items():
                    stats[harness][k] += v
    return {"harnesses": stats, "messages": sum(s["messages_added"] for s in stats.values())}


def _ref(row) -> str:
    return f"session://{row['harness']}/{row['session_id']}"


def _session_dict(row) -> dict:
    return {"harness": row["harness"], "session_id": row["session_id"], "project": row["project"],
            "scope": row["scope"], "title": row["title"], "started_at": row["started_at"],
            "ended_at": row["ended_at"], "messages": row["messages"], "ref": _ref(row)}


def _match_query(query: str) -> str:
    """OR of phrase-quoted terms: porter stemming still applies, FTS5 operators can't break out."""
    terms = ['"' + t.replace('"', '""') + '"' for t in query.split()]
    return " OR ".join(terms)


def search(store, query, *, harness=None, project=None, since=None, until=None,
           limit=8, can_read=None) -> list[dict]:
    """FTS5 keyword search over past session messages. At most 2 hits per session."""
    query = (query or "").strip()
    if not query:
        return []
    with store._snapshot() as conn:
        if not _installed(conn):
            return []
        where, params = ["past_messages_fts MATCH ?"], [_match_query(query)]
        if harness:
            where.append("s.harness=?")
            params.append(harness)
        if project:
            where.append("instr(coalesce(s.project,''), ?) > 0")
            params.append(project)
        if since is not None:
            where.append("m.at >= ?")
            params.append(parse_as_of(since, field="since"))
        if until is not None:
            where.append("m.at < ?")
            params.append(parse_as_of(until, field="until"))
        rows = conn.execute(
            "SELECT m.session, m.seq, m.role, m.at, s.harness, s.session_id, s.project, s.scope, s.title,"
            " snippet(past_messages_fts, 0, '', '', '…', 48) AS snippet"
            " FROM past_messages_fts f JOIN past_messages m ON m.id = f.rowid"
            " JOIN past_sessions s ON s.id = m.session"
            f" WHERE {' AND '.join(where)} ORDER BY bm25(past_messages_fts), m.at DESC LIMIT ?",
            (*params, limit * 4)).fetchall()
    hits, per_session = [], {}
    for r in rows:
        if can_read is not None and not can_read(r["scope"]):
            continue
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
    with store._snapshot() as conn:
        if not _installed(conn):
            return []
        where, params = ["1=1"], []
        if harness:
            where.append("harness=?")
            params.append(harness)
        if project:
            where.append("instr(coalesce(project,''), ?) > 0")
            params.append(project)
        rows = conn.execute(
            f"SELECT * FROM past_sessions WHERE {' AND '.join(where)}"
            " ORDER BY coalesce(ended_at, started_at, mtime) DESC LIMIT ?",
            (*params, limit * 4)).fetchall()
    out = []
    for r in rows:
        if can_read is not None and not can_read(r["scope"]):
            continue
        out.append(_session_dict(r))
        if len(out) >= limit:
            break
    return out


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
        return conn.execute(f"DELETE FROM past_sessions WHERE {' AND '.join(where)}", params).rowcount
