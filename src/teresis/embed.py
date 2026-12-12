"""Optional embedding providers. The core works without any of them.

Configure with environment variables:

    TERESIS_EMBED=ollama   TERESIS_EMBED_MODEL=nomic-embed-text   [TERESIS_EMBED_URL=http://localhost:11434]
    TERESIS_EMBED=openai   TERESIS_EMBED_MODEL=text-embedding-3-small  TERESIS_EMBED_URL=http://host/v1
                         [TERESIS_EMBED_KEY=...]   (any OpenAI-compatible server: llama.cpp, vLLM, LM Studio)
"""

from __future__ import annotations

import heapq
import json
import math
import operator
import os
import urllib.parse
from array import array
from functools import cache
from ipaddress import ip_address
from itertools import islice
from typing import Callable, Iterable, Protocol, Sequence


@cache
def _numpy():
    """Leave ordinary commands independent of the optional vector accelerator."""
    try:
        import numpy
    except Exception:
        return None
    return numpy


class Embedder(Protocol):
    name: str

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


_NoRedirectType = None


def _no_redirect_type():
    global _NoRedirectType
    if _NoRedirectType is None:
        import urllib.request

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                # A configured Hermes endpoint is the disclosure boundary, not any redirect target.
                import urllib.error
                raise urllib.error.HTTPError(req.full_url, code, "embedding endpoint redirected", headers, fp)

        _NoRedirectType = NoRedirect
    return _NoRedirectType


