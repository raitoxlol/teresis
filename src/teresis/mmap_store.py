"""Opt-in native store; the SQLite MemoryStore and its callers are unchanged."""

from __future__ import annotations

import sys
from os import PathLike, fsdecode
from pathlib import Path
from typing import Sequence

try:
    from ._mmap_native import AnchorKind, Edge, Engine, EpisodicEngine, Evidence, Hit, Node, Relation
except ModuleNotFoundError as exc:
    if exc.name != "teresis._mmap_native":
        raise
    message = "The optional C++ mmap extension is not installed."
    if sys.platform == "linux" and sys.implementation.name == "cpython":
        message += (" Install a compatible Linux wheel, or build from a source checkout with "
                    "'TERESIS_BUILD_MMAP=1 python -m pip install .' and a C++20 compiler.")
    else:
        message += " The native engine requires CPython on Linux; SQLite is available without it."
    raise ImportError(message) from exc

__all__ = ["MmapStore", "EpisodicStore", "AnchorKind", "Edge", "Evidence", "Hit", "Node", "Relation"]


class MmapStore:
    """A single-file vector and evidence store using caller-provided embeddings."""

    def __init__(self, path: str | PathLike[str]):
        path = Path(fsdecode(path))
        if path.suffix != ".teresis" or "\0" in str(path):
            raise ValueError("mmap store path must end in .teresis")
        self._engine: Engine | None = Engine(str(path))

    def __enter__(self) -> MmapStore:
        self._open()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._engine = None

    def _open(self) -> Engine:
        if self._engine is None:
            raise RuntimeError("mmap store is closed")
        return self._engine

    def __len__(self) -> int:
        return len(self._open())

    def checkpoint(self) -> None:
        """Persist the current recovery index in the store. Writes are already durable."""
        self._open().checkpoint()

    @property
    def quarantined_bytes(self) -> int:
        """Number of quarantined suffix bytes; nonzero means the store is read-only."""
        return self._open().quarantined_bytes

    def add(
        self, content: str, vectors: Sequence[Sequence[float]] = (), *,
        key: str = "", replaces: int = 0, evidence: Sequence[Evidence] = (), session: str = "", infer: bool = False,
    ) -> int:
        return self._open().add(content, vectors, key=key, replaces=replaces, evidence=evidence, session=session,
                                infer=infer)

    def get(self, id: int) -> Node:
        return self._open().get(id)

    def search(
        self, query: Sequence[Sequence[float]], k: int = 5, *, include_stale: bool = False,
    ) -> list[Hit]:
        return self._open().search(query, k, include_stale=include_stale)

    def hybrid(
        self, text: str, query: Sequence[Sequence[float]] = (), k: int = 5, *, include_stale: bool = False,
    ) -> list[Hit]:
        """Fuse native lexical scores with MaxSim; included stale hits lose rank."""
        return self._open().hybrid(text, query, k, include_stale=include_stale)

    def context(self, content: str, session: str, *, key: str = "", replaces: int = 0) -> str:
        """Prefix content with up to two active preceding turns before encoding."""
        return self._open().context(content, session, key=key, replaces=replaces)

    def walk(self, start: int, depth: int = 1, *, incoming: bool = False) -> list[Edge]:
        return self._open().walk(start, depth, incoming=incoming)


class EpisodicStore:
    """Opt-in v2 .teresis store with native token MaxSim and episodic activation."""

    def __init__(self, path: str | PathLike[str]):
        path = Path(fsdecode(path))
        if path.suffix != ".teresis" or "\0" in str(path):
            raise ValueError("mmap store path must end in .teresis")
        self._engine: EpisodicEngine | None = EpisodicEngine(str(path))

    def __enter__(self) -> EpisodicStore:
        self._open()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._engine = None

    def _open(self) -> EpisodicEngine:
        if self._engine is None:
            raise RuntimeError("episodic store is closed")
        return self._engine

    def __len__(self) -> int:
        return len(self._open())

    def add(
        self, content: str, *, key: str = "", replaces: int = 0, evidence: Sequence[Evidence] = (),
        session: str = "", entities: Sequence[str] = (), temporal: Sequence[str] = (),
    ) -> int:
        """Commit an episode; an existing key or explicit replacement revises belief."""
        return self._open().add(content, key=key, replaces=replaces, evidence=evidence, session=session,
                                entities=entities, temporal=temporal)

    def get(self, id: int) -> Node:
        return self._open().get(id)

    def anchors(self, id: int) -> list[tuple[AnchorKind, str]]:
        return self._open().anchors(id)

    def search(
        self, text: str, k: int = 5, *, include_stale: bool = False, graph: bool = True,
    ) -> list[Hit]:
        """Recall relevant episodes; disable graph propagation for token-only recall."""
        return self._open().search(text, k, include_stale=include_stale, graph=graph)
