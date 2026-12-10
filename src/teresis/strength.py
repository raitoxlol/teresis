"""Outcome-weighted memory strength, with bounded diminishing returns."""
from __future__ import annotations
import hashlib
import hmac
import math

MAX_IDENTITIES = 64

# Feedback about one wording; a replacement with different content starts fresh.
OUTCOME_FIELDS = frozenset({"last_confirmed_at", "stale_count", "helped_agents", "helped_sessions",
                            "wrong_here", "feedback_outcomes", "helpful_count", "unhelpful_count",
                            "last_feedback_at"})

def tag(value: str | None, key: bytes) -> str:
    """An opaque, stable stand-in for a reporter id (agent, session or scope).

    Keyed with a per-database secret that no tool returns, so readers of a shared memory can
    neither read nor confirm a guessed reporter; distinct ids still count as distinct."""
    if not value:
        return ""
    return "h:" + hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()[:16]

def count(value) -> int:
    """A stored counter as a non-negative int; anything malformed counts as 0."""
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0

def carry_outcomes(meta: dict, old_content: str, new_content: str) -> dict:
    """``meta`` for a replacement: feedback stays only when the text is unchanged."""
    if (old_content or "").strip() == (new_content or "").strip():
        return dict(meta)
    return {k: v for k, v in meta.items() if k not in OUTCOME_FIELDS}

def _count(meta: dict, key: str) -> int:
    value = meta.get(key, [])
    return len(value) if isinstance(value, list) else 0

def prior(meta: dict) -> float:
    """Small bounded multiplicative prior. Each distinct helped agent/session adds less."""
    agents = _count(meta, "helped_agents")
    sessions = _count(meta, "helped_sessions")
    # At most +0.10, preserving relevance as the dominant signal.
    return 1.0 + min(0.10, 0.04 * (1 - math.exp(-agents / 2)) + 0.06 * (1 - math.exp(-sessions / 3)))

def add_identity(meta: dict, key: str, value: str | None) -> None:
    if not value:
        return
    values = meta.setdefault(key, [])
    if not isinstance(values, list):
        values = meta[key] = []
    if value not in values:
        values.append(value)
        del values[:-MAX_IDENTITIES]


REPORTER_FIELDS = ("helped_agents", "helped_sessions", "wrong_here")
# Reader-facing counts are always derived from REPORTER_FIELDS, never stored or accepted.
COUNT_FIELDS = tuple(k + "_count" for k in REPORTER_FIELDS)

def public_meta(meta):
    """``meta`` with reporter tags replaced by counts derived from them (for replies to readers)."""
    if not isinstance(meta, dict) or not any(k in meta for k in (*REPORTER_FIELDS, *COUNT_FIELDS)):
        return meta
    out = {k: v for k, v in meta.items() if k not in REPORTER_FIELDS and k not in COUNT_FIELDS}
    for k in REPORTER_FIELDS:
        v = meta.get(k)
        if isinstance(v, (list, dict)):
            out[k + "_count"] = len(v)
    return out

def without_reporters(meta):
    """``meta`` minus reporter tags and count aliases (for anything that leaves this database
    for a peer)."""
    if not isinstance(meta, dict):
        return meta
    return {k: v for k, v in meta.items() if k not in REPORTER_FIELDS and k not in COUNT_FIELDS}


def bound_reports(reports: dict) -> None:
    """Keep ``wrong_here`` bounded: at most MAX_IDENTITIES agents per scope and scopes overall,
    dropping the oldest reports first."""
    def newest(v):
        if isinstance(v, dict):
            return max((x for x in v.values() if isinstance(x, (int, float))), default=0)
        return v if isinstance(v, (int, float)) else 0
    for place in reports.values():
        if isinstance(place, dict) and len(place) > MAX_IDENTITIES:
            for k in sorted(place, key=lambda k: newest(place[k]))[:len(place) - MAX_IDENTITIES]:
                del place[k]
    if len(reports) > MAX_IDENTITIES:
        for k in sorted(reports, key=lambda k: newest(reports[k]))[:len(reports) - MAX_IDENTITIES]:
            del reports[k]
