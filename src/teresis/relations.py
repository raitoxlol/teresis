"""Typed relations derived from the rule-based claim slots.

A relation is only a tuple plus a join back to its evidence row. The rules are deliberately
small: slots without a useful predicate class produce no relation.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from . import claims as _claims

PREFERS = "prefers"
USES = "uses"
LISTENS_ON = "listens_on"
LOCATED_IN = "located_in"
SCHEDULED_AT = "scheduled_at"
OWNS = "owns"

PREDICATES = frozenset({PREFERS, USES, LISTENS_ON, LOCATED_IN, SCHEDULED_AT, OWNS})
ORIGIN = "rule-extract"

_OWNS_RE = re.compile(
    r"^\s*([A-Z][A-Za-z0-9_.-]{1,40}(?:\s+[A-Z][A-Za-z0-9_.-]{1,40})?)\s+"
    r"(?:owns|maintains|leads)\s+([A-Za-z0-9][A-Za-z0-9 _./-]{1,80}?)(?:[.!?,;]|$)"
)
_OWNS_BAD_FIRST = frozenset({
    "this", "that", "these", "those", "it", "they", "we", "you", "nobody", "no", "none",
    "nothing", "someone", "anyone", "everyone", "if", "when", "while", "because", "although",
    "whether", "unless", "here", "there", "what", "who", "which", "since", "after", "before",
})
_OWNS_BAD_SECOND = frozenset({
    "barely", "usually", "always", "never", "mostly", "rarely", "only", "still", "also", "just",
})
_OWNS_BAD_OBJ_HEAD = frozenset({"to", "into", "from", "with", "by", "in", "at", "on", "out", "up", "off", "back"})

# claim slot -> (subject, predicate). python and floor intentionally abstain.
_SLOT_RELATIONS = {
    "editor": ("user", PREFERS),
    "database": ("project", USES),
    "host": ("project", USES),
    "port": ("project", LISTENS_ON),
    "city": ("user", LOCATED_IN),
    "deploy_day": ("project", SCHEDULED_AT),
    "interval": ("project", SCHEDULED_AT),
    "time": ("project", SCHEDULED_AT),
}

_NEGATIVE = frozenset({"never", "not", "no", "stop", "avoid", "without"})


@dataclass(frozen=True)
class RelationTuple:
    subject: str
    predicate: str
    object: str


def extract(content: str) -> RelationTuple | None:
    """The one typed relation a claim-bearing row states, or None when the rules abstain."""
    text = content or ""
    claim = _claims.parse(text)
    if claim is not None and not (claim.polarity & _NEGATIVE):
        spec = _SLOT_RELATIONS.get(claim.attribute)
        if spec is not None:
            subject, predicate = spec
            return RelationTuple(subject, predicate, claim.value)
    low = text.lower()
    if not any(f" {w} " in f" {low} " for w in _NEGATIVE):
        m = _OWNS_RE.match(text)
        if m:
            subj = m.group(1).strip()
            subj_words = subj.lower().split()
            raw_obj = m.group(2).strip()
            first_obj = raw_obj.lower().split()[0] if raw_obj else ""
            if (subj_words[0] not in _OWNS_BAD_FIRST
                    and (len(subj_words) == 1 or subj_words[1] not in _OWNS_BAD_SECOND)
                    and first_obj not in _OWNS_BAD_OBJ_HEAD):
                obj = re.sub(r"^(?:the|a|an)\s+", "", raw_obj, flags=re.I)
                if subj and obj and len(obj.split()) <= 6:
                    return RelationTuple(subj, OWNS, obj)
    return None


def relation_id(evidence_id: str, predicate: str, subject: str, object_: str) -> str:
    """Stable id of one derived tuple: sha256 of its evidence id and tuple values."""
    key = json.dumps([evidence_id, predicate, subject, object_], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(key.encode("utf-8")).hexdigest()
