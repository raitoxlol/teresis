"""Resolve explicit first-person corrections before ranking. Only host receipts order a replay."""
from __future__ import annotations

import re
import string
from itertools import islice

from . import extract, hermes_capture, provenance
from .schema import _execute_schema

# No dialogue or preference values in the ledger. Keep an opaque retry key when
# a version is forgotten so replaying its source cannot recreate it.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS hermes_preference_events (
 event TEXT PRIMARY KEY,
 memory_id TEXT REFERENCES memories(id) ON DELETE SET NULL,
 episode TEXT REFERENCES memories(id) ON DELETE SET NULL,
 clause TEXT, observed REAL
);
CREATE INDEX IF NOT EXISTS preference_versions ON hermes_preference_events(memory_id,observed);
CREATE INDEX IF NOT EXISTS preference_episodes ON hermes_preference_events(episode);
"""
_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
_PREF = re.compile(r"(?P<cue>actually,? )?i (?:really )?prefer (?P<body>.+)")
# Changing the modifier on the same noun in the same setting can be a
# correction. Changing the object or the setting is a separate preference.
_CHOICE = re.compile(r"([a-z-]+) ([a-z-]+ (?:in|for|with|on) (?:[a-z-]+ ){0,5}[a-z-]+)")
_NUMBER = re.compile(r"(?<![\w.+-])\d+(?![\w.])")
_AMBIGUOUS = re.compile(r"\b(?:or|and|except|unless|but|without|only|if|not|never|sometimes|today|instead of)\b")


def _shape(text):
    # Only fold ASCII letters so an ASCII substring in the frame is also
    # present in the raw text indexed by SQLite (casefold can expand ß to ss).
    matched = _PREF.fullmatch(" ".join(text.translate(_LOWER).rstrip(".!").split()))
    if not matched:
        return None
    body = matched["body"]
    if _AMBIGUOUS.search(body):
        return None
    correction = bool(matched["cue"]) or body.endswith(" instead")
    body = body.removesuffix(" instead")
    numbers = _NUMBER.findall(body)
    if len(numbers) == 1 and len(body.split()) >= 4:
        return ("number", _NUMBER.sub("#", body)), numbers[0], True
    choice = _CHOICE.fullmatch(body)
    if choice:
        return ("choice", choice[2]), choice[1], correction
    return None


def conflicts(candidates):
    """A pair of competing edits in the same message has no reliable winner."""
    groups = {}
    for c in candidates:
        shape = _shape(c.content) if c.explicit and c.kind == "preference" else None
        if shape:
            frame, value, correction = shape
            groups.setdefault(frame, []).append((c.content, value, correction))
    return {text for group in groups.values()
            if any(edit for _, _, edit in group) and len({value for _, value, _ in group}) > 1
            for text, _, _ in group}


def _matches(store, scope, frame):
    # Every matching preference contains these literal substrings. Use the existing
    # trigram index without ranking or a LIMIT. A second exact match can be anywhere.
    terms = sorted(set(re.findall("[a-z]{3,}", frame[1])), key=lambda t: (-len(t), t))
    query = " AND ".join(f'"{word}"' for word in terms[:6]) or '"prefer"'
    active, params = store._active_sql("m")
    rows = store._conn.execute(
        "SELECT m.id, m.content FROM memories_tri t CROSS JOIN memories m ON m.rowid=t.rowid "
        "WHERE t.content MATCH ? AND m.scope=? AND m.kind='preference' AND " + active, (query, scope, *params))
    for row in rows:
        shape = _shape(row["content"])
        if shape and shape[0] == frame:
            yield store.get(row["id"]), shape[1]


def _eligible(m, meta):
    return (not m.pinned and not m.key and m.source == "hermes:auto-extract"
            and m.meta.get("origin") == provenance.USER_TYPED and m.meta.get("promoted_by") == "explicit-marker"
            and all(m.meta.get(key) == meta.get(key) for key in ("profile", "author", "client", "speaker"))
            and provenance.injectable(m.kind, m.content, m.meta, m.source)[0])


def save(store, db, candidate, scope, meta, source_event, owner, *, ambiguous=False):
    """Return None for the normal path, 'review' for ambiguity or a storage outcome."""
    shape = _shape(candidate.content)
    if shape is None:
        return None
    frame, value, correction = shape
    episode, message, speaker = source_event
    if speaker is not None:
        meta["speaker"] = hermes_capture.fingerprint(meta.get("platform"), str(speaker))
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='hermes_preference_events'").fetchone():
        _execute_schema(db, _SCHEMA)
    stamp = message.get("timestamp")
    if episode:
        # An existing capture carries the original host time, including
        # when a retry brings a different timestamp or omits the field.
        captured = store.get(episode)
        if not captured or captured.retired:
            return "skipped"
        stamp = captured.meta.get("observed_at")
    if type(stamp) not in (float, int) or not 0 < stamp <= store.clock():
        stamp = None
    source = episode or message.get("message_uid") or message.get("id")
    if source is None and stamp is not None:
        source = (stamp, candidate.content)
    event = hermes_capture.fingerprint("pref", scope, meta.get("profile"), meta.get("client"),
                                       meta.get("author"), meta.get("speaker"), meta["session_id"],
                                       source, frame, value) if source is not None else None
    if event and db.execute("SELECT 1 FROM hermes_preference_events WHERE event=?", (event,)).fetchone():
        return "skipped"
    options = list(islice(_matches(store, scope, frame), 2))
    old, previous = options[0] if len(options) == 1 else (None, None)
    needs_review = ambiguous
    if len(options) > 1 or (old and not _eligible(old, meta)):
        if not correction and not ambiguous:
            return None
        needs_review = True
    latest = db.execute("SELECT max(observed) FROM hermes_preference_events WHERE memory_id=?",
                        (old.id,)).fetchone()[0] if old else None
    status = "skipped"
    late = latest is not None and stamp is not None and stamp < latest
    if not needs_review and old and previous != value and not correction and not (late and _shape(old.content)[2]):
        return None  # two compatible modifiers, e.g. warm milk and whole milk
    if needs_review or (old and previous != value and latest is not None and stamp == latest):
        status, mid = "review", None
    elif late:
        # Retain the episode as historical without creating a new active preference.
        mid = None
    elif old and previous == value:
        mid = old.id
    else:
        result = store.remember(candidate.content, scope=scope, kind="preference", source="hermes:auto-extract",
                                meta=meta, importance=candidate.importance, embedding_owner=owner,
                                replaces=old.id if old else None,
                                _expected_revision=old.revision if old else None)
        mid, status = result.id, result.status
    if event:
        # A single fresh correction still belongs in past conversation while
        # the owner reviews it. Keep only its retry key. Competing edits in
        # one turn have no winner, so neither proposed value should be shown.
        if status == "review" and not ambiguous and not late:
            episode = None
        clause = hermes_capture.fingerprint(episode, candidate.content) if episode else None
        db.execute("INSERT INTO hermes_preference_events(event,memory_id,episode,clause,observed) VALUES(?,?,?,?,?)",
                   (event, mid, episode, clause, stamp))
    return status


def historical(store, episodes):
    """Identify superseded user statements and their immediate replies, without reading other scopes' text."""
    db = store._conn
    if not episodes or not db.execute("SELECT 1 FROM sqlite_master WHERE name='hermes_preference_events'").fetchone():
        return {}
    ids = {m.id for m in episodes}
    ids.update(m.meta["reply_to"] for m in episodes if isinstance(m.meta.get("reply_to"), str))
    rows = db.execute("SELECT e.episode,e.clause FROM hermes_preference_events e LEFT JOIN memories m "
                      "ON m.id=e.memory_id WHERE e.episode IN (" + ",".join("?" * len(ids)) + ") "
                      "AND (m.id IS NULL OR m.deleted_at IS NOT NULL OR m.superseded_by IS NOT NULL "
                      "OR m.expires_at<=?)", (*ids, store._read_time()))
    hidden = {}
    for episode, clause in rows:
        hidden.setdefault(episode, set()).add(clause)
    return hidden


def current_excerpt(memory, hidden):
    """Remove only sentences tied to a retired claim. Preserve the stored transcript."""
    if not hidden:
        return memory.content
    reply = memory.meta.get("reply_to")
    if isinstance(reply, str) and reply in hidden:
        return ""
    if memory.id not in hidden:
        return memory.content
    parts = []
    matched = set()
    actor = memory.meta.get("actor")
    text = memory.content.removeprefix(f"{actor}: ") if actor else memory.content
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        claims = {hermes_capture.fingerprint(memory.id, c.content) for c in extract.extract(sentence)}
        stale = claims & hidden[memory.id]
        if stale:
            matched.update(stale)
        else:
            parts.append(sentence)
    if not parts or matched != hidden[memory.id]:
        return ""
    return memory.content[:len(memory.content)-len(text)] + " ".join(parts)
