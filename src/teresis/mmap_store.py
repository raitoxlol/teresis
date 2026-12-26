"""Opt-in native store; the SQLite MemoryStore and its callers are unchanged."""

from __future__ import annotations

import platform
import sys
from os import PathLike, fsdecode
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Mapping, Sequence

if TYPE_CHECKING:
    from .briefing import Briefing

try:
    from ._mmap_native import (
        AnchorKind, Edge, Engine, EpisodicEngine, Evidence, Hit, Node, Plan, PlanStep, Relation, StepState,
    )
except ModuleNotFoundError as exc:
    if exc.name != "teresis._mmap_native":
        raise
    message = "The optional C++ mmap extension is not installed."
    supported = sys.platform == "linux" or (sys.platform == "darwin" and platform.machine() == "arm64")
    if supported and sys.implementation.name == "cpython":
        message += (" Install a compatible native wheel, or build from a source checkout with "
                    "'TERESIS_BUILD_MMAP=1 python -m pip install .' and a C++20 compiler.")
    else:
        message += " The native engine requires CPython on Linux or macOS arm64; SQLite is available without it."
    raise ImportError(message) from exc

__all__ = [
    "MmapStore", "EpisodicStore", "AnchorKind", "Edge", "Evidence", "Hit", "Node",
    "Plan", "PlanStep", "Relation", "StepState",
]


def _one_typo(a: str, b: str) -> bool:
    """A single ASCII insertion, deletion, substitution or adjacent swap."""
    if len(a) < 5 or not a.isascii() or not b.isascii() or abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), len(a))
    if len(a) < len(b):
        return not b[i].isdigit() and a[i:] == b[i+1:]
    if i == len(a) or (a[i].isdigit() and b[i].isdigit()):
        return False
    return a[i+1:] == b[i+1:] or (a[i:i+2] == b[i:i+2][::-1] and a[i+2:] == b[i+2:])


