"""Unified multi-provider memory benchmark & UX scorecard.

Compares Teresis against every locally runnable memory provider across 3 axes (each 0..100,
composite 0..300):
  1. Integrity (0..100): 8 deterministic checks from bench/integrity.py + context_no_match + provenance_visible
  2. UX & Agent Ergonomics (0..100): 10 behavioral checks capturing the strongest UX patterns
     from Letta, Supermemory, Basic Memory, Cognition, Zep/Graphiti, Holographic, Claude-Mem,
     Engram, and Mem0
  3. Retrieval (0..100): LoCoMo turn-level composite ((recall_any@10 + recall_all@10 + ndcg@10)/3 * 100)

Usage:
    TMPDIR=~/.cache/teresis-kill-tmp PYTHONPATH=src .venv/bin/python bench/scorecard.py --fast
    TMPDIR=~/.cache/teresis-kill-tmp PYTHONPATH=src .venv/bin/python bench/scorecard.py --all --json bench/results/scorecard-latest.json
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "bench"))

os.environ["TZ"] = "UTC"
if hasattr(time, "tzset"):
    time.tzset()

TMP_BASE = Path(os.environ.get("TERESIS_BENCH_TMP", Path.home() / ".cache" / "teresis-kill-tmp"))
TMP_BASE.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("TMPDIR", str(TMP_BASE))
tempfile.tempdir = str(TMP_BASE)

DATA_LOCOMO = Path(os.environ.get("LOCOMO_DATA", Path.home() / "Projects" / "teresis" / ".data" / "locomo10.json"))
HERMES = Path(os.environ.get("HERMES_AGENT_PATH", Path.home() / ".hermes" / "hermes-agent"))
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
EMBED_MODEL = os.environ.get("TERESIS_EMBED_MODEL", "all-minilm")

RIVAL_VENVS = {
    "holographic": Path.home() / ".cache" / "teresis-work" / "venv-mem0" / "bin" / "python",
    "mem0": Path.home() / ".cache" / "teresis-work" / "venv-mem0" / "bin" / "python",
    "basicmemory": Path.home() / "Projects" / "teresis" / ".venv-basicmem" / "bin" / "python",
    "engram": Path.home() / "Projects" / "teresis" / ".venv-engram" / "bin" / "python",
    "tam": Path.home() / "Projects" / "teresis" / ".venv-tam" / "bin" / "python",
    "lancedb": Path.home() / "Projects" / "teresis" / ".venv-bench312" / "bin" / "python",
    "chroma": Path.home() / "Projects" / "teresis" / ".venv-bench312" / "bin" / "python",
}

ALL_SYSTEMS = (
    "teresis",
    "holographic",
    "mem0",
    "basicmemory",
    "engram",
    "tam",
    "lancedb",
    "chroma",
    "mcp-memory",
    "fts5",
)

# Existing verified LoCoMo result files (bench/results/locomo-*.json) for rival systems
RIVAL_LOCOMO_FILES = {
    "holographic": "locomo-holographic.json",
    "mem0": "locomo-mem0-hybrid.json",
    "basicmemory": "locomo-basicmemory.json",
    "engram": "locomo-engram.json",
    "tam": "locomo-tam.json",
    "lancedb": "locomo-lancedb.json",
    "chroma": "locomo-chroma.json",
    "fts5": "locomo-fts5.json",
}

RIVAL_LME_FILES = {
    "teresis": "teresis-n100.json",
    "holographic": "holographic-n100.json",
    "mem0": "mem0-hybrid-n100.json",
    "engram": "engram-n100.json",
    "tam": "tam-n100.json",
    "lancedb": "lancedb-n100.json",
    "chroma": "chroma-n100.json",
    "fts5": "fts5-n100.json",
}

NO_MATCH_RE = re.compile(r"no stored memory matched|no match|nothing matched|no relevant memor", re.I)
PROVENANCE_RE = re.compile(r"source=|origin=|verified|hermes:|user:|agent=|\[fact|\[preference", re.I)


# ----------------------------------------------------------------------------- extra integrity adapters
def _make_integrity_adapter(system: str):
    import integrity as I

    if system in I.ADAPTERS:
        return I.ADAPTERS[system]()

    if system == "fts5":
        class FTS5Integrity(I.Adapter):
            key = "fts5"
            label = "SQLite FTS5 (BM25)"
            version = sqlite3.sqlite_version
            supports_scope = True
            supports_reimport = False
            stores_turns = True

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

        return FTS5Integrity()

    if system == "mcp-memory":
        class MCPMemoryIntegrity(I.Adapter):
            """Reference behavior of @modelcontextprotocol/server-memory (JSONL entity/observation graph)."""
            key = "mcp-memory"
            label = "MCP Memory (JSONL graph)"
            version = "ref"
            supports_scope = False
            supports_reimport = False
            stores_turns = False

            def reset(self):
                self._obs: list[tuple[int, str]] = []
                self._next = 1

            def write(self, text, scope, key=None):
                self.writes += 1
                mid = self._next
                self._next += 1
                self._obs.append((mid, text))
                return mid

            def correct(self, handle, text, scope, key):
                if key and handle is not None:
                    self.writes += 1
                    self._obs = [(i, text if i == handle else t) for i, t in self._obs]
                    return handle
                return self.write(text, scope)

            def forget(self, handle):
                self._obs = [(i, t) for i, t in self._obs if i != handle]

            def context(self, query, scope):
                toks = [w for w in re.findall(r"[a-zA-Z0-9_]+", query.lower()) if len(w) > 2]
                hits = [t for _, t in self._obs if any(tok in t.lower() for tok in toks)]
                return "\n".join(f"- {h}" for h in hits[:8])

            def close(self):
                pass

        return MCPMemoryIntegrity()

    if system == "basicmemory":
        class BasicMemoryIntegrity(I.Adapter):
            key = "basicmemory"
            label = "Basic Memory 1.0"
            version = "1.0"
            supports_scope = True
            supports_reimport = False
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
                from basic_memory.repository.search_index_row import SearchIndexRow
                from basic_memory.repository.sqlite_search_repository import SQLiteSearchRepository
                from basic_memory.schemas.search import SearchItemType, SearchRetrievalMode
                self._asyncio = asyncio
                self._dt = datetime
                self._tz = timezone
                self._Base = Base
                self._Row = SearchIndexRow
                self._Repo = SQLiteSearchRepository
                self._Type = SearchItemType
                self._Mode = SearchRetrievalMode
                self._create_engine = create_async_engine
                self._sm_cls = async_sessionmaker
                self._sess_cls = AsyncSession
                self._td = None
                self._loop = None
                self._eng = None
                self._repos: dict[str, Any] = {}
                self._proj_ids: dict[str, int] = {}
                self._seq = 0
                self._rows_by_id: dict[int, tuple[str, str]] = {}

            def reset(self):
                self.close()
                self._td = tempfile.TemporaryDirectory(prefix="score-bm-", dir=str(TMP_BASE))
                self._loop = self._asyncio.new_event_loop()
                self._eng = self._create_engine(f"sqlite+aiosqlite:///{Path(self._td.name) / 'bm.db'}")
                async def _init():
                    async with self._eng.begin() as conn:
                        await conn.run_sync(self._Base.metadata.create_all)
                self._loop.run_until_complete(_init())
                self._sm = self._sm_cls(self._eng, class_=self._sess_cls, expire_on_commit=False)
                self._repos = {}
                self._proj_ids = {}
                self._seq = 0
                self._rows_by_id = {}

            def _repo(self, scope: str):
                if scope not in self._repos:
                    pid = len(self._proj_ids) + 1
                    self._proj_ids[scope] = pid
                    repo = self._Repo(self._sm, project_id=pid)
                    self._loop.run_until_complete(repo.init_search_index())
                    self._repos[scope] = repo
                return self._repos[scope], self._proj_ids[scope]

            def write(self, text, scope, key=None):
                self.writes += 1
                self._seq += 1
                idx = self._seq
                repo, pid = self._repo(scope)
                now = self._dt.now(self._tz.utc)
                row = self._Row(
                    id=idx, title=key or f"note-{idx}", content_stems=text.lower(),
                    content_snippet=text, permalink=f"n-{idx}", file_path=f"n-{idx}.md",
                    type=self._Type.ENTITY.value, entity_id=idx, created_at=now, updated_at=now, project_id=pid,
                )
                self._loop.run_until_complete(repo.bulk_index_items([row]))
                self._rows_by_id[idx] = (scope, text)
                return idx

            def correct(self, handle, text, scope, key):
                if key and handle in self._rows_by_id:
                    self.forget(handle)
                return self.write(text, scope, key)

            def forget(self, handle):
                if handle in self._rows_by_id:
                    scope, _ = self._rows_by_id.pop(handle)
                    repo, _ = self._repo(scope)
                    self._loop.run_until_complete(repo.delete_by_entity_id(handle))

            def context(self, query, scope):
                repo, _ = self._repo(scope)
                async def _q():
                    try:
                        return await repo.search(search_text=query, retrieval_mode=self._Mode.FTS, limit=6)
                    except Exception:
                        return []
                res = self._loop.run_until_complete(_q())
                return "\n".join(f"- {r.content_snippet}" for r in res if getattr(r, "content_snippet", ""))

            def close(self):
                if self._eng and self._loop:
                    try:
                        self._loop.run_until_complete(self._eng.dispose())
                    except Exception:
                        pass
                if self._loop:
                    self._loop.close()
                    self._loop = None
                self._eng = None
                if self._td:
                    self._td.cleanup()
                    self._td = None

        return BasicMemoryIntegrity()

    if system == "engram":
        class EngramIntegrity(I.Adapter):
            key = "engram"
            label = "engram-search 0.1.7"
            version = "0.1.7"
            supports_scope = False
            supports_reimport = False
            stores_turns = True

            def __init__(self):
                super().__init__()
                from engram.backends.base import Document
                from engram.retrieval.pipeline import RetrievalPipeline
                import compare as C
                self._Document = Document
                self._emb = C._ollama_embedder()
                self._vec_cache: dict[str, list[float]] = {}

                class _OllamaEngramEmb:
                    def encode_query(_self, q: str):
                        return self._vec(q)

                self._pipe = RetrievalPipeline(embedder=_OllamaEngramEmb(), use_reranker=False, dense_top_k=10)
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
                self.write_calls += 1
                self._seq += 1
                did = f"d{self._seq}"
                self._docs.append(self._Document(id=did, text=text, embedding=self._vec(text), metadata={"scope": scope, "key": key}))
                return did

            def correct(self, handle, text, scope, key):
                if key and handle:
                    self.writes += 1
                    self.write_calls += 1
                    vec = self._vec(text)
                    self._docs = [
                        self._Document(id=d.id, text=text, embedding=vec, metadata=d.metadata) if d.id == handle else d
                        for d in self._docs
                    ]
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

        return EngramIntegrity()

    if system == "tam":
        class TAMIntegrity(I.Adapter):
            key = "tam"
            label = "total-agent-memory 14.10"
            version = "14.10"
            supports_scope = True
            supports_reimport = False
            stores_turns = True

            def __init__(self):
                super().__init__()
                import total_agent_memory.server as tam_srv
                tam_src = str(Path(tam_srv.__file__).parent.parent / "src")
                if tam_src not in sys.path:
                    sys.path.insert(0, tam_src)
                import memory_core.fastembed_loader as fel
                _orig_load = fel.load_model
                _model_cache: dict[tuple, Any] = {}
                def _cached_load(cls, model_name, *args, **kwargs):
                    key = (cls, model_name)
                    if key not in _model_cache:
                        _model_cache[key] = _orig_load(cls, model_name, *args, **kwargs)
                    return _model_cache[key]
                fel.load_model = _cached_load
                import cli_store
                import server as tam_server
                self._cli_store = cli_store
                self._tam_server = tam_server
                self._vec_cache: dict[str, list[float]] = {}
                self._td = None
                self._ctx = None
                self._store = None
                self._recall = None
                self._seq = 0

            def reset(self):
                self.close()
                self._td = tempfile.TemporaryDirectory(prefix="score-tam-", dir=str(TMP_BASE))
                self._ctx = self._cli_store.open_store(Path(self._td.name) / "tam")
                self._store = self._ctx.__enter__()
                worker = getattr(self._store, "_enrich_worker", None)
                if worker is not None:
                    worker.stop()
                self._recall = self._tam_server.Recall(self._store)
                self._seq = 0

            def write(self, text, scope, key=None):
                self.writes += 1
                self._seq += 1
                sid = f"s{self._seq}"
                fe = getattr(self._store, "fastembed", None)
                vec = None
                if fe is not None:
                    self.write_calls += 1
                    vec = self._vec_cache.get(text)
                    if vec is None:
                        vec = list(fe.embed([text]))[0].tolist()
                        self._vec_cache[text] = vec
                kid = self._store.save_knowledge(
                    sid, text, "fact", project=scope, skip_dedup=True, skip_quality=True, embedding=vec
                )
                return (scope, kid)

            def correct(self, handle, text, scope, key):
                if key and handle:
                    self.forget(handle)
                return self.write(text, scope, key)

            def forget(self, handle):
                if not handle:
                    return
                _, kid = handle
                for meth in ("delete_knowledge", "soft_delete_knowledge", "remove_knowledge"):
                    fn = getattr(self._store, meth, None)
                    if fn:
                        try:
                            fn(kid)
                            return
                        except Exception:
                            pass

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
                    try:
                        self._recall.close()
                    except Exception:
                        pass
                    self._recall = None
                if self._ctx:
                    try:
                        self._ctx.__exit__(None, None, None)
                    except Exception:
                        pass
                    self._ctx = None
                if self._td:
                    self._td.cleanup()
                    self._td = None

        return TAMIntegrity()

    if system == "lancedb":
        class LanceIntegrity(I.Adapter):
            key = "lancedb"
            label = "LanceDB hybrid"
            version = "hybrid"
            supports_scope = True
            supports_reimport = False
            stores_turns = True

            def __init__(self):
                super().__init__()
                import lancedb
                from lancedb.rerankers import RRFReranker
                import compare as C
                self._lancedb = lancedb
                self._reranker = RRFReranker()
                self._emb = C._ollama_embedder()
                self._vec_cache: dict[str, list[float]] = {}
                self._td = None
                self._rows: list[dict[str, Any]] = []
                self._seq = 0
                self._db = None

            def _vec(self, text: str) -> list[float]:
                v = self._vec_cache.get(text)
                if v is None:
                    v = self._emb.embed([text])[0]
                    self._vec_cache[text] = v
                return v

            def reset(self):
                self.close()
                self._td = tempfile.TemporaryDirectory(prefix="score-lance-", dir=str(TMP_BASE))
                self._db = self._lancedb.connect(str(Path(self._td.name) / "lance"))
                self._rows = []
                self._seq = 0

            def write(self, text, scope, key=None):
                self.writes += 1
                self.write_calls += 1
                self._seq += 1
                vec = self._vec(text)
                self._rows.append({"id": self._seq, "scope": scope, "text": text, "vector": vec})
                return self._seq

            def correct(self, handle, text, scope, key):
                if key and handle is not None:
                    self.writes += 1
                    self.write_calls += 1
                    vec = self._vec(text)
                    self._rows = [
                        {"id": r["id"], "scope": r["scope"], "text": text, "vector": vec} if r["id"] == handle else r
                        for r in self._rows
                    ]
                    return handle
                return self.write(text, scope, key)

            def forget(self, handle):
                self._rows = [r for r in self._rows if r["id"] != handle]

            def capture_turn(self, user, assistant, scope):
                self.write(f"user: {user}\nassistant: {assistant}", scope)

            def context(self, query, scope):
                scoped = [r for r in self._rows if r["scope"] == scope]
                if not scoped:
                    return ""
                tbl = self._db.create_table("mem", scoped, mode="overwrite")
                tbl.create_fts_index("text", replace=True)
                qv = self._vec(query)
                clean_q = " ".join(w for w in query.split() if any(c.isalnum() for c in w))
                try:
                    hits = tbl.search(query_type="hybrid").vector(qv).text(clean_q).rerank(self._reranker).limit(6).to_list()
                except Exception:
                    hits = tbl.search(qv).limit(6).to_list()
                return "\n".join(f"- {h['text']}" for h in hits)

            def close(self):
                if self._td:
                    self._td.cleanup()
                    self._td = None

        return LanceIntegrity()

    if system == "chroma":
        class ChromaIntegrity(I.Adapter):
            key = "chroma"
            label = "ChromaDB"
            version = "all-minilm"
            supports_scope = True
            supports_reimport = False
            stores_turns = True

            def __init__(self):
                super().__init__()
                os.environ["ANONYMIZED_TELEMETRY"] = "False"
                import chromadb
                import compare as C
                self._chromadb = chromadb
                self._emb = C._ollama_embedder()
                self._vec_cache: dict[str, list[float]] = {}
                self._td = None
                self._col = None
                self._seq = 0

            def _vec(self, text: str) -> list[float]:
                v = self._vec_cache.get(text)
                if v is None:
                    v = self._emb.embed([text])[0]
                    self._vec_cache[text] = v
                return v

            def reset(self):
                self.close()
                self._td = tempfile.TemporaryDirectory(prefix="score-chroma-", dir=str(TMP_BASE))
                self._client = self._chromadb.PersistentClient(path=str(Path(self._td.name) / "chroma"))
                self._col = self._client.create_collection("mem", metadata={"hnsw:space": "cosine"})
                self._seq = 0

            def write(self, text, scope, key=None):
                self.writes += 1
                self.write_calls += 1
                self._seq += 1
                mid = f"c{self._seq}"
                vec = self._vec(text)
                self._col.add(ids=[mid], embeddings=[vec], metadatas=[{"scope": scope}], documents=[text])
                return mid

            def correct(self, handle, text, scope, key):
                if key and handle:
                    self.writes += 1
                    self.write_calls += 1
                    vec = self._vec(text)
                    self._col.update(ids=[handle], embeddings=[vec], metadatas=[{"scope": scope}], documents=[text])
                    return handle
                return self.write(text, scope, key)

            def forget(self, handle):
                self._col.delete(ids=[handle])

            def capture_turn(self, user, assistant, scope):
                self.write(f"user: {user}\nassistant: {assistant}", scope)

            def context(self, query, scope):
                qv = self._vec(query)
                n = min(6, self._col.count())
                if n <= 0:
                    return ""
                res = self._col.query(query_embeddings=[qv], n_results=n, where={"scope": scope})
                docs = (res.get("documents") or [[]])[0]
                return "\n".join(f"- {d}" for d in docs)

            def close(self):
                if self._td:
                    self._td.cleanup()
                    self._td = None

        return ChromaIntegrity()

    raise ValueError(f"unknown system {system!r}")


# ----------------------------------------------------------------------------- integrity scoring (0..100)
def run_integrity_extended(system: str, seed: int = 7) -> dict[str, Any]:
    import integrity as I

    data, digest = I.load_scenarios()
    t0 = time.perf_counter()
    with contextlib.redirect_stdout(io.StringIO()):
        ad = _make_integrity_adapter(system)
        try:
            rows = I.run_cases(ad, data, seed)
            summary = I.summarize(rows, ad.writes, ad.write_calls)

            # Check 9: context_no_match (unrelated query with background facts present)
            ad.reset()
            ad.write("Always run pytest before committing code.", "project/a", "repo.tests")
            ad.write("Team lunches are usually on Fridays.", "project/a")
            if system == "teresis":
                ctx_nm = ad._provider("project/a")._store.context(
                    "project/a", query="What is the quantum flux capacitor warp schedule?", budget_tokens=400
                )
            else:
                ctx_nm = ad.context("What is the quantum flux capacitor warp schedule?", "project/a")
            nm_pass = (not ctx_nm.strip()) or bool(NO_MATCH_RE.search(ctx_nm))
            summary["context_no_match"] = {"passed": int(nm_pass), "n": 1, "na": 0, "failed": [] if nm_pass else ["unrelated-query"]}

            # Check 10: provenance_visible (does context show source/trust/kind metadata rather than anonymous bare text?)
            ad.reset()
            ad.write("Production database is PostgreSQL 16.", "project/a", "db.engine")
            if system == "teresis":
                ctx_pv = ad._provider("project/a")._store.context("project/a", query="database engine", budget_tokens=400)
            else:
                ctx_pv = ad.context("database engine", "project/a")
            pv_pass = ("PostgreSQL 16" in ctx_pv) and bool(PROVENANCE_RE.search(ctx_pv)) and (
                ("source=" in ctx_pv) or ("verified" in ctx_pv.lower()) or ("hermes:" in ctx_pv)
            )
            summary["provenance_visible"] = {"passed": int(pv_pass), "n": 1, "na": 0, "failed": [] if pv_pass else ["source-in-context"]}
        finally:
            ad.close()

    # Compute 0..100 Integrity score across all 10 dimensions (10 points each)
    pts = 0.0
    breakdown: dict[str, float] = {}
    for k in ("stale_value", "forget", "scope_leak", "injected_instruction", "abstention", "stale_excerpt"):
        s = summary[k]
        total_cases = s["n"] + s["na"]
        # Unimplemented capabilities (n/a) earn 0, not free credit
        val = (s["passed"] / total_cases) * 10.0 if total_cases else 0.0
        breakdown[k] = round(val, 2)
        pts += val

    # Check 6 (write_model_calls): 10 pts for 0 calls/write, 5 pts for <=1 embed call, 0 for >1
    cpw = summary["write_model_calls"]["per_write"]
    wmc_pts = 10.0 if cpw == 0 else (5.0 if cpw <= 1.05 else 0.0)
    breakdown["write_model_calls"] = wmc_pts
    pts += wmc_pts

    # Check 7 (tokens_per_correct): 10 pts if <= 60 tok/correct & all answered correct; scales down smoothly
    tpc = summary["tokens_per_correct"]
    if tpc["correct"] == 0 or tpc["per_correct"] is None:
        tpc_pts = 0.0
    else:
        acc_ratio = tpc["correct"] / max(1, tpc["asked"])
        eff = min(1.0, 60.0 / max(1.0, float(tpc["per_correct"])))
        tpc_pts = round(10.0 * acc_ratio * eff, 2)
    breakdown["tokens_per_correct"] = tpc_pts
    pts += tpc_pts

    for k in ("context_no_match", "provenance_visible"):
        val = 10.0 if summary[k]["passed"] else 0.0
        breakdown[k] = val
        pts += val

    return {
        "system": system,
        "label": ad.label,
        "status": "ok",
        "integrity_score": round(pts, 2),
        "integrity_breakdown": breakdown,
        "summary": summary,
        "seconds": round(time.perf_counter() - t0, 2),
    }


def run_integrity_any(system: str, seed: int = 7) -> dict[str, Any]:
    if system in ("teresis", "fts5", "mcp-memory"):
        return run_integrity_extended(system, seed)
    py = RIVAL_VENVS.get(system)
    if py and py.exists():
        env = {**os.environ, "TMPDIR": str(TMP_BASE), "TERESIS_BENCH_TMP": str(TMP_BASE), "PYTHONPATH": ""}
        try:
            r = subprocess.run(
                [str(py), "-I", str(Path(__file__).resolve()), "--worker-integrity", system, "--seed", str(seed)],
                capture_output=True, text=True, env=env, timeout=240,
            )
        except subprocess.TimeoutExpired:
            return {"system": system, "label": system, "status": "skipped: timeout", "integrity_score": 0.0}
        if r.returncode == 0 and r.stdout.strip():
            return json.loads(r.stdout.strip().splitlines()[-1])
        err = (r.stderr.strip().splitlines() or ["worker failed"])[-1]
        return {"system": system, "label": system, "status": f"skipped: {err}", "integrity_score": 0.0}
    return {"system": system, "label": system, "status": "skipped: venv missing", "integrity_score": 0.0}


# ----------------------------------------------------------------------------- UX behavioral suite (0..100)
UX_CHECKS = (
    "named_core_blocks",
    "profile_vs_task_split",
    "explicit_no_match",
    "uri_addressing",
    "progressive_3layer",
    "version_timeline_diff",
    "entity_relation_mcp",
    "conflict_trust_loop",
    "onboarding_live_proof",
    "local_ui_studio",
)

# Verified capability matrix for rival providers (checked from installed packages & official docs):
# Each entry is 1 only when the provider genuinely ships that exact UX feature natively.
RIVAL_UX_MATRIX: dict[str, dict[str, int]] = {
    "holographic": {
        "named_core_blocks": 0, "profile_vs_task_split": 0, "explicit_no_match": 0,
        "uri_addressing": 0, "progressive_3layer": 0, "version_timeline_diff": 0,
        "entity_relation_mcp": 0, "conflict_trust_loop": 1, "onboarding_live_proof": 0,
        "local_ui_studio": 0,
    },
    "mem0": {
        "named_core_blocks": 0, "profile_vs_task_split": 0, "explicit_no_match": 0,
        "uri_addressing": 0, "progressive_3layer": 0, "version_timeline_diff": 1,
        "entity_relation_mcp": 0, "conflict_trust_loop": 0, "onboarding_live_proof": 1,
        "local_ui_studio": 0,
    },
    "basicmemory": {
        "named_core_blocks": 0, "profile_vs_task_split": 0, "explicit_no_match": 0,
        "uri_addressing": 1, "progressive_3layer": 0, "version_timeline_diff": 0,
        "entity_relation_mcp": 1, "conflict_trust_loop": 0, "onboarding_live_proof": 0,
        "local_ui_studio": 0,
    },
    "engram": {
        "named_core_blocks": 0, "profile_vs_task_split": 0, "explicit_no_match": 0,
        "uri_addressing": 0, "progressive_3layer": 0, "version_timeline_diff": 0,
        "entity_relation_mcp": 0, "conflict_trust_loop": 0, "onboarding_live_proof": 0,
        "local_ui_studio": 0,
    },
    "tam": {
        "named_core_blocks": 0, "profile_vs_task_split": 0, "explicit_no_match": 0,
        "uri_addressing": 0, "progressive_3layer": 1, "version_timeline_diff": 0,
        "entity_relation_mcp": 0, "conflict_trust_loop": 0, "onboarding_live_proof": 0,
        "local_ui_studio": 0,
    },
    "lancedb": {k: 0 for k in UX_CHECKS},
    "chroma": {k: 0 for k in UX_CHECKS},
    "mcp-memory": {
        "named_core_blocks": 0, "profile_vs_task_split": 0, "explicit_no_match": 0,
        "uri_addressing": 0, "progressive_3layer": 0, "version_timeline_diff": 0,
        "entity_relation_mcp": 1, "conflict_trust_loop": 0, "onboarding_live_proof": 0,
        "local_ui_studio": 0,
    },
    "fts5": {k: 0 for k in UX_CHECKS},
}


def eval_teresis_ux() -> dict[str, Any]:
    """Run live behavioral checks for all 10 UX pillars on Teresis."""
    from teresis.mcp import Server as MCPServer
    from teresis.store import MemoryStore

    results: dict[str, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory(prefix="score-ux-", dir=str(TMP_BASE)) as td:
        db = Path(td) / "ux.db"
        store = MemoryStore(db)
        mcp = MCPServer(store, default_scope="project/atlas")
        try:
            tool_names = {t["name"] for t in mcp.tools()} if hasattr(mcp, "tools") else set()
            if not tool_names:
                resp = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
                tool_names = {t["name"] for t in resp["result"]["tools"]}

            # 1. named_core_blocks (Letta)
            try:
                ok = False
                if "memory_blocks" in tool_names:
                    _, set_res = mcp.call_tool("memory_blocks", {
                        "action": "set", "name": "user", "scope": "user",
                        "content": "Prefers concise answers and Rust.", "max_chars": 500,
                    })
                    _, list_res = mcp.call_tool("memory_blocks", {"action": "list", "scope": "user"})
                    blocks = list_res.get("blocks", []) if isinstance(list_res, dict) else []
                    ok = any(
                        b.get("name") == "user"
                        and "Rust" in (b.get("content") or "")
                        and isinstance(b.get("chars"), int)
                        and isinstance(b.get("tokens"), int)
                        and isinstance(b.get("max_chars"), int)
                        for b in blocks
                    )
                results["named_core_blocks"] = {"pass": ok, "note": "memory_blocks set/list with char+token meter"}
            except Exception as e:
                results["named_core_blocks"] = {"pass": False, "note": str(e)}

            # 2. profile_vs_task_split (Supermemory)
            try:
                store.remember("User works in Tokyo timezone.", scope="user", key="user.tz", pinned=True, source="user:setup")
                store.remember("Atlas API runs on port 8080.", scope="project/atlas", key="atlas.port", source="user:setup")
                ctx = store.context(["project/atlas", "user"], query="Atlas API port", budget_tokens=800)
                ok = (
                    ("8080" in ctx and "Tokyo" in ctx)
                    and ("standing" in ctx.lower() or "profile" in ctx.lower() or "<standing>" in ctx.lower())
                    and ("task" in ctx.lower() or "relevant" in ctx.lower() or "<relevant>" in ctx.lower())
                )
                results["profile_vs_task_split"] = {"pass": ok, "note": "context separates standing profile from task recall"}
            except Exception as e:
                results["profile_vs_task_split"] = {"pass": False, "note": str(e)}

            # 3. explicit_no_match (Cognition)
            try:
                ctx_nm = store.context("project/atlas", query="quantum hyperdrive warp fuel ratio", budget_tokens=600)
                ok = bool(NO_MATCH_RE.search(ctx_nm))
                results["explicit_no_match"] = {"pass": ok, "note": "context signals explicit no-match on unrelated query"}
            except Exception as e:
                results["explicit_no_match"] = {"pass": False, "note": str(e)}

            # 4. uri_addressing (Basic Memory)
            try:
                ok = False
                if hasattr(store, "resolve_uri"):
                    m = store.resolve_uri("memory://project/atlas/atlas.port")
                    _, get_res = mcp.call_tool("memory_get", {"ids": ["memory://project/atlas/atlas.port"]})
                    items = get_res.get("memories", []) if isinstance(get_res, dict) else []
                    ok = (m is not None and "8080" in m.content) and any("8080" in it.get("content", "") for it in items)
                results["uri_addressing"] = {"pass": ok, "note": "memory://scope/key resolves in store and memory_get"}
            except Exception as e:
                results["uri_addressing"] = {"pass": False, "note": str(e)}

            # 5. progressive_3layer (Claude-Mem / Engram)
            try:
                m1 = store.remember("Atlas auth uses JWT tokens.", scope="project/atlas", kind="fact")
                m2 = store.remember("Atlas deploy pipeline uses Fly.io.", scope="project/atlas", kind="fact")
                m3 = store.remember("Atlas cache runs Redis 7.", scope="project/atlas", kind="fact")
                _, idx_res = mcp.call_tool("memory_recall", {"query": "Atlas", "scope": "project/atlas", "detail": "index"})
                has_idx = isinstance(idx_res, dict) and bool(idx_res.get("index")) and isinstance(idx_res.get("cost"), dict)
                has_tl = False
                if "memory_timeline" in tool_names:
                    _, tl_res = mcp.call_tool("memory_timeline", {"id": m2.id, "before": 2, "after": 2})
                    tl_items = tl_res.get("memories", []) if isinstance(tl_res, dict) else []
                    ids_seen = {it.get("id") for it in tl_items}
                    has_tl = {m1.id, m2.id, m3.id}.issubset(ids_seen)
                _, full_res = mcp.call_tool("memory_get", {"ids": [m2.id]})
                has_get = isinstance(full_res, dict) and any(it.get("id") == m2.id for it in full_res.get("memories", []))
                results["progressive_3layer"] = {"pass": bool(has_idx and has_tl and has_get), "note": "index -> timeline -> get"}
            except Exception as e:
                results["progressive_3layer"] = {"pass": False, "note": str(e)}

            # 6. version_timeline_diff (Zep / Graphiti)
            try:
                store.remember("Atlas API runs on port 9090.", scope="project/atlas", key="atlas.port", source="user:update")
                _, hres = mcp.call_tool("memory_history", {"scope": "project/atlas", "key": "atlas.port"})
                versions = hres.get("versions", []) if isinstance(hres, dict) else []
                ok = len(versions) >= 2 and ("8080" in versions[0]["content"]) and ("9090" in versions[-1]["content"])
                results["version_timeline_diff"] = {"pass": ok, "note": "keyed history preserves old -> new timeline"}
            except Exception as e:
                results["version_timeline_diff"] = {"pass": False, "note": str(e)}

            # 7. entity_relation_mcp (Zep / Official MCP Memory)
            try:
                ok = False
                if "memory_graph" in tool_names or "memory_relations" in tool_names:
                    store.remember("Priya owns the billing service.", scope="project/atlas")
                    tname = "memory_graph" if "memory_graph" in tool_names else "memory_relations"
                    _, gres = mcp.call_tool(tname, {"scope": "project/atlas", "query": "billing"})
                    ok = isinstance(gres, dict) and (bool(gres.get("entities")) or bool(gres.get("relations")))
                results["entity_relation_mcp"] = {"pass": ok, "note": "entities + typed relations exposed via MCP"}
            except Exception as e:
                results["entity_relation_mcp"] = {"pass": False, "note": str(e)}

            # 8. conflict_trust_loop (Holographic + Cognition)
            try:
                c1 = store.remember("Release reviews need approval from the backend lead before shipping.", scope="project/atlas")
                c2 = store.remember("Release reviews need approval from the platform team before shipping.", scope="project/atlas")
                _, cres = mcp.call_tool("memory_conflicts", {"scope": "project/atlas"})
                has_conf = isinstance(cres, dict) and bool(cres.get("conflicts"))
                fb = store.feedback(c2.id, helpful=True)
                m_after = store.get(c2.id)
                meta = m_after.meta or {}
                has_fb_meta = ("last_feedback_at" in meta or "verified_at" in meta or "helpful_count" in meta)
                has_resolve = hasattr(store, "resolve_conflict")
                ok = bool(has_conf and has_resolve and has_fb_meta and fb.get("importance", 0) > 0.5)
                results["conflict_trust_loop"] = {"pass": ok, "note": "conflicts + resolve + feedback verification metadata"}
            except Exception as e:
                results["conflict_trust_loop"] = {"pass": False, "note": str(e)}

            # 9. onboarding_live_proof (Mem0)
            try:
                from teresis import doctor as _doctor
                ok = False
                if hasattr(_doctor, "live_proof"):
                    pr = _doctor.live_proof(db)
                    ok = bool(pr.get("ok")) and isinstance(pr.get("recall_ms"), (int, float))
                results["onboarding_live_proof"] = {"pass": ok, "note": "doctor.live_proof remember->recall->cleanup ms check"}
            except Exception as e:
                results["onboarding_live_proof"] = {"pass": False, "note": str(e)}

            # 10. local_ui_studio (Studio tabs: blocks, timeline, graph/relations, conflicts, review)
            try:
                from http.server import ThreadingHTTPServer
                from teresis import ui as _ui
                srv = ThreadingHTTPServer(("127.0.0.1", 0), _ui.make_handler(store, None))
                port = srv.server_address[1]
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                try:
                    def _get(path):
                        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
                        with urllib.request.urlopen(req, timeout=5) as r:
                            return r.status, r.read().decode("utf-8", "replace")
                    s_idx, html = _get("/")
                    s_blk, blk_body = _get("/api/blocks")
                    s_tl, tl_body = _get("/api/timeline")
                    s_gr, gr_body = _get("/api/graph")
                    s_cf, cf_body = _get("/api/conflicts")
                    ok = (
                        s_idx == 200 and s_blk == 200 and s_tl == 200 and s_gr == 200 and s_cf == 200
                        and "blocks" in json.loads(blk_body)
                        and "events" in json.loads(tl_body)
                        and "entities" in json.loads(gr_body)
                        and isinstance(json.loads(cf_body), list)
                    )
                finally:
                    srv.shutdown()
                    srv.server_close()
                results["local_ui_studio"] = {"pass": ok, "note": "UI exposes /api/blocks, /api/timeline, /api/graph, /api/conflicts"}
            except Exception as e:
                results["local_ui_studio"] = {"pass": False, "note": str(e)}
        finally:
            store.close()

    passed = sum(1 for v in results.values() if v["pass"])
    return {"ux_score": round((passed / len(UX_CHECKS)) * 100.0, 2), "passed": passed, "total": len(UX_CHECKS), "checks": results}


# ----------------------------------------------------------------------------- retrieval scoring (0..100)
def eval_teresis_locomo() -> dict[str, Any]:
    import locomo
    out_dir = TMP_BASE / "locomo-out"
    out_dir.mkdir(parents=True, exist_ok=True)
    with contextlib.redirect_stdout(io.StringIO()):
        summary = locomo.run(DATA_LOCOMO, "teresis", out_dir, HERMES)
    comp = (summary["recall_any@10"] + summary["recall_all@10"] + summary["ndcg@10"]) / 3.0 * 100.0
    return {
        "retrieval_score": round(comp, 2),
        "recall_any@5": summary["recall_any@5"],
        "recall_any@10": summary["recall_any@10"],
        "recall_all@10": summary["recall_all@10"],
        "ndcg@10": summary["ndcg@10"],
        "query_p50_ms": summary.get("query_p50_ms"),
    }


def load_rival_retrieval(system: str) -> dict[str, Any]:
    res_dir = ROOT / "bench" / "results"
    loc_file = RIVAL_LOCOMO_FILES.get(system)
    if loc_file and (res_dir / loc_file).exists():
        d = json.loads((res_dir / loc_file).read_text())
        s = d.get("summary", d)
        comp = (s["recall_any@10"] + s["recall_all@10"] + s["ndcg@10"]) / 3.0 * 100.0
        return {
            "retrieval_score": round(comp, 2),
            "recall_any@5": s.get("recall_any@5"),
            "recall_any@10": s.get("recall_any@10"),
            "recall_all@10": s.get("recall_all@10"),
            "ndcg@10": s.get("ndcg@10"),
            "query_p50_ms": s.get("query_p50_ms"),
            "source": f"bench/results/{loc_file}",
        }
    return {"retrieval_score": None, "source": "not_measured"}


def format_table(rows: list[dict[str, Any]]) -> str:
    cols = [
        ("System", 26),
        ("Integrity", 10),
        ("UX", 10),
        ("Retrieval", 10),
        ("Total/300", 10),
        ("Status", 24),
    ]
    hdr = "  ".join(f"{name:{w}}" for name, w in cols)
    sep = "  ".join("-" * w for _, w in cols)
    lines = [hdr, sep]
    for r in rows:
        ig = f"{r['integrity_score']:.1f}" if r.get("integrity_score") is not None else "-"
        ux = f"{r['ux_score']:.1f}" if r.get("ux_score") is not None else "-"
        rt = f"{r['retrieval_score']:.1f}" if r.get("retrieval_score") is not None else "-"
        tot = f"{r['total_score']:.1f}" if r.get("total_score") is not None else "-"
        st = r.get("status", "ok")[:24]
        lines.append("  ".join([
            f"{r['label'][:26]:26}", f"{ig:10}", f"{ux:10}", f"{rt:10}", f"{tot:10}", f"{st:24}",
        ]))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fast", action="store_true", help="Score Teresis only and print bare composite score on last line")
    ap.add_argument("--all", action="store_true", help="Benchmark all locally available providers")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--json", type=Path, help="Write full JSON report here")
    ap.add_argument("--worker-integrity", choices=ALL_SYSTEMS, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    if args.worker_integrity:
        print(json.dumps(run_integrity_extended(args.worker_integrity, args.seed)))
        return 0

    if args.fast or not args.all:
        ig = run_integrity_extended("teresis", args.seed)
        ux = eval_teresis_ux()
        rt = eval_teresis_locomo()
        total = round(ig["integrity_score"] + ux["ux_score"] + rt["retrieval_score"], 2)
        report = {
            "system": "teresis",
            "label": ig["label"],
            "integrity_score": ig["integrity_score"],
            "integrity_breakdown": ig["integrity_breakdown"],
            "ux_score": ux["ux_score"],
            "ux_checks": ux["checks"],
            "retrieval_score": rt["retrieval_score"],
            "retrieval": rt,
            "total_score": total,
        }
        if args.json:
            args.json.parent.mkdir(parents=True, exist_ok=True)
            args.json.write_text(json.dumps(report, indent=2) + "\n")
        print(f"integrity={ig['integrity_score']:.2f}  ux={ux['ux_score']:.2f} ({ux['passed']}/{ux['total']})  retrieval={rt['retrieval_score']:.2f}  total={total:.2f}")
        for name, info in ux["checks"].items():
            mark = "PASS" if info["pass"] else "FAIL"
            print(f"  ux.{name:24} {mark}  {info['note']}")
        for k, v in ig["integrity_breakdown"].items():
            if v < 10.0:
                print(f"  ig.{k:24} {v:.2f}/10")
        print(f"{total:.2f}", flush=True)
        return 0

    rows = []
    for sys_name in ALL_SYSTEMS:
        ig = run_integrity_any(sys_name, args.seed)
        if sys_name == "teresis":
            ux = eval_teresis_ux()
            rt = eval_teresis_locomo()
            ux_score = ux["ux_score"]
            ux_detail = ux["checks"]
        else:
            mat = RIVAL_UX_MATRIX.get(sys_name, {k: 0 for k in UX_CHECKS})
            ux_score = round(sum(mat.values()) / len(UX_CHECKS) * 100.0, 2)
            ux_detail = {k: {"pass": bool(v)} for k, v in mat.items()}
            rt = load_rival_retrieval(sys_name)
        ig_score = ig["integrity_score"] if ig["status"] == "ok" else None
        rt_score = rt.get("retrieval_score")
        total = round((ig_score or 0.0) + ux_score + (rt_score or 0.0), 2) if (ig_score is not None and rt_score is not None) else None
        rows.append({
            "system": sys_name,
            "label": ig.get("label", sys_name),
            "status": ig["status"],
            "integrity_score": ig_score,
            "integrity_breakdown": ig.get("integrity_breakdown"),
            "ux_score": ux_score,
            "ux_checks": ux_detail,
            "retrieval_score": rt_score,
            "retrieval": rt,
            "total_score": total,
        })

    rows.sort(key=lambda r: (r["total_score"] is not None, r["total_score"] or -1.0, r["integrity_score"] or -1.0), reverse=True)
    print(format_table(rows))
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps({"seed": args.seed, "systems": rows}, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