def __getattr__(name: str):
    if name == "_NoRedirect":
        cls = _no_redirect_type()
        globals()[name] = cls
        return cls
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _post(url: str, payload: dict, headers: dict | None = None, timeout: float | None = None,
          *, no_redirect: bool = False) -> dict:
    import urllib.request

    timeout = timeout or float(os.environ.get("TERESIS_EMBED_TIMEOUT", "120"))
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    if no_redirect:
        handlers = [_no_redirect_type()()]
        if _is_loopback_host(urllib.parse.urlsplit(url).hostname):
            # Don't send a configured loopback service (or its bearer) to an ambient HTTP proxy.
            handlers.append(urllib.request.ProxyHandler({}))
        open_request = urllib.request.build_opener(*handlers).open
    else:
        open_request = urllib.request.urlopen
    with open_request(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def _is_loopback_host(host: str | None) -> bool:
    if host == "localhost":
        return True
    try:
        return bool(host and ip_address(host).is_loopback)
    except ValueError:
        return False


def _can_send_bearer(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    return parsed.scheme == "https" or (parsed.scheme == "http" and _is_loopback_host(parsed.hostname))


class OllamaEmbedder:
    def __init__(self, model: str, url: str = "http://localhost:11434", *,
                 timeout: float | None = None, no_redirect: bool = False):
        self.model, self.url = model, url.rstrip("/")
        self.timeout, self.no_redirect = timeout, no_redirect
        self.name = f"ollama:{model}"

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        data = _post(f"{self.url}/api/embed", {"model": self.model, "input": list(texts)},
                     timeout=self.timeout, no_redirect=self.no_redirect)
        return data["embeddings"]


class OpenAIEmbedder:
    def __init__(self, model: str, url: str, key: str | None = None, *,
                 key_lookup: Callable[[], str | None] | None = None,
                 timeout: float | None = None, no_redirect: bool = False):
        self.model, self.url, self.key = model, url.rstrip("/"), key
        self.key_lookup, self.timeout, self.no_redirect = key_lookup, timeout, no_redirect
        self.name = f"openai:{model}"

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        key = self.key_lookup() if self.key_lookup is not None else self.key
        if key and self.key_lookup is not None and not _can_send_bearer(self.url):
            raise ValueError("Hermes embedding credentials require HTTPS or a loopback endpoint")
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        data = _post(f"{self.url}/embeddings", {"model": self.model, "input": list(texts)}, headers,
                     timeout=self.timeout, no_redirect=self.no_redirect)
        return [row["embedding"] for row in sorted(data["data"], key=lambda r: r["index"])]


def from_env() -> Embedder | None:
    kind = os.environ.get("TERESIS_EMBED", "").strip().lower()
    if not kind or kind == "none":
        return None
    model = os.environ.get("TERESIS_EMBED_MODEL")
    if not model:
        raise ValueError("TERESIS_EMBED_MODEL is required when TERESIS_EMBED is set")
    if kind == "ollama":
        return OllamaEmbedder(model, os.environ.get("TERESIS_EMBED_URL", "http://localhost:11434"))
    if kind == "openai":
        url = os.environ.get("TERESIS_EMBED_URL")
        if not url:
            raise ValueError("TERESIS_EMBED_URL is required for TERESIS_EMBED=openai")
        return OpenAIEmbedder(model, url, os.environ.get("TERESIS_EMBED_KEY"))
    raise ValueError(f"unknown TERESIS_EMBED provider: {kind!r}")


def pack(vec: Sequence[float]) -> bytes:
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return array("f", (x / norm for x in vec)).tobytes()


class InvalidEmbeddingBatch(ValueError):
    def __init__(self, message: str, *, has_vectors: bool):
        super().__init__(message)
        self.has_vectors = has_vectors


def pack_batch(vectors: Sequence[Sequence[float]], expected: int) -> list[bytes]:
    if len(vectors) != expected:
        raise InvalidEmbeddingBatch(f"embedding vector count mismatch: expected {expected}, got {len(vectors)}",
                                    has_vectors=any(vectors))
    if not all(vectors):
        raise InvalidEmbeddingBatch("incomplete embedding response: a vector is empty",
                                    has_vectors=any(vectors))
    return [pack(vector) for vector in vectors]


def unpack(blob: bytes) -> array:
    out = array("f")
    out.frombytes(blob)
    return out


# Bound the combined float32 payload of the store's resident matrices.
VECTOR_CACHE_BYTES = 256 * 1024 * 1024
_BATCH_BYTES = 2 * 1024 * 1024


class VectorIndex:
    """Strictly scope-local in-memory unit-vector matrix for one visible snapshot."""

    __slots__ = ("mids", "dim", "_mat", "_vecs")

    def __init__(self, rows: Iterable[tuple[str, bytes]]) -> None:
        self.mids: list[str] = []
        self.dim = 0
        self._vecs: list[array] = []
        packed = bytearray()
        np = None
        for mid, blob in rows:
            if not blob or len(blob) % 4:
                continue
            if not self.dim:
                self.dim = len(blob) // 4
                np = _numpy()
            elif self.dim * 4 != len(blob):
                continue
            self.mids.append(mid)
            if np is None:
                self._vecs.append(unpack(blob))
            else:
                packed.extend(blob)
        self._mat = None if np is None else np.frombuffer(packed, dtype=np.float32).reshape(-1, self.dim)

    @property
    def nbytes(self) -> int:
        return len(self.mids) * self.dim * 4

    def top_k(self, query: Sequence[float], k: int) -> list[tuple[str, float]]:
        if not self.mids or k <= 0 or len(query) != self.dim:
            return []
        q = unpack(pack(query))
        if self._mat is not None:
            np = _numpy()
            # Batch one-row products so a short final batch uses the same reduction as
            # every earlier row. A single matrix product can round identical rows differently.
            sims = (self._mat[:, None, :] @ np.frombuffer(q, dtype=np.float32)).ravel()
            sims[~np.isfinite(sims)] = -np.inf
            if k < len(self.mids):
                # Break ties in input order, including ties across batches.
                threshold = np.partition(sims, -k)[-k]
                above = np.flatnonzero(sims > threshold)
                tied = np.flatnonzero(sims == threshold)[:k - len(above)]
                best = np.concatenate((above, tied))
                order = best[np.argsort(-sims[best], kind="stable")]
            else:
                order = np.argsort(-sims, kind="stable")
            return [(self.mids[i], float(sims[i])) for i in order if math.isfinite(sims[i])]
        mul = operator.mul
        scored = ((mid, sum(map(mul, q, v))) for mid, v in zip(self.mids, self._vecs))
        return heapq.nlargest(k, (r for r in scored if math.isfinite(r[1])), key=operator.itemgetter(1))


def rank_vectors(query: Sequence[float], rows: Iterable[tuple[str, bytes]], k: int, *,
                 cache_rows: int) -> tuple[list[tuple[str, float]], VectorIndex | None]:
    """Read one cursor. Retain a fitting index, otherwise keep just each batch's winners."""
    width = len(query) * 4
    if not width or k <= 0:
        return [], None
    valid = ((mid, blob) for mid, blob in rows if isinstance(blob, bytes) and len(blob) == width)
    hits = []
    limit = min(cache_rows, VECTOR_CACHE_BYTES // width)
    while True:
        size = limit or max(1, min(4096, _BATCH_BYTES // width))
        index = VectorIndex(islice(valid, size + 1))
        batch = index.top_k(query, k)
        if limit and len(index.mids) <= limit:
            return batch, index
        hits = sorted(hits + batch, key=operator.itemgetter(1), reverse=True)[:k]
        if len(index.mids) <= size:
            return hits, None
        del index
        limit = 0


def top_k(query: Sequence[float], rows: Iterable[tuple[str, bytes]], k: int) -> list[tuple[str, float]]:
    """Cosine similarity over a stream of unit vectors."""
    return rank_vectors(query, rows, k, cache_rows=0)[0]


class Reranker(Protocol):
    name: str

    def rerank(self, query: str, docs: Sequence[str]) -> list[float]: ...


class FastEmbedReranker:
    """Optional local ONNX cross-encoder reranker (requires `pip install fastembed`)."""

    def __init__(self, model: str = "Xenova/ms-marco-MiniLM-L-6-v2"):
        from fastembed.rerank.cross_encoder import TextCrossEncoder  # type: ignore

        self.model = model
        self.name = f"fastembed:{model}"
        self._enc = TextCrossEncoder(model_name=model)

    def rerank(self, query: str, docs: Sequence[str]) -> list[float]:
        if not docs:
            return []
        return [float(s) for s in self._enc.rerank(query, list(docs))]


def reranker_from_settings(kind: str, model: str = "") -> Reranker | None:
    kind = kind.strip().lower()
    if not kind or kind == "none":
        return None
    if kind == "fastembed":
        return FastEmbedReranker(model or "Xenova/ms-marco-MiniLM-L-6-v2")
    raise ValueError(f"unknown TERESIS_RERANK provider: {kind!r}")


def reranker_from_env() -> Reranker | None:
    return reranker_from_settings(os.environ.get("TERESIS_RERANK", ""), os.environ.get("TERESIS_RERANK_MODEL", ""))
