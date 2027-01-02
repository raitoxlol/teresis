"""Disclosure checks shared by project summaries, checkpoints and cited answers."""

import re

from . import decisions, hermes_capture, provenance, rendering, secrets, threats
from .memory import Memory


def safe_label(value, size):
    label = rendering.prompt_label(value)
    if threats.first_threat(label) or provenance.wrapper_shaped(label) or secrets.contains_secret(label):
        return ""
    return rendering.trim(label, size)


def eligible_record(kind, source, meta):
    return (kind.casefold() not in ("episode", "candidate", "capture")
            and source not in (hermes_capture.NATIVE, "hermes:tool-receipt", "hermes:pre-compress")
            and isinstance(meta, dict) and "capture_id" not in meta and "native_digest" not in meta)


class ScopeFacts:
    """Apply the same clock, scope and disclosure checks to reads, saves and links."""

    def __init__(self, store, scope, *, bulk=False):
        self.store = store
        self.scope = scope
        self.now = store._read_time()
        self.support = (decisions.live_states(store, [scope], now=self.now).get if bulk
                        else decisions.support_reader(store, self.now))

    def allows(self, m):
        return self.support(m.id) is not False and self.disclosable(m)

    @staticmethod
    def disclosable(m):
        """Independent of support, so a blocker can cite a safe subject without quoting it."""
        return (eligible_record(m.kind, m.source, m.meta)
                and m.id and (re.fullmatch("[0-9a-f]{16}", m.id) or safe_label(m.id, 128) == m.id)
                and provenance.injectable(m.kind, m.content, m.meta, m.source)[0])

    def linked(self, mid):
        row = self.store._conn.execute(
            "SELECT * FROM memories WHERE scope=? AND id=? AND deleted_at IS NULL "
            "AND (expires_at IS NULL OR expires_at>?)", (self.scope, mid, self.now)).fetchone()
        if row and self.allows(memory := Memory.from_row(row)):
            return memory
        return None
