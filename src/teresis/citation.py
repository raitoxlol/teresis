"""Format source citations for vault notes and memory receipts."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING

from .secrets import redact_secrets

if TYPE_CHECKING:
    from .store import Memory


def citation(memory: Memory) -> str:
    meta = memory.meta or {}
    source = "unknown"
    for value in (memory.source, meta.get("source"), meta.get("session_id"), meta.get("origin")):
        if isinstance(value, str) and value.strip():
            source = " ".join(redact_secrets(value)[0].split())
            break
    added = datetime.fromtimestamp(memory.created_at, timezone.utc).date().isoformat()
    return f"[source: {source}; added: {added}]"
