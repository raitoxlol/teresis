"""Source identity, profile-local Hermes dialogue references and opt-in tool receipts."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from heapq import nlargest
from itertools import islice
from pathlib import Path

from . import extract, secrets
from .memory import Memory
from .schema import _CONTEXT_KIND
from .text import term_set, tokens

NATIVE = "hermes:native-dialogue"
_SOURCE_KEY = re.compile(r"[0-9a-f]{16}")
_REF_BATCH = 256
_SPARSE_HITS = 32


def fingerprint(*parts) -> str:
    value = json.dumps(parts, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(value.encode()).hexdigest()


def save_source_keys(db, mid, keys):
    if not isinstance(keys, (list, tuple)):
        return
    keys = {key for key in keys if isinstance(key, str) and _SOURCE_KEY.fullmatch(key)}
    if keys:
        _ensure_source_keys(db)
        db.executemany("INSERT OR IGNORE INTO hermes_source_keys VALUES (?,?)", [(key, mid) for key in keys])


def _ensure_source_keys(db):
    db.execute("CREATE TABLE IF NOT EXISTS hermes_source_keys "
               "(key TEXT, memory_id TEXT, PRIMARY KEY(key, memory_id)) WITHOUT ROWID")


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
    if not isinstance(messages, (list, tuple)):
        messages = list(messages or ())
    # Keep the reverse iterator positioned just before the latest user so a
    # refusal can find its parent without copying the conversation prefix.
    history = (m for m in reversed(messages) if isinstance(m, dict))
    current = []
    for msg in history:
        if msg.get("role") == "user":
            if dialogue_text("user", msg.get("content")) != dialogue_text("user", user_text):
                return {}, [], None
            prior = next((m for m in history if m.get("role") == "assistant"), {})
            current.reverse()
            return msg, current, prior.get("message_uid") or prior.get("id")
        current.append(msg)
    current.reverse()
    return {}, current, None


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

    def binding_digest(self, session, role, body):
        return fingerprint(self.home_id, self.scope, session, role, body)

    @staticmethod
    def _visible(db):
        # Hermes gives rewound rows neither flag. Older schemas only have active.
        if any(col["name"] == "compacted" for col in db.execute("PRAGMA table_info(messages)")):
            return "(active=1 OR compacted=1)"
        return "active=1"

    def locate(self, session, role, body, message):
        """Anonymous hook text may bind only to an unambiguous exact native row."""
        sql = ("SELECT id, timestamp, message_uid FROM messages WHERE session_id=? AND role=? AND content=?"
               " AND _compressed_summary=0")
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
                rows = db.execute(sql + f" AND {self._visible(db)} LIMIT 2", params).fetchall()
        except sqlite3.Error:
            return None
        return rows[0] if len(rows) == 1 else None

    def source_id(self, db, session, role, body, msg, ref, *, record=True):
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
        if record:
            _ensure_source_keys(db)
        # Two matches prove ambiguity. Thousands of repeated replies can share one text key.
        previous = db.execute("SELECT memory_id FROM hermes_source_keys WHERE key=? ORDER BY memory_id LIMIT 2",
                              [anon]).fetchall()
        identified = db.execute("SELECT DISTINCT memory_id FROM hermes_source_keys WHERE key IN "
                                "(SELECT value FROM json_each(?)) LIMIT 2", [json.dumps(keys)]).fetchall()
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
        if record:
            db.executemany("INSERT OR IGNORE INTO hermes_source_keys VALUES (?,?)",
                           [(key, mid) for key in (anon, *keys)])
        return mid

    def may_learn(self, db, session, body, msg):
        """Respect prior withdrawals without registering a capture for an unseen turn."""
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='hermes_source_keys'").fetchone():
            return True
        ref = self.locate(session, "user", body, msg)
        mid = self.source_id(db, session, "user", body, msg, ref, record=False)
        if not mid or self.store._tombstoned(db, [mid]):
            return False
        row = self.store.get(mid)
        if row is None:
            return True
        if row.scope != self.scope or row.superseded_by or row.deleted_at is not None:
            return False
        if row.expires_at is not None and row.expires_at <= self.store.clock():
            return False
        return row.source != NATIVE or self.store.resolve_uri(mid) is not None

    def register(self, db, mid, session, role, body, row):
        # Only a live hook can supply a binding. The backup's digest can veto a replay,
        # but it cannot supply the local locator or change an existing binding.
        db.execute("""CREATE TABLE IF NOT EXISTS hermes_native_refs(
            memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
            home TEXT NOT NULL, session TEXT NOT NULL, role TEXT NOT NULL,
            native_id INTEGER NOT NULL, native_uid TEXT, stamp REAL NOT NULL, digest TEXT NOT NULL)""")
        binding = (self.home_id, session, role, row["id"], row["message_uid"], row["timestamp"], fingerprint(body))
        # A numeric capture ID can look like a card number. Match the stored
        # redacted pointer, but require the original binding digest in that case.
        pointer = f"Hermes dialogue reference {mid}"
        stored = secrets.redact_secrets(pointer)[0] if mid.isdigit() else pointer
        result = db.execute("""INSERT INTO hermes_native_refs
            SELECT id, ?, ?, ?, ?, ?, ?, ? FROM memories
            WHERE id=? AND scope=? AND source=? AND kind='episode' AND deleted_at IS NULL AND content=?
            AND (json_extract(meta, '$.message_id')=?
                 OR (? IS NOT NULL AND (json_extract(meta, '$.message_uid')=?
                     OR EXISTS (SELECT 1 FROM hermes_native_refs r
                                WHERE r.memory_id=memories.id AND r.native_uid IS NOT NULL AND r.native_uid=?))))
            AND json_extract(meta, '$.observed_at')=?
            AND ((? AND json_extract(meta, '$.native_digest') IS NULL) OR json_extract(meta, '$.native_digest')=?)
            ON CONFLICT(memory_id) DO UPDATE SET native_id=excluded.native_id
            WHERE hermes_native_refs.home=excluded.home AND hermes_native_refs.session=excluded.session
              AND hermes_native_refs.role=excluded.role AND hermes_native_refs.native_uid IS NOT NULL
              AND hermes_native_refs.native_uid=excluded.native_uid
              AND hermes_native_refs.stamp=excluded.stamp AND hermes_native_refs.digest=excluded.digest""",
                            [*binding, mid, self.scope, NATIVE, stored,
                             row["id"], row["message_uid"], row["message_uid"], row["message_uid"],
                             row["timestamp"], stored == pointer, self.binding_digest(session, role, body)])
        return bool(result.rowcount or db.execute(
            "SELECT 1 FROM hermes_native_refs WHERE memory_id=? AND home=? AND session=? AND role=?"
            " AND native_id=? AND native_uid IS ? AND stamp=? AND digest=?", [mid, *binding]).fetchone())

    def read(self, where, params, query="", *, limit, chronological=False):
        if not self.store._q("SELECT 1 FROM sqlite_master WHERE name='hermes_native_refs'"):
            return []
        terms = term_set(query) or set(tokens(query, keep_stopwords=True))
        refs_sql = (
            "SELECT m.*, r.session, r.role, r.native_id, r.native_uid, r.stamp, r.digest "
            "FROM memories m JOIN hermes_native_refs r ON r.memory_id=m.id "
            "WHERE r.home=? AND m.scope=? AND m.source=? AND m.deleted_at IS NULL "
            f"AND ({where}) AND m.id>''")
        refs_params = [self.home_id, self.scope, NATIVE, *params]
        try:
            with self.store._snapshot() as store_db, closing(self.connect()) as db:
                # Only read the rows this request may see. Reopen every time so an unlinked
                # profile database, rewound row or changed original cannot serve stale bytes.
                db.execute("BEGIN")  # Keep the index, UID lookup and all body batches on one snapshot.
                sql = (f"SELECT id, message_uid, session_id, timestamp, role, content FROM messages WHERE {self._visible(db)} "
                       "AND _compressed_summary=0 AND (id IN (SELECT value FROM json_each(?)) "
                       "OR (message_uid IS NOT NULL AND message_uid IN (SELECT value FROM json_each(?))))")
                args = []
                if terms and db.execute("SELECT 1 FROM sqlite_master WHERE name='messages_fts'").fetchone():
                    sql += (" AND EXISTS (SELECT 1 FROM messages_fts"
                            " WHERE rowid=messages.id AND messages_fts MATCH ?)")
                    args.append(" OR ".join('"' + t.replace('"', '""') + '"*' for t in sorted(terms)))
                    ids = [row[0] for row in db.execute(
                        "SELECT rowid FROM messages_fts WHERE messages_fts MATCH ? LIMIT ?",
                        [args[0], _SPARSE_HITS + 1])]
                    if not ids:
                        return []
                    if len(ids) <= _SPARSE_HITS:
                        # A replay can move a message to a new rowid. Narrow by either
                        # locator, then validate the full binding as for dense searches.
                        uids = [row[0] for row in db.execute(
                            "SELECT message_uid FROM messages WHERE id IN (SELECT value FROM json_each(?))"
                            " AND message_uid IS NOT NULL", [json.dumps(ids)])]
                        refs_sql += (" AND (r.native_id IN (SELECT value FROM json_each(?))"
                                     " OR r.native_uid IN (SELECT value FROM json_each(?)))")
                        refs_params.extend([json.dumps(ids), json.dumps(uids)])
                if not query:
                    # Browse order depends only on the pointers. Apply the limit after
                    # validation so a withdrawn original never consumes a result slot.
                    if chronological:
                        refs_sql += " ORDER BY m.created_at DESC, m.id DESC"
                    else:
                        # register() binds only episodes. Match the prefix of ix_mem_browse.
                        refs_sql += (f" AND {_CONTEXT_KIND}=0"
                                     " ORDER BY m.pinned DESC, m.importance DESC, m.updated_at DESC, m.id DESC")
                cursor = store_db.execute(refs_sql, refs_params)
                hits = self._resolve_batches(db, sql, args, terms, cursor, first_batch=None if query else limit)
                if not query:
                    return list(islice(hits, max(0, limit)))
                return nlargest(limit, hits, key=lambda m: (m.score or 0, m.created_at, m.id))
        except sqlite3.Error:
            return []

    def _resolve_batches(self, db, sql, args, terms, cursor, *, first_batch=None):
        batch = min(first_batch or _REF_BATCH, _REF_BATCH)
        while refs := cursor.fetchmany(batch):
            batch = _REF_BATCH
            native_ids = list({r["native_id"] for r in refs})
            native_uids = list({r["native_uid"] for r in refs if r["native_uid"] is not None})
            by_id = {}
            by_uid = {}
            for m in db.execute(sql, [json.dumps(native_ids), json.dumps(native_uids), *args]):
                by_id[m["id"]] = m
                if m["message_uid"] is not None:
                    key = (m["session_id"], m["role"], m["timestamp"], m["message_uid"])
                    if key not in by_uid or m["id"] > by_uid[key]["id"]:
                        by_uid[key] = m
            for ref in refs:
                msg = by_id.get(ref["native_id"])
                if (msg is None or (msg["session_id"], msg["role"], msg["timestamp"], msg["message_uid"]) !=
                        (ref["session"], ref["role"], ref["stamp"], ref["native_uid"]) or
                        fingerprint(msg["content"]) != ref["digest"]):
                    msg = (by_uid.get((ref["session"], ref["role"], ref["stamp"], ref["native_uid"]))
                           if ref["native_uid"] is not None else None)
                if (msg is None or (msg["session_id"], msg["role"], msg["timestamp"], msg["message_uid"]) !=
                        (ref["session"], ref["role"], ref["stamp"], ref["native_uid"]) or
                        fingerprint(msg["content"]) != ref["digest"]):
                    continue
                memory = _ResolvedDialogue.from_native(ref, msg)
                if terms:
                    matched = terms & (term_set(memory.content) or set(tokens(memory.content, keep_stopwords=True)))
                    if not matched:
                        continue
                    memory.score = len(matched) / len(terms)
                yield memory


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
