"""Learn from human turns at a Hermes session boundary."""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING, Any

from . import claims, extract, lessons, provenance, review, secrets, threats
from .memory import Memory
from .text import content_hash

if TYPE_CHECKING:
    from .hermes import TeresisMemoryProvider
    from .store import MemoryStore

log = logging.getLogger(__name__)
SOURCE = "hermes:session-end"
# Single-person local front ends: an unattributed row there is the person at the keyboard.
_LOCAL_PLATFORMS = frozenset({"cli", "tui", "desktop", "gui"})


def _fingerprint(text: str) -> bytes:
    return hashlib.sha256(text.strip().encode()).digest()


class SessionLearn:
    """Keep trust decisions and extraction receipts for the current session."""

    def __init__(self) -> None:
        self._session_id = ""
        self._trust: dict[bytes, bool] = {}
        self._extracted: set[bytes] = set()

    def observe(self, session_id: str, text: str, human: bool) -> None:
        if session_id != self._session_id:
            self._session_id = session_id
            self._trust.clear()
            self._extracted.clear()
        key = _fingerprint(text)
        self._trust[key] = self._trust.get(key, True) and human

    def mark_extracted(self, session_id: str, text: str) -> None:
        if session_id == self._session_id:
            self._extracted.add(_fingerprint(text))

    def run(self, provider: TeresisMemoryProvider, messages: list[dict[str, Any]]) -> None:
        sid = provider._session_id
        if not sid:
            return
        prior: list[str] = []
        for message in messages or ():
            if not isinstance(message, dict) or message.get("role") != "user":
                continue
            content = message.get("content")
            if not isinstance(content, str):
                continue
            text = secrets.redact_secrets(content)[0].strip()
            # A transcript can contain the prompt as delivered to the model.
            if not text or extract.user_authored_text(text) != text:
                continue
            author = message.get("turn_author")
            origin = message.get("turn_origin")
            fingerprint = _fingerprint(text)
            author = author if isinstance(author, dict) and author else None
            origin = origin.strip() if isinstance(origin, str) and origin.strip() else None
            human, _ = provider._turn_is_human(author, text, origin)
            if author is None and origin is None:
                if sid == self._session_id and fingerprint in self._trust:
                    human = self._trust[fingerprint]  # judged live, with the author Hermes sent then
                elif str(provider._platform or "").strip().casefold() not in _LOCAL_PLATFORMS:
                    # A resumed chat transcript drops authors; a bot's message would pass as human.
                    human = False
            if not human:
                continue
            try:
                with provider._store._write() as db:
                    dialogue = provider._store.native_dialogue
                    if dialogue and not dialogue.may_learn(db, sid, text, message):
                        continue
                    if sid != self._session_id or fingerprint not in self._extracted:
                        provider._save_extracted(text, SOURCE, human=True, quarantine_only=True)
                    _learn_corrections(provider, text, prior)
            except Exception:
                log.debug("teresis session-end learn failed")


def _learn_corrections(provider: TeresisMemoryProvider, text: str, prior: list[str]) -> None:
    store = provider._store
    scope = provider._scope
    if not provider._may_write(scope):
        return
    for sentence in extract._SENT.split(text):
        sentence = sentence.strip()
        if (not 12 <= len(sentence) <= 300 or extract._SKIP.search(sentence)
                or extract._SYSTEM_SENTENCE.search(sentence) or "```" in sentence or threats.first_threat(sentence)):
            continue
        slot = claims.parse_single_slot(sentence)
        cued = claims.CUE.search(sentence) or claims._CORRECTION_MARK.search(sentence)
        if slot is None and not (cued and claims.parse(sentence) is None and extract.extract(sentence)):
            continue
        content = "Correction observed: " + sentence
        existing = _find_correction(store, scope, content)
        if existing and existing.source == provenance.CORRECTION_CANDIDATE_SOURCE:
            if existing.kind == provenance.CANDIDATE_KIND:
                _corroborate_correction(provider, existing, sentence)
        elif existing is None and (cued or _supersedes_slot(provider, sentence, prior)):
            provider._store_candidate(extract.Candidate(content, "fact", 0.6), scope,
                                      provenance.CORRECTION_CANDIDATE_SOURCE, human=True, quarantine_only=True)
        if slot is not None:
            prior.append(sentence)


def _find_correction(store: MemoryStore, scope: str, content: str) -> Memory | None:
    existing = store.find(content, scope=scope)
    if existing is not None:
        return existing
    expected = content_hash(content)
    active, params = store._active_sql("m")
    for r in store._q(f"SELECT m.* FROM memories m WHERE m.scope=? AND m.source=? AND {active}",
                      [scope, provenance.CORRECTION_CANDIDATE_SOURCE, *params]):
        m = Memory.from_row(r)
        if content_hash(lessons.summary(m.content, m.kind, m.meta)) == expected:
            return m
    return None


def _supersedes_slot(provider: TeresisMemoryProvider, text: str, prior: list[str]) -> bool:
    if any(claims.relation(old, text) == "correct" for old in prior):
        return True
    rows = provider._store.recall(text, scope=provider._scope, inherit=False, k=20,
                                  touch=False, lexical_only=True, exclude_kinds=["episode", "candidate"])
    return any(provenance.injectable(m.kind, m.content, m.meta, m.source)[0]
               and claims.relation(m.content, text) == "correct" for m in rows)


def _corroborate_correction(provider: TeresisMemoryProvider, existing: Memory, sentence: str) -> None:
    store = provider._store
    sid = provider._session_id
    if any(s.get("s") == sid for s in existing.meta.get("seen", ())):
        return
    meta = provider._claim_embedding(review.add_sighting(existing.meta, sid, store.clock()))
    if review.corroborated(meta, min_days=1) and meta.get("candidate_kind") != "lesson":
        meta.update(candidate_kind="lesson", candidate_importance=0.7)
        meta["lesson"] = {
            "when": f"A task relies on the setting corrected in: {sentence}",
            "how": [f"Use the corrected setting described here: {sentence}"],
            "check": ["Verify the setting against the current project or user instructions."],
            "source": "Human correction observed in separate Hermes sessions",
            "exception": "Newer instructions or verified settings supersede this correction.",
        }
    store.update(existing.id, meta=meta)
