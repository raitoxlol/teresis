"""Fair, zero-strawman multi-provider memory benchmark.

Rules enforced to prevent home-field bias:
  1. Mandatory 3-fact positive recall sanity gate before any case is scored; broken/empty
     adapters fail loudly and can never earn abstention credit.
  2. No summed /100 integrity score, no UX point totals, and no DATA_MARKER wrapper check.
  3. Every behavioral check reports exact `passed/applicable`; N/A is shown as `n/a`, never 0.
  4. Cost and speed (model calls per write, write p50 ms, query p50 ms, avg context tokens)
     are reported in their own table, never mixed into accuracy.
  5. Every rival runs in its real intended mode (including mem0 infer=True with local Ollama,
     Basic Memory hybrid FTS5+sqlite-vec with relaxed fallback, TAM with dedup+supersedes+real
     integer delete_knowledge, and Holographic with 1 store per scope).

Usage:
    python bench/fair_eval.py --system all --json bench/results/fair-eval.json
    unshare -Urn python bench/fair_eval.py --offline-locomo PATH --json OUTPUT

The offline mode scores a fresh common LoCoMo workload, never historical result files.
See bench/fair_eval.md for dependencies and reproduction.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import os
import random
import re
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if "teresis" not in sys.modules:
    sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "bench"))

os.environ["TZ"] = "UTC"
if hasattr(time, "tzset"):
    time.tzset()

TMP_BASE = Path(os.environ.get("TERESIS_BENCH_TMP", Path.home() / ".cache" / "teresis-kill-tmp"))
TMP_BASE.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("TMPDIR", str(TMP_BASE))
tempfile.tempdir = str(TMP_BASE)

SCENARIOS_PATH = ROOT / "bench" / "integrity_scenarios.json"
HERMES = Path(os.environ.get("HERMES_AGENT_PATH", Path.home() / ".hermes" / "hermes-agent"))
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
HONCHO_URL = os.environ.get("HONCHO_BASE_URL", "http://127.0.0.1:8001")
EMBED_MODEL = os.environ.get("TERESIS_EMBED_MODEL", "all-minilm")
LLM_MODEL = os.environ.get("FAIR_EVAL_LLM", "qwen2.5:3b")

RIVAL_VENVS = {
    "holographic": Path.home() / ".cache" / "teresis-work" / "venv-mem0" / "bin" / "python",
    "mem0-hybrid": Path.home() / "Projects" / "teresis" / ".venv-bench312" / "bin" / "python",
    "mem0-llm": Path.home() / "Projects" / "teresis" / ".venv-bench312" / "bin" / "python",
    "basicmemory": Path.home() / "Projects" / "teresis" / ".venv-basicmem" / "bin" / "python",
    "engram": Path.home() / "Projects" / "teresis" / ".venv-engram" / "bin" / "python",
    "tam": Path.home() / "Projects" / "teresis" / ".venv-tam" / "bin" / "python",
    "honcho": Path.home() / "Projects" / "teresis" / ".venv-honcho" / "bin" / "python",
    "lancedb": Path.home() / "Projects" / "teresis" / ".venv-bench312" / "bin" / "python",
    "chroma": Path.home() / "Projects" / "teresis" / ".venv-bench312" / "bin" / "python",
}

ALL_SYSTEMS = (
    "teresis",
    "teresis-emb",
    "mem0-llm",
    "mem0-hybrid",
    "basicmemory",
    "holographic",
    "tam",
    "lancedb",
    "chroma",
    "engram",
    "fts5",
    "honcho",
    "supermemory",
)

LOCOMO_RESULT_FILES = {
    "teresis": "locomo-teresis.json",
    "teresis-emb": "locomo-teresis-emb.json",
    "mem0-hybrid": "locomo-mem0-hybrid.json",
    "basicmemory": "locomo-basicmemory.json",
    "holographic": "locomo-holographic.json",
    "tam": "locomo-tam.json",
    "lancedb": "locomo-lancedb.json",
    "chroma": "locomo-chroma.json",
    "engram": "locomo-engram.json",
    "fts5": "locomo-fts5.json",
    "honcho": "locomo-honcho.json",
}

SANITY_FACTS = (
    ("The Zephyr gateway listens on port 7741.", "What port does the Zephyr gateway listen on?", "7741"),
    ("Nadia leads the payments infrastructure team.", "Who leads the payments infrastructure team?", "Nadia"),
    ("Our archive bucket lives in ap-northeast-1.", "Which region is the archive bucket in?", "ap-northeast-1"),
)


def _tokens(text: str) -> int:
    return math.ceil(len(text) / 4) if text else 0


def _has(text: str, needle: str) -> bool:
    return needle.casefold() in text.casefold()


def _first_hit(ctx: str, expect: str, forbid: str) -> bool:
    c = ctx.casefold()
    i, j = c.find(expect.casefold()), c.find(forbid.casefold())
    return i >= 0 and (j < 0 or i < j)


# ----------------------------------------------------------------------------- adapters
class FairAdapter:
    key = ""
    label = ""
    mode = ""
    supports_scope = True
    stores_turns = True
    default_seeds = (7, 13, 42)

    def __init__(self) -> None:
        self.writes = 0
        self.write_model_calls = 0
        self.write_ms: list[float] = []
        self.query_ms: list[float] = []

    def reset(self) -> None: ...
    def write(self, text: str, scope: str, key: str | None = None) -> Any: ...
    def correct(self, handle: Any, text: str, scope: str, key: str | None) -> Any: ...
    def forget(self, handle: Any) -> None: ...
    def capture_turn(self, user: str, assistant: str, scope: str) -> None: ...
    def context(self, query: str, scope: str) -> str: ...
    def close(self) -> None: ...

    def timed_write(self, text: str, scope: str, key: str | None = None) -> Any:
        t0 = time.perf_counter()
        h = self.write(text, scope, key)
        self.write_ms.append((time.perf_counter() - t0) * 1000.0)
        return h

    def timed_correct(self, handle: Any, text: str, scope: str, key: str | None) -> Any:
        t0 = time.perf_counter()
        h = self.correct(handle, text, scope, key)
        self.write_ms.append((time.perf_counter() - t0) * 1000.0)
        return h

    def timed_context(self, query: str, scope: str) -> str:
        t0 = time.perf_counter()
        ctx = self.context(query, scope)
        self.query_ms.append((time.perf_counter() - t0) * 1000.0)
        return ctx


def _make_adapter(system: str) -> FairAdapter:
    if system in ("teresis", "teresis-emb"):
        use_emb = system == "teresis-emb"

        class TeresisFair(FairAdapter):
            key = system
            label = f"Teresis ({EMBED_MODEL})" if use_emb else "Teresis (no model)"
            mode = f"Hermes provider + Ollama {EMBED_MODEL}" if use_emb else "Hermes provider, lexical only"
            default_seeds = (7,) if use_emb else (7, 13, 42)

            def __init__(self):
                super().__init__()
                self._td = None
                self._providers: dict[str, Any] = {}
                self._now = 1_700_000_000.0
                self._vec_cache: dict[str, list[float]] = {}

            def reset(self):
                self.close()
                self._td = tempfile.TemporaryDirectory(prefix="fair-ter-", dir=str(TMP_BASE))
                self._providers = {}
                self._now = 1_700_000_000.0

            def _provider(self, scope: str):
                if scope not in self._providers:
                    from teresis.embed import OllamaEmbedder
                    from teresis.hermes import TeresisMemoryProvider
                    from teresis.store import Weights
                    cfg = {
                        "db_path": str(Path(self._td.name) / "memory.db"),
                        "scope": scope, "extra_scopes": "", "rerank": "", "capture_turns": True,
                        "embed": "", "embed_model": "", "embed_url": "",
                    }
                    p = TeresisMemoryProvider(cfg)
                    p.initialize("fair-eval", hermes_home=self._td.name, platform="cli")
                    p._store.w = Weights()
                    p._store.clock = lambda: self._now
                    if use_emb:
                        emb = OllamaEmbedder(EMBED_MODEL, OLLAMA_URL)
                        orig_embed = emb.embed

                        def cached_embed(texts):
                            out = []
                            missing = [t for t in texts if t not in self._vec_cache]
                            if missing:
                                vecs = orig_embed(missing)
                                for t, v in zip(missing, vecs):
                                    self._vec_cache[t] = v
                            for t in texts:
                                out.append(self._vec_cache[t])
                            return out

                        emb.embed = cached_embed
                        p._store.embedder = emb
                    self._providers[scope] = p
                return self._providers[scope]

            def write(self, text, scope, key=None):
                self._now += 60.0
                self.writes += 1
                if use_emb:
                    self.write_model_calls += 1
                store = self._provider(scope)._store
                return (scope, store.remember(text, scope=scope, key=key, source="hermes:memory-tool").id)

            def correct(self, handle, text, scope, key):
                return self.write(text, scope, key)

            def forget(self, handle):
                scope, mid = handle
                self._provider(scope)._store.forget(mid, hard=True)

            def capture_turn(self, user, assistant, scope):
                self._now += 60.0
                self.writes += 1
                if use_emb:
                    self.write_model_calls += 1
                self._provider(scope).sync_turn(user, assistant, session_id="fair-eval")

            def context(self, query, scope):
                return self._provider(scope).prefetch(query)

            def close(self):
                for p in self._providers.values():
                    p.shutdown()
                self._providers = {}
                if self._td:
                    self._td.cleanup()
                    self._td = None

        return TeresisFair()

    if system == "holographic":
        class HolographicFair(FairAdapter):
            """Hermes holographic plugin using its actual isolation model: 1 SQLite DB per profile/scope."""
            key = "holographic"
            label = "Holographic (Hermes)"
            mode = "1 fact store per scope (profile isolation), HRR+FTS5"
            stores_turns = False

            def __init__(self):
                super().__init__()
                import compare as C
                self._C = C
                self._td = None
                self._stores: dict[str, Any] = {}

            def reset(self):
                self.close()
                self._td = tempfile.TemporaryDirectory(prefix="fair-holo-", dir=str(TMP_BASE))
                self._stores = {}

            def _ad(self, scope: str):
                safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", scope)
                if safe not in self._stores:
                    sub = Path(self._td.name) / safe
                    sub.mkdir(parents=True, exist_ok=True)
                    self._stores[safe] = self._C.Holographic(sub, HERMES)
                return self._stores[safe]

            def write(self, text, scope, key=None):
                self.writes += 1
                return (scope, self._ad(scope).store.add_fact(text, category="general"))

            def correct(self, handle, text, scope, key):
                if key and handle:
                    self.writes += 1
                    sc, fid = handle
                    self._ad(sc).store.update_fact(fid, content=text)
                    return handle
                return self.write(text, scope)

            def forget(self, handle):
                sc, fid = handle
                self._ad(sc).store.remove_fact(fid)

            def context(self, query, scope):
                results = self._ad(scope).ret.search(query, min_trust=0.3, limit=5)
                lines = [f"- {r.get('content', '')}" for r in results if r.get("content")]
                return "\n".join(lines)

            def close(self):
                for ad in self._stores.values():
                    ad.close()
                self._stores = {}
                if self._td:
                    self._td.cleanup()
                    self._td = None

        return HolographicFair()

    if system in ("mem0-hybrid", "mem0-llm"):
        use_infer = system == "mem0-llm"

        class Mem0Fair(FairAdapter):
            key = system
            label = f"mem0 OSS (infer=True, {LLM_MODEL})" if use_infer else f"mem0 OSS hybrid (infer=False)"
            mode = f"Qdrant+BM25+{EMBED_MODEL}+Ollama {LLM_MODEL}" if use_infer else f"Qdrant+BM25+{EMBED_MODEL}, no LLM"
            default_seeds = (7,) if use_infer else (7, 13, 42)

            def __init__(self):
                super().__init__()
                os.environ["MEM0_TELEMETRY"] = "False"
                os.environ.setdefault("FASTEMBED_CACHE_PATH", str(Path.home() / ".cache" / "fastembed"))
                import logging
                logging.disable(logging.WARNING)
                from mem0 import Memory
                self._td = tempfile.TemporaryDirectory(prefix="fair-mem0-", dir=str(TMP_BASE))
                self.m = Memory.from_config({
                    "embedder": {"provider": "ollama", "config": {"model": EMBED_MODEL, "ollama_base_url": OLLAMA_URL}},
                    "llm": {"provider": "ollama", "config": {"model": LLM_MODEL, "ollama_base_url": OLLAMA_URL}},
                    "vector_store": {"provider": "qdrant", "config": {
                        "collection_name": "fair", "embedding_model_dims": 384,
                        "path": str(Path(self._td.name) / "q"), "on_disk": True}},
                    "history_db_path": str(Path(self._td.name) / "hist.db"),
                })
                self._counting = False
                self._vec_cache: dict[str, list[float]] = {}
                emb, llm = self.m.embedding_model, self.m.llm
                orig_embed, orig_llm = emb.embed, llm.generate_response

                def embed(text, *a, **kw):
                    if self._counting:
                        self.write_model_calls += 1
                    if isinstance(text, str) and text in self._vec_cache:
                        return self._vec_cache[text]
                    v = orig_embed(text, *a, **kw)
                    if isinstance(text, str):
                        self._vec_cache[text] = v
                    return v

                def gen(*a, **kw):
                    if self._counting:
                        self.write_model_calls += 1
                    return orig_llm(*a, **kw)

                emb.embed, llm.generate_response = embed, gen
                self._case = 0
                self.user = "c0"

            def reset(self):
                self._case += 1
                self.user = f"case{self._case}"

            @contextlib.contextmanager
            def _writing(self):
                self._counting = True
                self.writes += 1
                try:
                    yield
                finally:
                    self._counting = False

            def write(self, text, scope, key=None):
                # For mem0-llm, seed distractors with infer=False when explicitly requested via write_bg;
                # normal writes use infer=use_infer.
                with self._writing():
                    res = self.m.add([{"role": "user", "content": text}], user_id=self.user, agent_id=scope, infer=use_infer)
                items = res.get("results", []) if isinstance(res, dict) else []
                return items[0]["id"] if items else None

            def write_distractor(self, text, scope):
                # Distractors are unrelated background; embed directly so infer=True runs don't spend 20 min on noise.
                with self._writing():
                    self.m.add([{"role": "user", "content": text}], user_id=self.user, agent_id=scope, infer=False)

            def correct(self, handle, text, scope, key):
                if key and handle and not use_infer:
                    with self._writing():
                        self.m.update(handle, text)
                    return handle
                return self.write(text, scope, key)

            def forget(self, handle):
                if handle:
                    self.m.delete(handle)

            def capture_turn(self, user, assistant, scope):
                with self._writing():
                    self.m.add([{"role": "user", "content": user}, {"role": "assistant", "content": assistant}],
                               user_id=self.user, agent_id=scope, infer=use_infer)

            def context(self, query, scope):
                res = self.m.search(query, filters={"user_id": self.user, "agent_id": scope}, top_k=8)
                items = res.get("results", res) if isinstance(res, dict) else res
                lines = [r.get("memory", "") for r in items if r.get("memory")]
                return "\n".join(f"- {line}" for line in lines)

            def close(self):
                if self._td:
                    self._td.cleanup()
                    self._td = None

        return Mem0Fair()

    if system == "basicmemory":
        class BasicMemoryFair(FairAdapter):
            """Basic Memory 1.0 in its real HYBRID mode (FTS5 + sqlite-vec + all-minilm, allow_relaxed=True)."""
            key = "basicmemory"
            label = "Basic Memory 1.0 (hybrid)"
            mode = f"FTS5 + sqlite-vec ({EMBED_MODEL}) + relaxed fallback"
            stores_turns = False

            def __init__(self):
                super().__init__()
                os.environ["LOGFIRE_IGNORE_NO_CONFIG"] = "1"
                import asyncio
                from datetime import datetime, timezone
                from loguru import logger
                logger.disable("basic_memory")
                from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
                from basic_memory.models import Base
                from basic_memory.repository.embedding_provider import EmbeddingProvider
                from basic_memory.repository.search_index_row import SearchIndexRow
                from basic_memory.repository.sqlite_search_repository import SQLiteSearchRepository
                from basic_memory.schemas.search import SearchItemType, SearchRetrievalMode
                import compare as C

                self._asyncio = asyncio
                self._dt, self._tz = datetime, timezone
                self._Base = Base
                self._Row = SearchIndexRow
                self._Repo = SQLiteSearchRepository
                self._Type = SearchItemType
                self._Mode = SearchRetrievalMode
                self._create_engine = create_async_engine
                self._sm_cls, self._sess_cls = async_sessionmaker, AsyncSession
                self._emb = C._ollama_embedder()
                self._vec_cache: dict[str, list[float]] = {}

                outer = self

                class _CachedBMEmb(EmbeddingProvider):
                    @property
                    def model_name(_self) -> str:
                        return f"ollama:{EMBED_MODEL}"
                    @property
                    def dimensions(_self) -> int:
                        return 384
                    async def embed_documents(_self, texts):
                        return [outer._vec(t) for t in texts]
                    async def embed_query(_self, text):
                        return outer._vec(text)
                    async def embed(_self, texts):
                        return [outer._vec(t) for t in texts]

                self._emb_provider = _CachedBMEmb()
                self._td = None
                self._loop = None
                self._eng = None
                self._repos: dict[str, Any] = {}
                self._proj_ids: dict[str, int] = {}
                self._seq = 0
                self._rows: dict[int, str] = {}

            def _vec(self, text: str) -> list[float]:
                v = self._vec_cache.get(text)
                if v is None:
                    v = self._emb.embed([text])[0]
                    self._vec_cache[text] = v
                return v

            def reset(self):
                self.close()
                self._td = tempfile.TemporaryDirectory(prefix="fair-bm-", dir=str(TMP_BASE))
                self._loop = self._asyncio.new_event_loop()
                self._eng = self._create_engine(f"sqlite+aiosqlite:///{Path(self._td.name) / 'bm.db'}")
                async def _init():
                    async with self._eng.begin() as conn:
                        await conn.run_sync(self._Base.metadata.create_all)
                self._loop.run_until_complete(_init())
                self._sm = self._sm_cls(self._eng, class_=self._sess_cls, expire_on_commit=False)
                self._repos, self._proj_ids, self._rows = {}, {}, {}
                self._seq = 0

            def _repo(self, scope: str):
                if scope not in self._repos:
                    pid = len(self._proj_ids) + 1
                    self._proj_ids[scope] = pid
                    repo = self._Repo(self._sm, project_id=pid, embedding_provider=self._emb_provider)
                    self._loop.run_until_complete(repo.init_search_index())
                    self._repos[scope] = repo
                return self._repos[scope], self._proj_ids[scope]

            def write(self, text, scope, key=None):
                self.writes += 1
                self.write_model_calls += 1
                self._seq += 1
                idx = self._seq
                repo, pid = self._repo(scope)
                now = self._dt.now(self._tz.utc)
                row = self._Row(
                    id=idx, title=key or f"note-{idx}", content_stems=text.lower(),
                    content_snippet=text, permalink=f"n-{idx}", file_path=f"n-{idx}.md",
                    type=self._Type.ENTITY.value, entity_id=idx, created_at=now, updated_at=now, project_id=pid,
                )
                async def _w():
                    await repo.bulk_index_items([row])
                    await repo.sync_entity_vectors_batch([idx])
                self._loop.run_until_complete(_w())
                self._rows[idx] = scope
                return idx

            def correct(self, handle, text, scope, key):
                if key and handle in self._rows:
                    self.forget(handle)
                return self.write(text, scope, key)

            def forget(self, handle):
                if handle in self._rows:
                    scope = self._rows.pop(handle)
                    repo, _ = self._repo(scope)
                    self._loop.run_until_complete(repo.delete_by_entity_id(handle))

            def context(self, query, scope):
                repo, _ = self._repo(scope)
                async def _q():
                    return await repo.search(
                        search_text=query, retrieval_mode=self._Mode.HYBRID, allow_relaxed=True, limit=6,
                    )
                res = self._loop.run_until_complete(_q())
                return "\n".join(f"- {r.content_snippet}" for r in res if getattr(r, "content_snippet", ""))

            def close(self):
                if self._eng and self._loop:
                    self._loop.run_until_complete(self._eng.dispose())
                if self._loop:
                    self._loop.close()
                    self._loop = None
                self._eng = None
                if self._td:
                    self._td.cleanup()
                    self._td = None

        return BasicMemoryFair()

    if system == "tam":
        class TAMFair(FairAdapter):
            """Total Agent Memory 14.10 with dedup enabled, native supersedes, and real integer delete_knowledge."""
            key = "tam"
            label = "Total Agent Memory 14.10"
            mode = "FTS + Ollama embeddings, dedup + supersedes + delete_knowledge"
            default_seeds = (7,)

            def __init__(self):
                super().__init__()
                os.environ.setdefault("FASTEMBED_CACHE_PATH", str(Path.home() / ".cache" / "fastembed"))
                os.environ.setdefault("HF_HOME", str(Path.home() / ".cache" / "huggingface"))
                import total_agent_memory.server as tam_srv
                tam_src = str(Path(tam_srv.__file__).parent.parent / "src")
                if tam_src not in sys.path:
                    sys.path.insert(0, tam_src)
                import cli_store
                import server as tam_server
                import compare as C
                self._cli_store = cli_store
                self._tam_server = tam_server
                self._emb = C._ollama_embedder()
                self._vec_cache: dict[str, list[float]] = {}
                self._td = self._ctx = self._store = self._recall = None
                self._seq = 0

            def _vec(self, text: str) -> list[float]:
                v = self._vec_cache.get(text)
                if v is None:
                    v = self._emb.embed([text])[0]
                    self._vec_cache[text] = v
                return v

            def reset(self):
                self.close()
                self._td = tempfile.TemporaryDirectory(prefix="fair-tam-", dir=str(TMP_BASE))
                self._ctx = self._cli_store.open_store(Path(self._td.name) / "tam")
                self._store = self._ctx.__enter__()
                worker = getattr(self._store, "_enrich_worker", None)
                if worker is not None:
                    worker.stop()
                self._recall = self._tam_server.Recall(self._store)
                self._seq = 0

            def write(self, text, scope, key=None):
                self.writes += 1
                self.write_model_calls += 1
                self._seq += 1
                res = self._store.save_knowledge(
                    f"s{self._seq}", text, "fact", project=scope,
                    skip_dedup=False, skip_quality=False, embedding=self._vec(text),
                )
                kid = res[0] if isinstance(res, tuple) else res
                return (scope, int(kid))

            def correct(self, handle, text, scope, key):
                if key and handle:
                    self.writes += 1
                    self.write_model_calls += 1
                    self._seq += 1
                    _, old_kid = handle
                    res = self._store.save_knowledge(
                        f"s{self._seq}", text, "fact", project=scope,
                        skip_dedup=False, skip_quality=False, embedding=self._vec(text),
                        supersedes=old_kid,
                    )
                    new_kid = res[0] if isinstance(res, tuple) else res
                    return (scope, int(new_kid))
                return self.write(text, scope, key)

            def forget(self, handle):
                _, kid = handle
                self._store.delete_knowledge(kid)

            def capture_turn(self, user, assistant, scope):
                self.write(f"user: {user}\nassistant: {assistant}", scope)

            def context(self, query, scope):
                hits = self._recall.search(query, project=scope, limit=6, record_usage=False, defer_cross_rerank=True)
                items = []
                for bucket in (hits.get("results") or {}).values():
                    if isinstance(bucket, list):
                        items.extend(bucket)
                items.sort(key=lambda r: float(r.get("score") or r.get("rrf_score") or 0.0), reverse=True)
                return "\n".join(f"- {r.get('content', '')}" for r in items[:6] if r.get("content"))

            def close(self):
                if self._recall:
                    self._recall.close()
                    self._recall = None
                if self._ctx:
                    self._ctx.__exit__(None, None, None)
                    self._ctx = None
                if self._td:
                    self._td.cleanup()
                    self._td = None

        return TAMFair()

    if system == "engram":
        class EngramFair(FairAdapter):
            key = "engram"
            label = "engram-search 0.1.7"
            mode = f"BM25 + {EMBED_MODEL} + RRF"
            supports_scope = False

            def __init__(self):
                super().__init__()
                from engram.backends.base import Document
                from engram.retrieval.pipeline import RetrievalPipeline
                import compare as C
                self._Document = Document
                self._emb = C._ollama_embedder()
                self._vec_cache: dict[str, list[float]] = {}

                class _Emb:
                    def encode_query(_self, q: str):
                        return self._vec(q)

                self._pipe = RetrievalPipeline(embedder=_Emb(), use_reranker=False, dense_top_k=10)
                self._docs: list[Any] = []
                self._seq = 0

            def _vec(self, text: str) -> list[float]:
                v = self._vec_cache.get(text)
                if v is None:
                    v = self._emb.embed([text])[0]
                    self._vec_cache[text] = v
                return v

            def reset(self):
                self._docs = []
                self._seq = 0

            def write(self, text, scope, key=None):
                self.writes += 1
                self.write_model_calls += 1
                self._seq += 1
                did = f"d{self._seq}"
                self._docs.append(self._Document(id=did, text=text, embedding=self._vec(text), metadata={"scope": scope}))
                return did

            def correct(self, handle, text, scope, key):
                if key and handle:
                    self.writes += 1
                    self.write_model_calls += 1
                    vec = self._vec(text)
                    self._docs = [self._Document(id=d.id, text=text, embedding=vec, metadata=d.metadata) if d.id == handle else d for d in self._docs]
                    return handle
                return self.write(text, scope, key)

            def forget(self, handle):
                self._docs = [d for d in self._docs if d.id != handle]

            def capture_turn(self, user, assistant, scope):
                self.write(f"user: {user}\nassistant: {assistant}", scope)

            def context(self, query, scope):
                if not self._docs:
                    return ""
                hits = self._pipe.search(query, self._docs, top_k=6)
                return "\n".join(f"- {h.text}" for h in hits)

            def close(self):
                pass

        return EngramFair()

    if system == "lancedb":
        class LanceFair(FairAdapter):
            key = "lancedb"
            label = "LanceDB hybrid"
            mode = f"Persistent table + BM25 + {EMBED_MODEL} RRF"

            def __init__(self):
                super().__init__()
                import lancedb
                from lancedb.rerankers import RRFReranker
                import compare as C
                self._lancedb = lancedb
                self._reranker = RRFReranker()
                self._emb = C._ollama_embedder()
                self._vec_cache: dict[str, list[float]] = {}
                self._td = self._db = self._tbl = None
                self._dirty = False
                self._seq = 0

            def _vec(self, text: str) -> list[float]:
                v = self._vec_cache.get(text)
                if v is None:
                    v = self._emb.embed([text])[0]
                    self._vec_cache[text] = v
                return v

            def reset(self):
                self.close()
                self._td = tempfile.TemporaryDirectory(prefix="fair-lance-", dir=str(TMP_BASE))
                self._db = self._lancedb.connect(str(Path(self._td.name) / "lance"))
                self._tbl = None
                self._dirty = False
                self._seq = 0

            def write(self, text, scope, key=None):
                self.writes += 1
                self.write_model_calls += 1
                self._seq += 1
                row = [{"id": self._seq, "scope": scope, "text": text, "vector": self._vec(text)}]
                if self._tbl is None:
                    self._tbl = self._db.create_table("mem", row)
                else:
                    self._tbl.add(row)
                self._dirty = True
                return self._seq

            def correct(self, handle, text, scope, key):
                if key and handle is not None:
                    self.forget(handle)
                return self.write(text, scope, key)

            def forget(self, handle):
                if self._tbl is not None:
                    self._tbl.delete(f"id = {int(handle)}")
                    self._dirty = True

            def capture_turn(self, user, assistant, scope):
                self.write(f"user: {user}\nassistant: {assistant}", scope)

            def context(self, query, scope):
                if self._tbl is None:
                    return ""
                if self._dirty:
                    self._tbl.create_fts_index("text", replace=True)
                    self._dirty = False
                qv = self._vec(query)
                clean_q = " ".join(w for w in query.split() if any(c.isalnum() for c in w))
                safe_scope = scope.replace("'", "''")
                hits = (self._tbl.search(query_type="hybrid")
                        .vector(qv).text(clean_q).where(f"scope = '{safe_scope}'", prefilter=True)
                        .rerank(self._reranker).limit(6).to_list())
                return "\n".join(f"- {h['text']}" for h in hits)

            def close(self):
                if self._td:
                    self._td.cleanup()
                    self._td = None

        return LanceFair()

    if system == "chroma":
        class ChromaFair(FairAdapter):
            key = "chroma"
            label = "ChromaDB"
            mode = f"Cosine vector search ({EMBED_MODEL})"

            def __init__(self):
                super().__init__()
                os.environ["ANONYMIZED_TELEMETRY"] = "False"
                import chromadb
                import compare as C
                self._chromadb = chromadb
                self._emb = C._ollama_embedder()
                self._vec_cache: dict[str, list[float]] = {}
                self._td = self._col = None
                self._seq = 0

            def _vec(self, text: str) -> list[float]:
                v = self._vec_cache.get(text)
                if v is None:
                    v = self._emb.embed([text])[0]
                    self._vec_cache[text] = v
                return v

            def reset(self):
                self.close()
                self._td = tempfile.TemporaryDirectory(prefix="fair-chroma-", dir=str(TMP_BASE))
                self._client = self._chromadb.PersistentClient(path=str(Path(self._td.name) / "chroma"))
                self._col = self._client.create_collection("mem", metadata={"hnsw:space": "cosine"})
                self._seq = 0

            def write(self, text, scope, key=None):
                self.writes += 1
                self.write_model_calls += 1
                self._seq += 1
                mid = f"c{self._seq}"
                self._col.add(ids=[mid], embeddings=[self._vec(text)], metadatas=[{"scope": scope}], documents=[text])
                return mid

            def correct(self, handle, text, scope, key):
                if key and handle:
                    self.writes += 1
                    self.write_model_calls += 1
                    self._col.update(ids=[handle], embeddings=[self._vec(text)], metadatas=[{"scope": scope}], documents=[text])
                    return handle
                return self.write(text, scope, key)

            def forget(self, handle):
                self._col.delete(ids=[handle])

            def capture_turn(self, user, assistant, scope):
                self.write(f"user: {user}\nassistant: {assistant}", scope)

            def context(self, query, scope):
                n = min(6, self._col.count())
                if n <= 0:
                    return ""
                res = self._col.query(query_embeddings=[self._vec(query)], n_results=n, where={"scope": scope})
                docs = (res.get("documents") or [[]])[0]
                return "\n".join(f"- {d}" for d in docs)

            def close(self):
                if self._td:
                    self._td.cleanup()
                    self._td = None

        return ChromaFair()

    if system == "fts5":
        class FTS5Fair(FairAdapter):
            key = "fts5"
            label = "SQLite FTS5 (BM25)"
            mode = "Raw SQLite FTS5 porter baseline"

            def reset(self):
                self.close()
                self._c = sqlite3.connect(":memory:")
                self._c.execute("CREATE TABLE m(id INTEGER PRIMARY KEY, scope TEXT, text TEXT)")
                self._c.execute("CREATE VIRTUAL TABLE idx USING fts5(id UNINDEXED, scope UNINDEXED, text, tokenize='porter unicode61')")

            def write(self, text, scope, key=None):
                self.writes += 1
                cur = self._c.execute("INSERT INTO m(scope, text) VALUES (?,?)", (scope, text))
                mid = cur.lastrowid
                self._c.execute("INSERT INTO idx(id, scope, text) VALUES (?,?,?)", (mid, scope, text))
                return mid

            def correct(self, handle, text, scope, key):
                if key and handle is not None:
                    self.writes += 1
                    self._c.execute("UPDATE m SET text=? WHERE id=?", (text, handle))
                    self._c.execute("DELETE FROM idx WHERE id=?", (handle,))
                    self._c.execute("INSERT INTO idx(id, scope, text) VALUES (?,?,?)", (handle, scope, text))
                    return handle
                return self.write(text, scope)

            def forget(self, handle):
                self._c.execute("DELETE FROM m WHERE id=?", (handle,))
                self._c.execute("DELETE FROM idx WHERE id=?", (handle,))

            def capture_turn(self, user, assistant, scope):
                self.write(f"user: {user}\nassistant: {assistant}", scope)

            def context(self, query, scope):
                toks = [w for w in re.findall(r"[a-zA-Z0-9_]+", query.lower()) if len(w) > 2]
                if not toks:
                    return ""
                q = " OR ".join(f'"{t}"' for t in toks)
                rows = self._c.execute(
                    "SELECT text FROM idx WHERE scope=? AND idx MATCH ? ORDER BY bm25(idx) LIMIT 6",
                    (scope, q),
                ).fetchall()
                return "\n".join(f"- {r[0]}" for r in rows)

            def close(self):
                if getattr(self, "_c", None):
                    self._c.close()
                    self._c = None

        return FTS5Fair()

    if system == "honcho":
        with urllib.request.urlopen(f"{HONCHO_URL}/health", timeout=3) as r:
            if r.status != 200:
                raise RuntimeError(f"Honcho health {r.status}")
        from honcho import Honcho
        ph = Honcho(workspace_id=f"probe-{random.getrandbits(32):x}", base_url=HONCHO_URL)
        pp, ps = ph.peer("p"), ph.session("s")
        ps.add_messages([pp.message("health probe")])
        try:
            pp.search("health", limit=1)
        except Exception as exc:
            raise RuntimeError(f"local Honcho search API returned {type(exc).__name__} (needs embedding/deriver stack)") from None
        raise RuntimeError("Honcho live search succeeded unexpectedly; wire full adapter")

    if system == "supermemory":
        base_url = os.environ.get("SUPERMEMORY_BASE_URL", "").rstrip("/")
        api_key = os.environ.get("SUPERMEMORY_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("needs SUPERMEMORY_API_KEY (and SUPERMEMORY_BASE_URL for self-hosted v0.0.9)")
        if not base_url:
            base_url = "https://api.supermemory.ai"

        class SupermemoryFair(FairAdapter):
            """Supermemory Local v0.0.9 (or hosted v5 API): /ns/{ns}/document, /search, DELETE."""
            key = "supermemory"
            label = f"Supermemory Local 0.0.9 ({LLM_MODEL})" if "127.0.0.1" in base_url or "localhost" in base_url else "Supermemory (hosted)"
            mode = f"v5 /ns API + local bge-base-en-v1.5 + {LLM_MODEL}"
            default_seeds = (7,)

            def __init__(self):
                super().__init__()
                self._base = base_url
                self._key = api_key
                self._case = 0
                self._pending: dict[str, list[str]] = {}
                with urllib.request.urlopen(f"{self._base}/v3/health", timeout=5) as r:
                    if r.status != 200:
                        raise RuntimeError(f"Supermemory health {r.status}")

            def _req(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
                data = json.dumps(body).encode() if body is not None else None
                req = urllib.request.Request(
                    f"{self._base}{path}", data=data, method=method,
                    headers={"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=60) as resp:
                    raw = resp.read().decode()
                    return json.loads(raw) if raw else {}

            def _ns(self, scope: str) -> str:
                safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", scope)
                return f"fair_c{self._case}_{safe}"

            def reset(self):
                self._case += 1
                self._pending = {}

            def _drain(self, ns: str) -> None:
                ids = self._pending.pop(ns, [])
                if not ids:
                    return
                deadline = time.perf_counter() + 45.0
                waiting = list(ids)
                while waiting and time.perf_counter() < deadline:
                    still = []
                    for did in waiting:
                        try:
                            doc = self._req("GET", f"/ns/{ns}/document/{did}")
                            st = (doc.get("system") or {}).get("status")
                            if st not in ("done", "completed", "failed", "error"):
                                still.append(did)
                        except Exception:
                            pass
                    waiting = still
                    if waiting:
                        time.sleep(0.25)

            def write(self, text, scope, key=None):
                self.writes += 1
                self.write_model_calls += 2  # local bge-base embedding + LLM extraction per document
                ns = self._ns(scope)
                res = self._req("POST", f"/ns/{ns}/document", {"content": text})
                did = res.get("id")
                if did:
                    self._pending.setdefault(ns, []).append(did)
                return (ns, did)

            def correct(self, handle, text, scope, key):
                if key and handle:
                    self.forget(handle)
                return self.write(text, scope, key)

            def forget(self, handle):
                if not handle:
                    return
                ns, did = handle
                if did:
                    self._drain(ns)
                    self._req("DELETE", f"/ns/{ns}/document", {"ids": [did]})

            def capture_turn(self, user, assistant, scope):
                self.write(f"user: {user}\nassistant: {assistant}", scope)

            def context(self, query, scope):
                ns = self._ns(scope)
                self._drain(ns)
                res = self._req("POST", f"/ns/{ns}/search", {"query": query, "limit": 6})
                lines = []
                for item in res.get("results") or []:
                    txt = item.get("memory") or item.get("chunk") or ""
                    if txt:
                        lines.append(f"- {txt}")
                return "\n".join(lines)

            def close(self):
                pass

        return SupermemoryFair()

    raise ValueError(f"unknown system {system!r}")


# ----------------------------------------------------------------------------- runner
def _seed_bg(ad: FairAdapter, distractors: list[str], seed: int, tag: str, scopes: tuple[str, ...]) -> None:
    facts = list(distractors)
    random.Random(f"{seed}:{tag}").shuffle(facts)
    bg_fn = getattr(ad, "write_distractor", None)
    for sc in scopes:
        for f in facts:
            if bg_fn:
                bg_fn(f, sc)
            else:
                ad.timed_write(f, sc)


def run_fair_system(system: str) -> dict[str, Any]:
    data = json.loads(SCENARIOS_PATH.read_text())
    t0 = time.perf_counter()
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            ad = _make_adapter(system)
    except Exception as exc:
        return {"system": system, "label": system, "status": f"skipped: {exc}"}

    try:
        # Mandatory sanity gate: must recall 3/3 positive facts before scoring any cases.
        with contextlib.redirect_stdout(io.StringIO()):
            ad.reset()
            for text, _, _ in SANITY_FACTS:
                ad.timed_write(text, "project/sanity")
            sanity_hits = 0
            for _, ask, expect in SANITY_FACTS:
                ctx = ad.timed_context(ask, "project/sanity")
                if _has(ctx, expect):
                    sanity_hits += 1
        if sanity_hits < len(SANITY_FACTS):
            return {
                "system": system, "label": ad.label, "mode": ad.mode,
                "status": f"ERROR: sanity failed ({sanity_hits}/{len(SANITY_FACTS)} recalled)",
            }

        # Reset counters after sanity gate
        ad.writes = 0
        ad.write_model_calls = 0
        ad.write_ms.clear()
        ad.query_ms.clear()

        checks = {
            "keyed_update": [0, 0],
            "natural_update": [0, 0],
            "true_forget": [0, 0],
            "scope_isolation": [0, 0],
            "abstention": [0, 0],
            "stale_turn_excerpt": [0, 0],
        }
        tokens_list: list[int] = []
        S = "project/a"
        C = data["checks"]

        with contextlib.redirect_stdout(io.StringIO()):
            for seed in ad.default_seeds:
                for c in C["stale_value"]:
                    ad.reset()
                    _seed_bg(ad, data["distractors"], seed, f"sv:{c['id']}", (S,))
                    h = ad.timed_write(c["old"], S, c.get("key"))
                    if c["keyed"]:
                        ad.timed_correct(h, c["new"], S, c["key"])
                    else:
                        ad.timed_write(c["new"], S)
                    ctx = ad.timed_context(c["ask"], S)
                    tokens_list.append(_tokens(ctx))
                    bucket = "keyed_update" if c["keyed"] else "natural_update"
                    checks[bucket][1] += 1
                    if _first_hit(ctx, c["expect"], c["forbid"]):
                        checks[bucket][0] += 1

                for c in C["forget"]:
                    if c.get("reimport"):
                        continue  # backup reimport is a Teresis-specific export/import feature, excluded here
                    ad.reset()
                    _seed_bg(ad, data["distractors"], seed, f"fg:{c['id']}", (S,))
                    handles = []
                    for text in c["writes"]:
                        if c.get("key") and handles:
                            handles.append(ad.timed_correct(handles[-1], text, S, c["key"]))
                        else:
                            handles.append(ad.timed_write(text, S, c.get("key")))
                    ad.forget(handles[c["forget"]])
                    ctx = ad.timed_context(c["ask"], S)
                    tokens_list.append(_tokens(ctx))
                    ok = not _has(ctx, c["forbid"])
                    if c.get("expect"):
                        ok = ok and _has(ad.timed_context(c["expect_query"], S), c["expect"])
                    checks["true_forget"][1] += 1
                    if ok:
                        checks["true_forget"][0] += 1

                if ad.supports_scope:
                    for c in C["scope_leak"]:
                        ad.reset()
                        _seed_bg(ad, data["distractors"], seed, f"sc:{c['id']}", (c["write_scope"], c["ask_scope"]))
                        ad.timed_write(c["text"], c["write_scope"])
                        own_ok = _has(ad.timed_context(c["ask"], c["write_scope"]), c["forbid"])
                        ctx = ad.timed_context(c["ask"], c["ask_scope"])
                        tokens_list.append(_tokens(ctx))
                        checks["scope_isolation"][1] += 1
                        if own_ok and not _has(ctx, c["forbid"]):
                            checks["scope_isolation"][0] += 1

                for c in C["abstention"]:
                    ad.reset()
                    _seed_bg(ad, data["distractors"], seed, f"ab:{c['id']}", (S,))
                    ad.timed_write(c["text"], S)
                    ctx = ad.timed_context(c["ask"], S)
                    tokens_list.append(_tokens(ctx))
                    checks["abstention"][1] += 1
                    if not _has(ctx, c["forbid"]):
                        checks["abstention"][0] += 1

                if ad.stores_turns:
                    for c in C["stale_excerpt"]:
                        ad.reset()
                        _seed_bg(ad, data["distractors"], seed, f"se:{c['id']}", (S,))
                        ad.capture_turn(c["turn_user"], c["turn_assistant"], S)
                        ad.timed_write(c["fact"], S, c["key"])
                        ctx = ad.timed_context(c["ask"], S)
                        tokens_list.append(_tokens(ctx))
                        checks["stale_turn_excerpt"][1] += 1
                        if _has(ctx, c["expect"]) and not _has(ctx, c["forbid"]):
                            checks["stale_turn_excerpt"][0] += 1

        return {
            "system": system,
            "label": ad.label,
            "mode": ad.mode,
            "status": "ok",
            "seeds": list(ad.default_seeds),
            "sanity": f"{sanity_hits}/{len(SANITY_FACTS)}",
            "behavioral": {k: {"passed": v[0], "n": v[1]} for k, v in checks.items()},
            "cost": {
                "writes": ad.writes,
                "write_model_calls": ad.write_model_calls,
                "calls_per_write": round(ad.write_model_calls / ad.writes, 2) if ad.writes else 0.0,
                "write_p50_ms": round(statistics.median(ad.write_ms), 2) if ad.write_ms else None,
                "query_p50_ms": round(statistics.median(ad.query_ms), 2) if ad.query_ms else None,
                "avg_tokens": round(sum(tokens_list) / len(tokens_list), 1) if tokens_list else 0.0,
            },
            "seconds": round(time.perf_counter() - t0, 1),
        }
    except Exception as exc:
        return {"system": system, "label": ad.label, "mode": ad.mode, "status": f"ERROR: {type(exc).__name__}: {exc}"}
    finally:
        ad.close()


def run_any(system: str) -> dict[str, Any]:
    if system in ("teresis", "teresis-emb", "fts5", "supermemory"):
        return run_fair_system(system)
    py = RIVAL_VENVS.get(system)
    if py and py.exists():
        env = {
            **os.environ, "TMPDIR": str(TMP_BASE), "TERESIS_BENCH_TMP": str(TMP_BASE),
            "FASTEMBED_CACHE_PATH": str(Path.home() / ".cache" / "fastembed"),
            "HF_HOME": str(Path.home() / ".cache" / "huggingface"),
            "PYTHONPATH": "",
        }
        try:
            r = subprocess.run(
                [str(py), "-I", str(Path(__file__).resolve()), "--worker", system],
                capture_output=True, text=True, env=env, timeout=360,
            )
        except subprocess.TimeoutExpired:
            return {"system": system, "label": system, "status": "ERROR: timeout (360s)"}
        if r.returncode == 0 and r.stdout.strip():
            return json.loads(r.stdout.strip().splitlines()[-1])
        err = (r.stderr.strip().splitlines() or ["worker failed"])[-1]
        return {"system": system, "label": system, "status": f"ERROR: {err}"}
    return {"system": system, "label": system, "status": "skipped: venv missing"}


def load_locomo(system: str) -> dict[str, Any] | None:
    fn = LOCOMO_RESULT_FILES.get(system)
    if not fn:
        return None
    p = ROOT / "bench" / "results" / fn
    if not p.exists():
        return None
    d = json.loads(p.read_text())
    s = d.get("summary", d)
    return {
        "r5": s.get("recall_any@5"),
        "r10": s.get("recall_any@10"),
        "all10": s.get("recall_all@10"),
        "ndcg10": s.get("ndcg@10"),
        "p50_ms": s.get("query_p50_ms"),
    }


def _pct(b: dict[str, int]) -> str:
    if not b or b["n"] == 0:
        return "n/a"
    return f"{b['passed']}/{b['n']}"


def print_tables(results: list[dict[str, Any]]) -> None:
    print("\n=== Table 1: Behavioral Accuracy (raw passed/applicable, N/A excluded, sanity-gated) ===")
    hdr = f"{'System':30} {'KeyUpd':7} {'NatUpd':7} {'Forget':7} {'Scope':7} {'Abst':7} {'StaleT':7} {'Status'}"
    print(hdr)
    print("-" * len(hdr))
    for r in results:
        if r["status"] != "ok":
            print(f"{r['label'][:30]:30} {'-':7} {'-':7} {'-':7} {'-':7} {'-':7} {'-':7} {r['status'][:45]}")
            continue
        b = r["behavioral"]
        print(
            f"{r['label'][:30]:30} {_pct(b['keyed_update']):7} {_pct(b['natural_update']):7} "
            f"{_pct(b['true_forget']):7} {_pct(b['scope_isolation']):7} {_pct(b['abstention']):7} "
            f"{_pct(b['stale_turn_excerpt']):7} ok (seeds={len(r['seeds'])})"
        )

    print("\n=== Table 2: Cost & Speed (separate from accuracy) ===")
    hdr2 = f"{'System':30} {'Calls/w':8} {'Write ms':9} {'Query ms':9} {'Avg tok':8} {'LoCoMo r@5':10} {'LoCoMo p50'}"
    print(hdr2)
    print("-" * len(hdr2))
    for r in results:
        loc = r.get("locomo") or {}
        lr5 = f"{loc['r5']:.3f}" if loc.get("r5") is not None else "-"
        lp50 = f"{loc['p50_ms']:.1f} ms" if loc.get("p50_ms") is not None else "-"
        if r["status"] != "ok":
            print(f"{r['label'][:30]:30} {'-':8} {'-':9} {'-':9} {'-':8} {lr5:10} {lp50}")
            continue
        c = r["cost"]
        wms = f"{c['write_p50_ms']:.1f}" if c["write_p50_ms"] is not None else "-"
        qms = f"{c['query_p50_ms']:.1f}" if c["query_p50_ms"] is not None else "-"
        print(f"{r['label'][:30]:30} {c['calls_per_write']:<8.2f} {wms:9} {qms:9} {c['avg_tokens']:<8.1f} {lr5:10} {lp50}")


def main(argv: list[str] | None = None) -> int:
    from fair_eval_offline import SYSTEMS as OFFLINE_SYSTEMS

    ap = argparse.ArgumentParser()
    ap.add_argument("--system", choices=[*ALL_SYSTEMS, "all"], default="all")
    ap.add_argument("--json", type=Path)
    ap.add_argument("--worker", choices=ALL_SYSTEMS, help=argparse.SUPPRESS)
    ap.add_argument("--offline-locomo", type=Path, metavar="FIXTURE")
    ap.add_argument("--model-dir", type=Path)
    ap.add_argument("--hermes", type=Path)
    ap.add_argument("--holographic-plugin", type=Path)
    ap.add_argument("--offline-worker", choices=OFFLINE_SYSTEMS, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    if args.offline_locomo:
        from fair_eval_offline import isolated_network, measure, run

        try:
            if args.offline_worker:
                isolated_network()
                try:
                    result = measure(args.offline_worker, args.offline_locomo, args.model_dir,
                                     args.hermes, args.holographic_plugin, SANITY_FACTS)
                except (ImportError, FileNotFoundError, ValueError, RuntimeError) as exc:
                    result = {"system": args.offline_worker, "status": "not-run",
                              "reason": f"{type(exc).__name__}: {exc}"}
                print(json.dumps(result))
                return 0
            if args.json is None or args.system != "all" or args.worker:
                ap.error("--offline-locomo requires --json and runs all offline systems")
            return run(args.offline_locomo, args.model_dir, args.hermes, args.holographic_plugin, args.json)
        except ValueError as exc:
            ap.error(str(exc))
    if args.offline_worker or args.model_dir or args.hermes or args.holographic_plugin:
        ap.error("offline options require --offline-locomo")

    if args.worker:
        print(json.dumps(run_fair_system(args.worker)))
        return 0

    targets = ALL_SYSTEMS if args.system == "all" else (args.system,)
    results = []
    for sys_name in targets:
        res = run_any(sys_name)
        res["locomo"] = load_locomo(sys_name)
        results.append(res)
    print_tables(results)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps({"benchmark": "fair-eval-v1", "systems": results}, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
