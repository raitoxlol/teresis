"""Stale past conversation: excerpt sentences that state a value a keyed fact has replaced.

Episodes are raw conversation and are never rewritten. When an excerpt says "The Kestrel worker
listens on port 4400." and the keyed fact ``kestrel.port`` now says 6600, the packet builder must
not put 4400 in front of a model as if it were current. This module finds such sentences with
deterministic rules and nothing else. It never writes: the packet leaves the sentence out (or the
whole excerpt, when nothing else in it is worth keeping) and receipts say why. Search, history and
exports still see the episode unchanged.

A false flag hides true text, while a miss only lets an old line through, so every doubt resolves to
"not stale". A sentence is flagged only when all of these hold:

- it is a statement with one recognised slot (``claims.parse``): not a question, not negated, not
  already framed as the past ("used to", "was", "previously");
- an active, injectable keyed fact readable from the packet's scopes states the same slot with a
  different value, and the sentence does not also contain that current value;
- the fact was recorded after the excerpt (a later or same-time excerpt may be the newer truth);
- the sentence shares at least two non-value terms with the fact (rule ``keyed_value``), or with an
  older version of the same key whose value it repeats (rule ``superseded_value``), and one of the two
  term sets contains the other. "Falcon listens on port 4400" or "The Kestrel API listens on port
  4400" therefore never matches "The Kestrel worker listens on port 6600".

Two narrower rules cover what has no slot pattern or too few shared terms:

- ``swapped_value``: the sentence and the fact's text match word for word (correction cues such as
  "now" aside) except one token, and both versions of that token look like values (a digit or an
  internal joiner: "us-east-1" -> "eu-west-1"). Plain word swaps ("tea" -> "coffee") never count.
- ``echoed_value``: once a sentence in an excerpt is flagged, a short acknowledgement in the same
  excerpt ("Noted, port 4400.") is flagged too when the old value is the only value it states.
  An echo in another excerpt, a longer sentence, a question or a sentence with a second value stays.

Unkeyed facts are never used: without a key there is no version history saying which value is current.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Sequence

from . import claims as _claims
from . import provenance as _prov
from . import text as T
from .review import day_of

RULE_KEYED = "keyed_value"
RULE_SUPERSEDED = "superseded_value"
RULE_SWAP = "swapped_value"
RULE_ECHO = "echoed_value"
OMITTED = "[stale span omitted]"
MIN_SHARED = 2   # non-value terms a sentence must share with the fact
ACK_TOKENS = 3   # a leftover sentence this short ("Noted.") does not keep an excerpt alive
FACT_SCAN = 200  # keyed facts read per packet, newest first
ECHO_TOKENS = 6  # an echo ("Noted, port 4400.") is a short acknowledgement, not a new statement
SWAP_MIN_TOKENS = 4  # a swap needs a real sentence around the value, not "It is X."

_ROLE = re.compile(r"^\s*(?:user|assistant|human|ai|system|tool)\s*:\s*", re.I)
_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
_PAST = re.compile(r"\b(?:used\s+to|was|were|previously|formerly|originally|before|earlier|old)\b", re.I)
# Words and value tokens, casefolded. Internal joiners keep "us-east-1", "v2.3" and "a_b" whole.
_WORD = re.compile(r"\w(?:[\w]|[-.:/@](?=\w))*")


@dataclass(frozen=True)
class StaleSpan:
    span: str        # the sentence as stored, role prefix removed
    old_value: str   # the value it states
    key: str         # the keyed fact that replaced it
    fact_id: str
    value: str       # the fact's current value
    since: float     # when the current fact was recorded
    rule: str        # RULE_KEYED | RULE_SUPERSEDED

    def note(self) -> str:
        return f"{self.key} is {self.value} since {day_of(self.since)} (id {self.fact_id}, {self.rule})"

    def to_dict(self) -> dict:
        return {"span": self.span, "old_value": self.old_value, "key": self.key, "superseded_by": self.fact_id,
                "value": self.value, "at": day_of(self.since), "rule": self.rule}


@dataclass(frozen=True)
class Verdict:
    spans: tuple[StaleSpan, ...]
    whole: bool      # nothing but the stale statement(s) and acknowledgements: leave the excerpt out
    redacted: str    # the content with each stale sentence replaced by OMITTED

    def note(self) -> str:
        return "; ".join(f"stale \"{s.span}\": {s.note()}" for s in self.spans)


def _statement(sentence: str):
    """(body, claim) for a sentence that asserts one slot value in the present, else None."""
    body = _ROLE.sub("", sentence).strip()
    if not body or body.endswith("?") or _PAST.search(body):
        return None
    claim = _claims.parse(body)
    if claim is None or _claims._negative(body):
        return None
    return body, claim


def _plain(sentence: str) -> Optional[str]:
    """The body of a present-tense, affirmative statement (any wording), else None."""
    body = _ROLE.sub("", sentence).strip()
    if not body or body.endswith("?") or _PAST.search(body) or _claims._negative(body):
        return None
    return body


def _words(text: str) -> list[str]:
    return _WORD.findall(text.casefold())


def _value_like(token: str) -> bool:
    """A token that reads as a value, not a word: it has a digit or an internal joiner
    ("6600", "us-east-1", "v2.3", "api_v2"). "tea" and "coffee" are words, so a sentence that
    swaps one plain word for another never counts as a value change."""
    return any(ch.isdigit() for ch in token) or any(j in token for j in "-._:/@")


def _swap_words(body: str) -> list[str]:
    return _words(_claims._without_cues(body))


def _swap(old_body: str, new_body: str) -> Optional[tuple[str, str]]:
    """(old, new) when the two sentences say the same thing term for term except one value-like
    token, ignoring correction cues ("... is eu-west-1 now"), else None."""
    return _swap_tokens(_swap_words(old_body), _swap_words(new_body))


def _swap_tokens(a: list[str], b: list[str]) -> Optional[tuple[str, str]]:
    if len(a) != len(b) or len(a) < SWAP_MIN_TOKENS:
        return None
    diff = None
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            if diff is not None:
                return None
            diff = i
    if diff is None:
        return None
    old, new = a[diff], b[diff]
    if not (_value_like(old) and _value_like(new)):
        return None
    if old in b or new in a:  # the value appears elsewhere too: not a clean swap
        return None
    shared = T.term_set(" ".join(t for i, t in enumerate(a) if i != diff))
    return (old, new) if len(shared) >= MIN_SHARED else None


def _fact_claim(content: str):
    parsed = _statement(content)
    return parsed[1] if parsed else None


def _has_value(body: str, value: str) -> bool:
    return re.search(r"(?<![\w.])" + re.escape(value) + r"(?![\w])", body.casefold()) is not None


def _same_frame(a, b) -> bool:
    shared = a.frame & b.frame
    return len(shared) >= MIN_SHARED and (a.frame <= b.frame or b.frame <= a.frame)


# On ASCII this is exactly a value-like _WORD token: an ASCII digit or
# underscore, or an internal joiner between two word characters.
_ASCII_VALUE = re.compile(r"[0-9_]|\w[-.:/@](?=\w)", re.ASCII)


def _has_value_token(text: str) -> bool:
    if text.isascii():
        return _ASCII_VALUE.search(text) is not None
    return any(_value_like(w) for w in _words(text))


class Checker:
    """Checks episodes against the keyed facts readable from ``scopes``. Reads lazily, at most
    once per packet, and only when an excerpt holds a recognised slot. Never writes."""

    def __init__(self, store, scopes: Sequence[str], *, inherit: bool = True,
                 shadowed_user_keys: Sequence[str] = ()):
        self._store = store
        self._scopes = list(scopes)
        self._inherit = inherit
        self._shadowed_user_keys = shadowed_user_keys
        self._facts: Optional[list] = None
        self._swap_facts: Optional[dict[int, list]] = None
        self._versions: dict[str, list] = {}

    def facts(self) -> list:
        if self._facts is None:
            rows = self._store.keyed_facts(self._scopes, inherit=self._inherit, limit=FACT_SCAN,
                                           shadowed_user_keys=self._shadowed_user_keys) if self._scopes else []
            self._facts = [m for m in rows if _prov.injectable(m.kind, m.content, m.meta, m.source)[0]]
        return self._facts

    def _older(self, fact) -> list:
        if fact.id not in self._versions:
            chain = self._store.history(scope=fact.scope, key=fact.key)
            self._versions[fact.id] = [v for v in chain if v.id != fact.id and v.superseded_by and v.deleted_at is None]
        return self._versions[fact.id]

    def _match(self, episode, body: str, claim) -> Optional[StaleSpan]:
        for fact in self.facts():
            if fact.created_at <= episode.created_at:  # a tie is doubt: keep the excerpt
                continue
            current = _fact_claim(fact.content)
            if current is None or current.attribute != claim.attribute or current.value == claim.value:
                continue
            if _has_value(body, current.value):
                continue
            rule = RULE_KEYED if _same_frame(claim, current) else ""
            if not rule:
                for old in self._older(fact):
                    before = _fact_claim(old.content)
                    if (before is not None and before.attribute == claim.attribute
                            and before.value == claim.value and _same_frame(claim, before)):
                        rule = RULE_SUPERSEDED
                        break
            if rule:
                return StaleSpan(body, claim.value, fact.key, fact.id, current.value, fact.created_at, rule)
        return None

    def _swap_match(self, episode, body: str) -> Optional[StaleSpan]:
        """A sentence a keyed fact repeats word for word except one value-like token (no slot
        pattern needed: "Our primary cloud region is us-east-1." vs "... is eu-west-1 now.")."""
        facts = self.facts()
        if not facts or facts[0].created_at <= episode.created_at:
            return None
        words = _swap_words(body)
        if len(words) < SWAP_MIN_TOKENS:
            return None
        # Preserve newest-first order. A later check may inspect an older episode,
        # so apply the time cutoff at lookup, never when building the buckets.
        if self._swap_facts is None:
            self._swap_facts = {}
            for fact in facts:
                current = _plain(fact.content)
                if current:
                    tokens = _swap_words(current)
                    self._swap_facts.setdefault(len(tokens), []).append((fact, tokens))
        for fact, tokens in self._swap_facts.get(len(words), ()):
            if fact.created_at <= episode.created_at:
                break
            pair = _swap_tokens(words, tokens)
            if pair:
                return StaleSpan(body, pair[0], fact.key, fact.id, pair[1], fact.created_at, RULE_SWAP)
        return None

    @staticmethod
    def _echo(sentence: str, flagged: Sequence[StaleSpan]) -> Optional[StaleSpan]:
        """A short acknowledgement in the same excerpt that repeats a flagged old value and states
        no other value ("Assistant: Noted, port 4400.")."""
        body = _plain(sentence)
        if body is None:
            return None
        words = _words(body)
        if len(words) > ECHO_TOKENS:
            return None
        values = {w for w in words if _value_like(w)}
        for s in flagged:
            if values == {s.old_value} and s.rule != RULE_ECHO:
                return StaleSpan(body, s.old_value, s.key, s.fact_id, s.value, s.since, RULE_ECHO)
        return None

    def __call__(self, episode) -> Optional[Verdict]:
        """The stale sentences in ``episode``, or None when it has none."""
        parts = [s for s in _SPLIT.split(episode.content or "") if s.strip()]
        statements = [(s, _statement(s)) for s in parts]
        valued = any(_has_value_token(s) for s in parts)
        if not valued and not any(st for _, st in statements):
            return None
        hits: list[Optional[StaleSpan]] = []
        for sentence, st in statements:
            hit = self._match(episode, *st) if st else None
            if hit is None and valued:
                body = _plain(sentence)
                if body and _has_value_token(body):
                    hit = self._swap_match(episode, body)
            hits.append(hit)
        flagged = [h for h in hits if h]
        if not flagged:
            return None
        spans: list[StaleSpan] = []
        keep: list[str] = []
        for (sentence, _), hit in zip(statements, hits):
            hit = hit or self._echo(sentence, flagged)
            if hit:
                spans.append(hit)
            else:
                keep.append(sentence)
        # A leftover sentence that names some other value is information, not an acknowledgement.
        whole = all(_statement(s) is None and len(T.tokens(_ROLE.sub("", s))) <= ACK_TOKENS
                    and not _has_value_token(_ROLE.sub("", s)) for s in keep)
        redacted = episode.content
        for s in spans:
            redacted = redacted.replace(s.span, OMITTED, 1)
        return Verdict(tuple(spans), whole, redacted)


def check(store, episode, scopes: Sequence[str], *, inherit: bool = True) -> Optional[Verdict]:
    """One-off check of a single episode (receipts use this)."""
    return Checker(store, scopes, inherit=inherit)(episode)