class MmapStore:
    """A vector and evidence store with concurrent opens and caller-provided embeddings."""

    def __init__(self, path: str | PathLike[str], *, read_only: bool = False):
        path = Path(fsdecode(path))
        if path.suffix != ".teresis" or "\0" in str(path):
            raise ValueError("mmap store path must end in .teresis")
        self._path = path.absolute()
        self._engine: Engine | None = Engine(str(path), read_only=read_only)

    def __enter__(self) -> MmapStore:
        self._open()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._engine = None

    def _open(self) -> Engine:
        engine = self._engine
        if engine is None:
            raise RuntimeError("mmap store is closed")
        return engine

    def __len__(self) -> int:
        return len(self._open())

    def briefing(self, saved: str | None = None) -> Briefing:
        """Track what one agent has been told, or continue from `Briefing.save()`."""
        from .briefing import Briefing
        return Briefing(self, saved)

    def rewind(self, commit: int) -> MmapStore:
        """Open a frozen copy of this store as it was right after record `commit` was saved.

        Searches rank as they did then. Rebuilds an index in memory, so keep the handle if you reuse it.
        """
        self._open()
        if commit < 1:
            raise ValueError("commit must be a positive record ID")
        past = MmapStore.__new__(MmapStore)
        past._path = self._path
        past._engine = Engine(str(self._path), read_only=True, horizon=commit)
        return past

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

    def recall(self, text: str, k: int = 5) -> list[Hit]:
        """Lexical recall with bounded reranking for explicit constraints and typos."""
        text = text.strip()
        short = 0 < k <= 50 and len(text) <= 256 and text.isascii()
        multi = short and " " in text
        versions = set()
        if "." in text:
            from .text import tokens

            versions = {t for t in tokens(text) if "." in t and t.removeprefix("v").replace(".", "").isdigit()}
        pool = max(k, 16) if multi or (k and versions) else k
        hits = self.hybrid(text, k=pool)
        if not k or (hits and not multi and not versions):
            return hits

        from .text import polarity, tokens, trigram_query

        # BM25 splits version strings on periods. Matching only the shared
        # major version must not make a different release look like a typo.
        if versions:
            return [h for h, node in zip(hits, self.get_many([h.id for h in hits]))
                    if not node.superseded_by and not node.stale_hops
                    and (versions.intersection(tokens(node.key)) or versions.intersection(tokens(node.content)))][:k]

        # Unsegmented scripts can have an entire sentence indexed as one
        # word. Only scan a short, meaningful literal on a lexical miss.
        if not hits and not text.isascii() and len(text) <= 256 and sum(c.isalnum() for c in text) >= 2:
            return self._open()._literal_search(text, min(k, 50))

        def fuzzy(value):
            query = trigram_query(value, max_grams=24)
            if not query or not query.isascii():
                return []
            return self._open().trigram_search([g[1:-1] for g in query.split(" OR ")], pool)

        terms = tokens(text)
        numbers = {t for t in terms if t.removeprefix("v").replace(".", "").isdigit()}
        if not hits:
            return [] if numbers else fuzzy(text)[:k]
        required = polarity(text)
        wanted = set(terms)
        if not wanted or len(terms) > 8 or (len(wanted) < 2 and not required):
            return hits[:k]

        # The lexical engine drops negations and can rank a shared noun above
        # the number attached to it. Keep its order when the first hit fits.
        pairs = {(a, b) for a, b in zip(terms, terms[1:]) if b in numbers and a not in numbers}
        top = self.get(hits[0].id)
        words = tokens(top.content)
        missing = wanted.difference(words)
        wrong_pair = bool(pairs) and not pairs.issubset(zip(words, words[1:]))
        if not missing and not wrong_pair and (not required or required <= polarity(top.content)):
            return hits[:k]

        typo = next(iter(missing)) if len(missing) == 1 and not numbers.intersection(missing) else ""
        if len(typo) < 5 and not numbers and not required:
            return hits[:k]
        # A common exact word can bury the intended record outside the pool.
        # One changed character destroys up to three trigrams, so use the
        # half-overlap scan only for long enough words.
        candidates = {h.id: h for h in hits}
        lexical = set(candidates)
        if len(typo) >= 8 and len(hits) == pool:
            for hit in fuzzy(typo):
                candidates.setdefault(hit.id, hit)
        nodes = self.get_many(list(candidates))
        ranked = []
        for node in nodes:
            if node.superseded_by or node.stale_hops:
                continue
            words = tokens(node.content)
            absent = wanted.difference(words)
            anchored = (not numbers.intersection(absent) and pairs.issubset(zip(words, words[1:]))
                        and (not required or required <= polarity(node.content)))
            corrected = (typo and absent == {typo} and any(_one_typo(typo, word) for word in words))
            hit = candidates[node.id]
            if anchored and (not absent or corrected or (wrong_pair and len(absent) <= len(missing))):
                ranked.append(Hit(hit.id, hit.score + hits[0].score))
            elif hit.id in lexical:
                ranked.append(hit)
        ranked.sort(key=lambda h: -h.score)
        return ranked[:k]

    def context(self, content: str, session: str, *, key: str = "", replaces: int = 0) -> str:
        """Prefix content with up to two active preceding turns before encoding."""
        return self._open().context(content, session, key=key, replaces=replaces)

    def walk(self, start: int, depth: int = 1, *, incoming: bool = False) -> list[Edge]:
        return self._open().walk(start, depth, incoming=incoming)

    def resume(self, goals: Sequence[int], *, limit: int = 10000) -> Plan:
        """Follow saved IDs to current revisions and plan repairs in dependency order."""
        return self._open().resume(goals, limit)

    def get_many(self, ids: list[int]) -> list[Node]:
        """Read one consistent batch in input order, including duplicates."""
        return self._open().get_many(ids)

    def lookup(self, key: str) -> int:
        """Find a head ID by exact key, even if stale; return 0 if absent."""
        return self._open().lookup(key)

    def compute(self, key: str, inputs: Sequence[int], tool: Callable[[list[Node]], str]) -> int:
        """Memoize a trusted pure function of ordered inputs under a versioned task key."""
        return self._open().compute(key, inputs, tool)

    def refresh(
        self, goals: Sequence[int], tools: Mapping[str, Callable[[list[Node]], str]], *, budget: int,
        limit: int = 10000,
    ) -> Plan:
        """Repair reachable stale results using only supplied local tools, up to budget calls."""
        return self._open().refresh(goals, tools, budget, limit)

    def focus(self, text: str, k: int = 1, *, limit: int = 10000) -> Plan:
        """Resume the best distinct goal lineages, matching even their old wording."""
        return self._open().focus(text, k, limit)

    def pending(self, *, limit: int = 10000) -> Plan:
        """Plan all outstanding stale work; fail rather than return a partial graph."""
        return self._open().pending(limit)

    def derive(
        self, content: str, inputs: Sequence[int], *, key: str = "", repair: int = 0,
        vectors: Sequence[Sequence[float]] = (), session: str = "",
    ) -> int:
        """Commit a new result or repair a READY step only if the cited inputs still hold."""
        return self._open().derive(content, inputs, key=key, repair=repair, vectors=vectors, session=session)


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
