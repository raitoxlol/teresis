"""Opt-in C++ journal for branching agent work. One trusted project per file."""
from __future__ import annotations

from os import PathLike, fsdecode
from typing import Sequence

from ._mmap_native import AgentEngine, AgentEntry as Entry, AgentRecord as Record
from ._mmap_native import AgentResult as Result, AgentStatus as Status

__all__ = ["AgentStore", "Entry", "Record", "Result", "Status"]


class AgentStore:
    """Request IDs are unique across this file. Retry with exactly the same arguments."""

    def __init__(self, path: str | PathLike[str], *, branch: str = "main"):
        path = fsdecode(path)
        if not path.endswith(".agent") or "\0" in path:
            raise ValueError("use a separate .agent journal")
        self.branch = branch
        self._engine = AgentEngine(path)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._engine = None

    def _open(self):
        if self._engine is None:
            raise RuntimeError("store closed")
        return self._engine

    def checkpoint(self) -> int:
        """Append index segments for new records only. Return the number indexed."""
        return self._open().checkpoint()

    def get(self, key: str, *, at: int = 0) -> Record:
        """ID zero means absent, erased or invalidated. Revision zero selects the latest view."""
        return self._open().get(self.branch, key, at)

    def search(self, text: str = "", *, vector: Sequence[float] = (), k: int = 5, at: int = 0,
               expanded: bool = False) -> list[Record]:
        return self._open().search(self.branch, text, vector, k, at, expanded)

    def write(self, request: str, entries: Sequence[Entry]) -> Result:
        """Unconditional atomic import or trusted edit. Agents should use publish."""
        return self._open().commit("write", request, self.branch, "", "", 0, entries)

    def fork(self, request: str, child: str) -> Result:
        return self._open().commit("fork", request, self.branch, "", child, 0, [])

    def merge(self, request: str, child: str) -> Result:
        """Atomically publish a direct child's edits and seal that child."""
        return self._open().commit("merge", request, self.branch, "", child, 0, [])

    def sync(self, session: str) -> Status:
        """Unacknowledged corrections, including keys previously observed as absent."""
        return self._open().status(self.branch, session)

    def observe(self, request: str, session: str, keys: Sequence[str], *, version: int) -> Result:
        """Pass max(sync.head, sync.receipt). Read the keys at the returned revision."""
        return self._open().commit("observe", request, self.branch, session, "", version,
                                   [Entry(key) for key in keys])

    def acknowledge(self, request: str, session: str, *, version: int) -> Result:
        """Accept the exact corrections shown by sync. Reconsider pending writes afterwards."""
        return self._open().commit("ack", request, self.branch, session, "", version, [])

    def publish(self, request: str, session: str, entries: Sequence[Entry], *, receipt: int) -> Result:
        """Write against a durable read receipt, including the observed destination."""
        return self._open().commit("publish", request, self.branch, session, "", receipt, entries)
