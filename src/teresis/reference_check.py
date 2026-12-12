"""Check cited revisions against one exact scope authorized by the caller."""

import re
from functools import cache

from . import decisions
from .facts import ScopeFacts
from .store import _corrections

_MAX_LINKS = 64


def _validate(references):
    if not isinstance(references, list) or not 1 <= len(references) <= 50:
        raise ValueError("references must be a list of 1 to 50 records")
    for position, ref in enumerate(references, 1):
        if not isinstance(ref, dict):
            raise ValueError(f"reference {position} must be an object")
        mid, revision = ref.get("id"), ref.get("revision")
        if not isinstance(mid, str) or len(mid) > 128 or not mid.strip():
            raise ValueError(f"reference {position} needs a nonempty id of at most 128 characters")
        if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{16}", revision):
            raise ValueError(f"reference {position} needs a revision of 16 lowercase hexadecimal digits")
        if "scope" in ref and not isinstance(ref["scope"], str):
            raise ValueError(f"reference {position} scope must be a string")


def _endpoint(step, mid):
    seen = set()
    for _ in range(_MAX_LINKS + 1):
        if mid in seen or not (link := step(mid)):
            return None
        seen.add(mid)
        mid, revision = link
        if revision is not None:
            return link
    return None


def check(store, scope: str, references: list[dict]) -> dict:
    """Report freshness in input order. Only visible endpoints have an ID and revision."""
    _validate(references)
    counts = dict(current=0, edited=0, replaced=0, unavailable=0)
    items = []
    with store._snapshot():
        view = ScopeFacts(store, scope)

        @cache
        def step(mid):
            """Share links across citations without retaining text or bypassing the per-path limit."""
            try:
                memory = view.linked(mid)
                if not memory or any((fix := view.linked(fid)) and not fix.retired for fid in _corrections(memory)):
                    return None
                if memory.superseded_by is None:
                    return memory.id, memory.revision
                # ScopeFacts preloads support only for active subjects.
                if decisions.support(store, mid) is False:
                    return None
                return memory.superseded_by, None
            except (ValueError, RecursionError):
                # Malformed legacy metadata or an undecodable ID invalidates this path only.
                return None

        for position, ref in enumerate(references, 1):
            item = {"position": position, "status": "unavailable"}
            if ref.get("scope", scope) == scope and (endpoint := _endpoint(step, ref["id"])):
                mid, revision = endpoint
                if mid != ref["id"]:
                    status = "replaced"
                else:
                    status = "current" if revision == ref["revision"] else "edited"
                item.update(status=status, current_id=mid, current_revision=revision)
            counts[item["status"]] += 1
            items.append(item)
    return {"scope": scope, "all_current": counts["current"] == len(items), "counts": counts, "items": items}
