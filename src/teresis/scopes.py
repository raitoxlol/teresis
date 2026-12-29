"""Scope paths, and the scope/cutoff/revision fields that tombstones carry."""

from __future__ import annotations

import json
from typing import Any, Iterable


def scope_chain(scope: str) -> list[str]:
    """'project/teresis/agent-a' -> ['project/teresis/agent-a', 'project/teresis', 'project', 'global']."""
    # Writes trim only outer slashes. Never turn project//a into its sibling project/a.
    path = scope.strip("/")
    chain = []
    while path:
        chain.append(path)
        path = path.rpartition("/")[0].rstrip("/")
    if "global" not in chain:
        chain.append("global")
    return chain


def _tomb_scopes(raw: Any) -> list[str]:
    """The scopes a tombstone names: one scope string, a list, or a JSON-encoded list."""
    if isinstance(raw, str) and raw.lstrip().startswith("["):
        try:
            raw = json.loads(raw)
        except ValueError:
            pass
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    return [s for s in (str(v).strip().strip("/") for v in items if v) if s]


def _scope_field(scopes: list[str]) -> str:
    """Tombstone ``scope`` value: a plain string for one scope (older readers), else a JSON list."""
    return scopes[0] if len(scopes) == 1 else json.dumps(scopes)


def _merged_scope(*raws: Any) -> str | None:
    """The tombstone ``scope`` value covering every scope any of ``raws`` names (None: none named)."""
    scopes = sorted({s for raw in raws for s in _tomb_scopes(raw)})
    return _scope_field(scopes) if scopes else None


def _revision_set(raw: Any) -> frozenset[str]:
    """Revision hashes from one string, a list, or the JSON list stored in ``tombstones.revisions``."""
    if isinstance(raw, str) and raw.lstrip().startswith("["):
        try:
            raw = json.loads(raw)
        except ValueError:
            return frozenset()
    items = [raw] if isinstance(raw, str) else raw if isinstance(raw, (list, tuple, set, frozenset)) else []
    return frozenset(v for v in items if isinstance(v, str) and v)


def _parse_scope_cutoffs(raw: Any, scope: Any = None, fallback_cut: float | None = None) -> dict[str, float]:
    """Per-scope cutoff map ``{scope_or_empty: float}``; ``{}`` means revision-only (no cutoff)."""
    if raw is not None:
        obj = raw
        if isinstance(raw, str):
            try:
                obj = json.loads(raw)
            except ValueError:
                obj = {}
        if isinstance(obj, dict):
            out: dict[str, float] = {}
            for k, v in obj.items():
                if v is None:
                    continue
                try:
                    out[str(k).strip().strip("/")] = float(v)
                except (TypeError, ValueError):
                    continue
            return out
        return {}
    if fallback_cut is None:
        return {}
    scopes = _tomb_scopes(scope)
    return {s: float(fallback_cut) for s in scopes} if scopes else {"": float(fallback_cut)}


def _cutoff_for_scope(cutoffs: dict[str, float], scope: str | None) -> float | None:
    """Cutoff that applies to ``scope`` from a per-scope map (unscoped ``""`` covers every scope)."""
    vals: list[float] = []
    if "" in cutoffs:
        vals.append(cutoffs[""])
    if scope:
        key = str(scope).strip().strip("/")
        if key in cutoffs:
            vals.append(cutoffs[key])
    return max(vals) if vals else None


def _parse_rev_bounds(raw: Any, revs: Iterable[str] = (), fallback_bound: float | None = None) -> dict[str, float]:
    """Per-revision legacy-match bound map ``{rev_hash: float}``."""
    out: dict[str, float] = {}
    if raw is not None:
        obj = raw
        if isinstance(raw, str):
            try:
                obj = json.loads(raw)
            except ValueError:
                obj = {}
        if isinstance(obj, dict):
            for k, v in obj.items():
                if not isinstance(k, str) or not k or v is None:
                    continue
                try:
                    out[k] = float(v)
                except (TypeError, ValueError):
                    continue
    if fallback_bound is not None:
        for h in revs:
            if h not in out:
                out[h] = float(fallback_bound)
    return out
