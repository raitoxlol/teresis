"""Small per-store log-weight adjustments from trusted, explicit recall feedback."""

from __future__ import annotations

import math
from collections import Counter

from .memory import Memory

_GROUPS = {"fts": ("fts", "tfidf_cos", "phrase", "rm3"), "trigram": ("trigram",), "vector": ("vector",)}
_MAX_ADJUSTMENT = 0.40
_RETAIN = 0.985
_STEP = 0.04


def groups_for(channels):
    return tuple(group for group, names in _GROUPS.items() if any(ch in channels for ch in names))


def multipliers(rows):
    return {
        group: math.exp(max(-_MAX_ADJUSTMENT, min(_MAX_ADJUSTMENT, adjustment)))
        for group, adjustment in rows if group in _GROUPS and math.isfinite(adjustment)
    }


def record(store, used, corrected):
    if len(used) + len(corrected) > 16:
        raise ValueError("at most 16 recalled memories per feedback event")
    items = [(m, 1) for m in used] + [(m, -1) for m in corrected]
    ids = {m.id for m, _ in items}
    if len(ids) != len(items):
        raise ValueError("each recalled memory may be labeled only once per event")
    if not ids:
        return 0
    with store._write() as c:
        where, params = store._active_sql()
        current = {r["id"]: Memory.from_row(r) for r in c.execute(
            f"SELECT m.* FROM memories m WHERE {where} AND m.id IN ({','.join('?' * len(ids))})",
            [*params, *sorted(ids)],
        )}
        signal = Counter()
        count = 0
        for m, sign in items:
            if m.id not in current or current[m.id].revision != m.revision:
                continue
            groups = (m.why or {}).get("adaptive_channels", ())
            parts = (m.why or {}).get("channels", {})
            if "vector" not in groups or len(groups) < 2:
                continue
            # Center credit on the channels that were actually available to compete.
            values = {group: max(parts.get(ch, 0.0) for ch in _GROUPS[group]) for group in groups}
            mean = sum(values.values()) / len(values)
            for group, value in values.items():
                signal[group] += sign * (value - mean)
            count += 1
        if count:
            c.execute("UPDATE retrieval_weights SET adjustment=adjustment*?", (_RETAIN,))
            for group, value in signal.items():
                delta = _STEP * value / count
                c.execute(
                    "INSERT INTO retrieval_weights VALUES (?, ?) ON CONFLICT(channel) DO UPDATE SET "
                    "adjustment=max(?, min(?, adjustment+excluded.adjustment))",
                    (group, delta, -_MAX_ADJUSTMENT, _MAX_ADJUSTMENT),
                )
    return count
