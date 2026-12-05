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
OMITTED = "[stale span omitted]"
MIN_SHARED = 2   # non-value terms a sentence must share with the fact
ACK_TOKENS = 3   # a leftover sentence this short ("Noted.") does not keep an excerpt alive
FACT_SCAN = 200  # keyed facts read per packet, newest first

_ROLE = re.compile(r"^\s*(?:user|assistant|human|ai|system|tool)\s*:\s*", re.I)
_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
_PAST = re.compile(r"\b(?:used\s+to|was|were|previously|formerly|originally|before|earlier|old)\b", re.I)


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


def _fact_claim(content: str):
    parsed = _statement(content)
    return parsed[1] if parsed else None


def _has_value(body: str, value: str) -> bool:
    return re.search(r"(?<![\w.])" + re.escape(value) + r"(?![\w])", body.casefold()) is not None


def _same_frame(a, b) -> bool:
    shared = a.frame & b.frame
    return len(shared) >= MIN_SHARED and (a.frame <= b.frame or b.frame <= a.frame)


class Checker:
    """Checks episodes against the keyed facts readable from ``scopes``. Reads lazily, at most
    once per packet, and only when an excerpt holds a recognised slot. Never writes."""

    def __init__(self, store, scopes: Sequence[str], *, inherit: bool = True):
        self._store = store
        self._scopes = list(scopes)
        self._inherit = inherit
        self._facts: Optional[list] = None
        self._versions: dict[str, list] = {}

    def facts(self) -> list:
        if self._facts is None:
            rows = self._store.keyed_facts(self._scopes, inherit=self._inherit, limit=FACT_SCAN) if self._scopes else []
            self._facts = [m for m in rows if _prov.injectable(m.kind, m.content, m.meta, m.source)[0]]
        return self._facts

    def _older(self, fact) -> list:
        if fact.id not in self._versions:
            chain = self._store.history(scope=fact.scope, key=fact.key)
            self._versions[fact.id] = [v for v in chain if v.id != fact.id and v.superseded_by and not v.deleted_at]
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

    def __call__(self, episode) -> Optional[Verdict]:
        """The stale sentences in ``episode``, or None when it has none."""
        parts = [s for s in _SPLIT.split(episode.content or "") if s.strip()]
        statements = [(s, _statement(s)) for s in parts]
        if not any(st for _, st in statements):
            return None
        spans: list[StaleSpan] = []
        keep: list[str] = []
        for sentence, st in statements:
            hit = self._match(episode, *st) if st else None
            if hit:
                spans.append(hit)
            else:
                keep.append(sentence)
        if not spans:
            return None
        whole = all(_statement(s) is None and len(T.tokens(_ROLE.sub("", s))) <= ACK_TOKENS for s in keep)
        redacted = episode.content
        for s in spans:
            redacted = redacted.replace(s.span, OMITTED, 1)
        return Verdict(tuple(spans), whole, redacted)


def check(store, episode, scopes: Sequence[str], *, inherit: bool = True) -> Optional[Verdict]:
    """One-off check of a single episode (receipts use this)."""
    return Checker(store, scopes, inherit=inherit)(episode)
