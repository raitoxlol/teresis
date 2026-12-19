"""One agent's account of what a native store has told it.

An agent's context keeps every fact it was ever given, including the ones that
have since changed. A briefing remembers what was delivered, sends each record
once, and reports when something already delivered stops holding.
"""
from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, Iterable, Sequence

from ._mmap_native import Briefing as _Native
from ._mmap_native import Change, Correction, Evidence, Node, Update

if TYPE_CHECKING:
    from .mmap_store import MmapStore

__all__ = ["Briefing", "Change", "Correction", "Update", "quote", "render"]

_EXCERPT = 160
_MAX_RECORD = 4000
_FORMAT = 1


def quote(text: str, limit: int = _MAX_RECORD) -> str:
    # One line of JSON: stored text cannot forge another entry or a heading.
    cut = f" [{len(text) - limit} more characters]" if len(text) > limit else ""
    return json.dumps(text[:limit], ensure_ascii=False) + cut


def _entry(node: Node) -> str:
    stale = " (out of date: something it was worked out from has changed)" if node.stale_hops else ""
    return f"[#{node.id}]{stale} {quote(node.content)}"


def _correction(c: Correction) -> str:
    told = f"[#{c.told.id}] {quote(c.told.content, _EXCERPT)}"
    if c.change == Change.REPLACED:
        return f"{told} is no longer current. It now reads {_entry(c.now)}."
    if c.change == Change.UNDERCUT:
        return (f"{told} no longer holds. It was worked out from [#{c.cause.id}] "
                f"{quote(c.cause.content, _EXCERPT)}, which now reads {_entry(c.now)}. "
                "Redo it before relying on it.")
    return f"{told} is disputed by {_entry(c.now)}. Do not rely on either until that is settled."


def render(update: Update) -> str:
    """Plain text for a model: corrections first, then anything new. Empty if there is no news."""
    parts = []
    if update.corrections:
        parts.append("CORRECTIONS. These replace what you were told earlier:")
        parts.extend(f"- {_correction(c)}" for c in update.corrections)
    if update.fresh:
        parts.append("NEW:")
        parts.extend(f"- {_entry(node)}" for node in update.fresh)
    if update.known:
        parts.append("ALSO MATCHES, already told to you: " + ", ".join(f"[#{i}]" for i in update.known))
    return "\n".join(parts)


class Briefing:
    """Deliver records once, take them back when they change, and refuse writes on retracted premises.

    Every update reports its news exactly once, so pass all of it to the agent. Use one briefing per
    agent context, and call `reset()` when that context is cleared or compacted.
    """

    def __init__(self, store: MmapStore, saved: str | None = None):
        self._store = store
        engine = store._open()
        if saved is None:
            self._native = _Native(engine)
            return
        state = self._load(saved)
        try:
            self._native = _Native(engine, state)
        except TypeError:
            raise ValueError("invalid briefing state") from None

    @staticmethod
    def _load(saved: str) -> tuple:
        try:
            data = json.loads(saved)
            if data["format"] != _FORMAT:
                raise ValueError
            return (data["synced"], data["watched"], data["fingerprint"], [tuple(t) for t in data["told"]],
                    data["absent"], [tuple(w) for w in data["watches"]])
        except (KeyError, TypeError, ValueError):
            raise ValueError("invalid briefing state") from None

    def _open(self) -> _Native:
        self._store._open()
        return self._native

    def save(self) -> str:
        """Serialize the account, so another process can continue the same agent context."""
        synced, watched, fingerprint, told, absent, watches = self._open().state()
        return json.dumps(dict(format=_FORMAT, synced=synced, watched=watched, fingerprint=fingerprint,
                               told=told, absent=absent, watches=watches), separators=(",", ":"))

    def told(self) -> dict[int, bool]:
        """IDs this agent holds, mapped to whether each one still stands."""
        return {id: not undercut for id, undercut, _ in self._open().state()[3]}

    def ask(self, question: str, vectors: Sequence[Sequence[float]] = (), k: int = 5, *,
            watch: bool = False) -> Update:
        """Corrections, then matches the agent has not seen. `watch` repeats the question on later syncs."""
        return self._open().ask(question, vectors, k, watch=watch)

    def look(self, key: str) -> Update:
        """Read one keyed record. An absent key is remembered, and reported if it later appears."""
        return self._open().look(key)

    def sync(self) -> Update:
        """Everything that changed for this agent since the last call. Cheap when nothing was committed."""
        return self._open().sync()

    def wait(self, timeout: float) -> Update:
        """Block until a commit, from any process, gives this agent news or the timeout passes."""
        deadline = time.monotonic() + timeout
        pause = 0.002
        while True:
            update = self.sync()
            left = deadline - time.monotonic()
            if update.corrections or update.fresh or left <= 0:
                return update
            time.sleep(min(pause, left))
            pause = min(pause * 1.5, 0.05)

    def add(self, content: str, vectors: Sequence[Sequence[float]] = (), *, key: str = "", replaces: int = 0,
            evidence: Sequence[Evidence] = (), session: str = "", timeout: float = 0.0) -> Update:
        """Write only if everything this agent was told still stands, and it has seen what it replaces.

        `written` is the new ID, or 0 if the write was withheld. In that case nothing was saved and the
        update says what changed, or shows the record this would have overwritten unseen. The check and the commit hold the same writer lease, across processes.
        `timeout` is how long to retry while another writer holds the lease.
        """
        return self._retry(timeout, lambda: self._open().add(
            content, vectors, key=key, replaces=replaces, evidence=evidence, session=session))

    def derive(self, content: str, inputs: Sequence[int], *, key: str = "", repair: int = 0,
               vectors: Sequence[Sequence[float]] = (), session: str = "", timeout: float = 0.0) -> Update:
        """`MmapStore.derive` under the same guard as `add`."""
        return self._retry(timeout, lambda: self._open().derive(
            content, inputs, key=key, repair=repair, vectors=vectors, session=session))

    @staticmethod
    def _retry(timeout, write):
        deadline = time.monotonic() + timeout
        while True:
            try:
                return write()
            except RuntimeError as exc:
                if str(exc) != ".teresis writer busy" or time.monotonic() >= deadline:
                    raise
            time.sleep(0.001)

    def forget(self, ids: Iterable[int]) -> None:
        """Stop tracking records that were removed from the agent's context."""
        self._open().forget(list(ids))

    def reset(self) -> None:
        """Start over after the agent's context was cleared or compacted."""
        self._open().reset()
