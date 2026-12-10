"""Outcome-weighted memory strength, with bounded diminishing returns."""
from __future__ import annotations
import math

MAX_IDENTITIES = 64

# Feedback about one wording; a replacement with different content starts fresh.
OUTCOME_FIELDS = frozenset({"last_confirmed_at", "stale_count", "helped_agents", "helped_sessions",
                            "wrong_here", "feedback_outcomes", "helpful_count", "unhelpful_count",
                            "last_feedback_at"})

def count(value) -> int:
    """A stored counter as a non-negative int; anything malformed counts as 0."""
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0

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
