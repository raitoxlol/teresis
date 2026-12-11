"""Source identity, profile-local Hermes dialogue references and opt-in tool receipts."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from . import extract, secrets
from .memory import Memory
from .text import term_set, tokens

NATIVE = "hermes:native-dialogue"


def fingerprint(*parts) -> str:
    value = json.dumps(parts, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(value.encode()).hexdigest()


def dialogue_text(role, text):
    if isinstance(text, list):
        text = "\n".join(part["text"] for part in text if isinstance(part, dict)
                         and part.get("type") in ("text", "input_text", "output_text")
                         and isinstance(part.get("text"), str))
    if not isinstance(text, str) or not text.strip():
        return ""
    text = secrets.redact_secrets(text)[0]
    if role == "user":
        clean = extract.user_authored_text(text)
        if clean != text.strip():
            text = clean
    return text


def current_turn(messages, user_text):
    """Isolate this user's slice when the hook carries the whole conversation."""
    msgs = [m for m in (messages or ()) if isinstance(m, dict)]
    start = next((i for i in reversed(range(len(msgs))) if msgs[i].get("role") == "user"), None)
    if start is None:
        return {}, msgs, None
    user = msgs[start]
    if dialogue_text("user", user.get("content")) != dialogue_text("user", user_text):
        return {}, [], None
    prior = next((m for m in reversed(msgs[:start]) if m.get("role") == "assistant"), {})
    return user, msgs[start + 1:], prior.get("message_uid") or prior.get("id")


class _ResolvedDialogue(Memory):
    """Expose the live body with the revision of the durable, forgettable pointer."""
    @classmethod
    def from_native(cls, ref, msg):
        memory = cls.from_row(ref)
        memory.pointer_revision = super(_ResolvedDialogue, memory).revision
        memory.content = f"{memory.meta.get('actor') or msg['role'].capitalize()}: {msg['content']}"
        return memory

    @property
    def revision(self):
        return self.pointer_revision


