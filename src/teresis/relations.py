"""Typed relations derived from the rule-based claim slots.

A relation is only a tuple plus a join back to its evidence row. The rules are deliberately
small: slots without a useful predicate class produce no relation.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from . import claims as _claims

PREFERS = "prefers"
USES = "uses"
LISTENS_ON = "listens_on"
LOCATED_IN = "located_in"
SCHEDULED_AT = "scheduled_at"

PREDICATES = frozenset({PREFERS, USES, LISTENS_ON, LOCATED_IN, SCHEDULED_AT})
ORIGIN = "rule-extract"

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
    claim = _claims.parse(content or "")
    if claim is None or claim.polarity & _NEGATIVE:
        return None
    spec = _SLOT_RELATIONS.get(claim.attribute)
    if spec is None:
        return None
    subject, predicate = spec
    return RelationTuple(subject, predicate, claim.value)


def relation_id(evidence_id: str, predicate: str, subject: str, object_: str) -> str:
    """Stable id of one derived tuple: sha256 of its evidence id and tuple values."""
    key = json.dumps([evidence_id, predicate, subject, object_], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(key.encode("utf-8")).hexdigest()
