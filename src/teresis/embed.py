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
from typing import Callable, Protocol, Sequence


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


class VectorIndex:
    """Strictly scope-local in-memory unit-vector matrix for one visible snapshot."""

    __slots__ = ("mids", "dim", "_mat", "_vecs")

    def __init__(self, rows: Sequence[tuple[str, bytes]]) -> None:
        mids: list[str] = []
        blobs: list[bytes] = []
        dim = 0
        for mid, blob in rows:
            if not blob or len(blob) % 4:
                continue
            d = len(blob) // 4
            if dim == 0:
                dim = d
            elif d != dim:
                continue
            mids.append(mid)
            blobs.append(blob)
        self.mids = mids
        self.dim = dim
        if mids and (np := _numpy()) is not None:
            self._mat = np.frombuffer(b"".join(blobs), dtype=np.float32).reshape(len(mids), dim)
            self._vecs: list[array] = []
        else:
            self._mat = None
            vecs: list[array] = []
            for blob in blobs:
                v = array("f")
                v.frombytes(blob)
                vecs.append(v)
            self._vecs = vecs

    def top_k(self, query: Sequence[float], k: int) -> list[tuple[str, float]]:
        if not self.mids or k <= 0:
            return []
        q = unpack(pack(query))
        if len(q) != self.dim:
            return []
        n = len(self.mids)
        take = min(k, n)
        if self._mat is not None:
            np = _numpy()
            sims = self._mat @ np.frombuffer(q.tobytes(), dtype=np.float32)
            if take < n:
                part = np.argpartition(-sims, take - 1)[:take]
                idx = part[np.argsort(-sims[part])]
            else:
                idx = np.argsort(-sims)
            mids = self.mids
            return [(mids[int(i)], float(sims[int(i)])) for i in idx]
        mul = operator.mul
        scored = ((sum(map(mul, q, v)), mid) for mid, v in zip(self.mids, self._vecs))
        return [(mid, sim) for sim, mid in heapq.nlargest(take, scored)]


def top_k(query: Sequence[float], rows: list[tuple[str, bytes]], k: int) -> list[tuple[str, float]]:
    """Cosine similarity over unit vectors. Brute force: fine to ~100k memories."""
    if not rows or k <= 0:
        return []
    q = unpack(pack(query))
    take = min(k, len(rows))
    if (np := _numpy()) is not None:
        mat = np.frombuffer(b"".join(b for _, b in rows), dtype=np.float32).reshape(len(rows), -1)
        sims = mat @ np.frombuffer(q.tobytes(), dtype=np.float32)
        if take < len(rows):
            part = np.argpartition(-sims, take - 1)[:take]
            idx = part[np.argsort(-sims[part])]
        else:
            idx = np.argsort(-sims)
        return [(rows[int(i)][0], float(sims[int(i)])) for i in idx]
    mul = operator.mul
    qlen = len(q)
    scored = []
    for mid, blob in rows:
        v = unpack(blob)
        if len(v) != qlen:
            continue
        scored.append((sum(map(mul, q, v)), mid))
    return [(mid, sim) for sim, mid in heapq.nlargest(take, scored)]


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