class NativeDialogue:
    """Resolve only locally registered, currently readable sources in this bound Hermes home."""

    def __init__(self, store, home, scope):
        self.store = store
        self.scope = scope
        self.home_id = fingerprint(str(Path(home).resolve()))
        self.uri = (Path(home).resolve() / "state.db").as_uri() + "?mode=ro"

    def connect(self):
        db = sqlite3.connect(self.uri, uri=True, timeout=0.2)
        db.row_factory = sqlite3.Row
        return db

    def locate(self, session, role, body, message):
        """Anonymous hook text may bind only to an unambiguous exact native row."""
        sql = ("SELECT id, timestamp, message_uid FROM messages WHERE session_id=? AND role=? AND content=?"
               " AND active=1 AND _compressed_summary=0")
        params = [session, role, body]
        if message.get("message_uid"):
            sql += " AND message_uid=?"
            params.append(message["message_uid"])
        elif isinstance(message.get("id"), int):
            sql += " AND id=?"
            params.append(message["id"])
        if isinstance(message.get("timestamp"), (int, float)):
            sql += " AND timestamp=?"
            params.append(message["timestamp"])
        try:
            with closing(self.connect()) as db:
                rows = db.execute(sql + " LIMIT 2", params).fetchall()
        except sqlite3.Error:
            return None
        return rows[0] if len(rows) == 1 else None

    def source_id(self, db, session, role, body, msg, ref):
        """Bind retries with/without host identifiers to the same forgettable source.

        Only opaque keys survive forget. Distinct identified messages with identical words
        remain independent; an anonymous retry cannot restore any of them.
        """
        prefix = (self.home_id, self.scope, session, role)
        anon = fingerprint(*prefix, "text", body.strip())[:16]
        keys = []
        for field, value in (("uid", msg.get("message_uid") or (ref and ref["message_uid"])),
                             ("row", ref["id"] if ref else msg.get("id"))):
            if value is not None:
                keys.append(fingerprint(*prefix, field, value)[:16])
        if not keys and msg.get("timestamp") is not None:
            keys.append(fingerprint(*prefix, "timestamp", msg["timestamp"], anon)[:16])
        db.execute("CREATE TABLE IF NOT EXISTS hermes_source_keys "
                   "(key TEXT, memory_id TEXT, PRIMARY KEY(key, memory_id)) WITHOUT ROWID")
        previous = db.execute("SELECT memory_id FROM hermes_source_keys WHERE key=? ORDER BY memory_id",
                              [anon]).fetchall()
        identified = db.execute("SELECT DISTINCT memory_id FROM hermes_source_keys WHERE key IN "
                                "(SELECT value FROM json_each(?))", [json.dumps(keys)]).fetchall()
        if len(identified) > 1 or (not keys and len(previous) > 1):
            return None  # conflicting identifiers or ambiguous historical text
        if identified:
            mid = identified[0][0]
        elif not keys:
            mid = previous[0][0] if previous else anon
        elif previous and previous[0][0] == anon and not db.execute(
                "SELECT 1 FROM hermes_source_keys WHERE memory_id=? AND key!=? LIMIT 1", [anon, anon]).fetchone():
            mid = anon  # the first stable identifier for an anonymous capture
        else:
            mid = keys[0]
        db.executemany("INSERT OR IGNORE INTO hermes_source_keys VALUES (?,?)",
                       [(key, mid) for key in (anon, *keys)])
        return mid

    def register(self, db, mid, session, role, body, row):
        # This local binding never comes from a memory's editable/importable metadata.
        db.execute("""CREATE TABLE IF NOT EXISTS hermes_native_refs(
            memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
            home TEXT NOT NULL, session TEXT NOT NULL, role TEXT NOT NULL,
            native_id INTEGER NOT NULL, native_uid TEXT, stamp REAL NOT NULL, digest TEXT NOT NULL)""")
        db.execute("INSERT INTO hermes_native_refs VALUES (?,?,?,?,?,?,?,?)",
                   (mid, self.home_id, session, role, row["id"], row["message_uid"], row["timestamp"], fingerprint(body)))

    def read(self, where, params, query=""):
        if not self.store._q("SELECT 1 FROM sqlite_master WHERE name='hermes_native_refs'"):
            return []
        refs = self.store._q(
            "SELECT m.*, r.session, r.role, r.native_id, r.native_uid, r.stamp, r.digest FROM hermes_native_refs r "
            "JOIN memories m ON m.id=r.memory_id WHERE r.home=? AND m.scope=? AND m.source=? "
            f"AND m.deleted_at IS NULL AND ({where})",
            [self.home_id, self.scope, NATIVE, *params])
        if not refs:
            return []
        by_id = {r["native_id"]: r for r in refs}
        terms = term_set(query) or set(tokens(query, keep_stopwords=True))
        hits = []
        try:
            with closing(self.connect()) as db:
                # Only read the rows this request may see. Reopen every time so an unlinked
                # profile database, rewound row or changed original cannot serve stale bytes.
                sql = ("SELECT id, message_uid, session_id, timestamp, role, content FROM messages WHERE active=1 "
                       "AND _compressed_summary=0 AND id IN (SELECT value FROM json_each(?))")
                args = [json.dumps(list(by_id))]
                if terms and db.execute("SELECT 1 FROM sqlite_master WHERE name='messages_fts'").fetchone():
                    sql += " AND id IN (SELECT rowid FROM messages_fts WHERE messages_fts MATCH ?)"
                    args.append(" OR ".join('"' + t.replace('"', '""') + '"*' for t in sorted(terms)))
                for msg in db.execute(sql, args):
                    ref = by_id[msg["id"]]
                    if ((msg["session_id"], msg["role"], msg["timestamp"], msg["message_uid"]) !=
                            (ref["session"], ref["role"], ref["stamp"], ref["native_uid"]) or
                            fingerprint(msg["content"]) != ref["digest"]):
                        continue
                    m = _ResolvedDialogue.from_native(ref, msg)
                    if terms:
                        score = len(terms & (term_set(m.content) or set(tokens(m.content, keep_stopwords=True)))) / len(terms)
                        if not score:
                            continue
                        m.score = score
                    hits.append(m)
        except sqlite3.Error:
            return []
        return hits


_OUTCOME = re.compile(r"\b(?:pass(?:ed)?|fail(?:ed|ure)?|error|success(?:ful)?|succeeded|"
                      r"denied|rejected|exit(?:[_ ]code| status))\b", re.I)


def receipts(messages, names):
    """Only a linked, allowlisted tool invocation can contribute one exact outcome line."""
    calls = {}
    for msg in messages:
        if msg.get("role") == "assistant":
            for call in msg.get("tool_calls") or ():
                if not isinstance(call, dict) or not isinstance(call.get("function"), dict):
                    continue
                cid = call.get("id")
                if isinstance(cid, str) and cid:
                    calls[cid] = call["function"].get("name")
        elif msg.get("role") == "tool":
            cid = msg.get("tool_call_id")
            name = calls.pop(cid, None) if isinstance(cid, str) else None
            body = msg.get("content")
            if (not isinstance(name, str) or name not in names or msg.get("name", name) != name
                    or not isinstance(body, str)):
                continue
            lines = [line for line in body.splitlines() if _OUTCOME.search(line)]
            if len(lines) == 1 and len(lines[0].encode()) <= 512 and not secrets.redact_secrets(lines[0])[1]:
                yield name, cid, lines[0], msg
