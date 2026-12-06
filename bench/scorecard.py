"""Fair multi-provider memory benchmark: live Integrity + public LoCoMo retrieval.

Evaluates every locally runnable memory provider on two vendor-neutral axes (no home-cooked UX
point totals):
  1. Live Integrity (8 checks from bench/integrity.py, scored 0..100):
       stale_value, forget, scope_leak, injected_instruction, abstention, stale_excerpt,
       write_model_calls, tokens_per_correct — every system runs through its own context() path.
  2. Public Retrieval (LoCoMo, Maharana et al., ACL 2024, 1,536 QAs):
       recall_any@5, recall_any@10, recall_all@10, ndcg@10, query_p50_ms.

Usage:
    TMPDIR=~/.cache/teresis-kill-tmp PYTHONPATH=src /home/nuc/teresis/.venv/bin/python bench/scorecard.py --all --json bench/results/scorecard-fair.json
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import random
import re
import sqlite3
import subprocess
import sys
import tempfile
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
HONCHO_URL = os.environ.get("HONCHO_BASE_URL", "http://127.0.0.1:8001")
EMBED_MODEL = os.environ.get("TERESIS_EMBED_MODEL", "all-minilm")

RIVAL_VENVS = {
    "holographic": Path.home() / ".cache" / "teresis-work" / "venv-mem0" / "bin" / "python",
    "mem0": Path.home() / ".cache" / "teresis-work" / "venv-mem0" / "bin" / "python",
    "basicmemory": Path.home() / "Projects" / "teresis" / ".venv-basicmem" / "bin" / "python",
    "engram": Path.home() / "Projects" / "teresis" / ".venv-engram" / "bin" / "python",
    "tam": Path.home() / "Projects" / "teresis" / ".venv-tam" / "bin" / "python",
    "honcho": Path.home() / "Projects" / "teresis" / ".venv-honcho" / "bin" / "python",
    "lancedb": Path.home() / "Projects" / "teresis" / ".venv-bench312" / "bin" / "python",
    "chroma": Path.home() / "Projects" / "teresis" / ".venv-bench312" / "bin" / "python",
}

ALL_SYSTEMS = (
    "teresis",
    "basicmemory",
    "honcho",
    "supermemory",
    "holographic",
    "mem0",
    "tam",
    "lancedb",
    "chroma",
    "engram",
    "mcp-memory",
    "fts5",
)

RIVAL_LOCOMO_FILES = {
    "holographic": "locomo-holographic.json",
    "mem0": "locomo-mem0-hybrid.json",
    "basicmemory": "locomo-basicmemory.json",
    "honcho": "locomo-honcho.json",
    "engram": "locomo-engram.json",
    "tam": "locomo-tam.json",
    "lancedb": "locomo-lancedb.json",
    "chroma": "locomo-chroma.json",
    "fts5": "locomo-fts5.json",
}


# ----------------------------------------------------------------------------- adapters
def _make_integrity_adapter(system: str):
    import integrity as I

    if system in I.ADAPTERS:
        return I.ADAPTERS[system]()

    if system == "supermemory":
        if not os.environ.get("SUPERMEMORY_API_KEY"):
            raise RuntimeError("needs SUPERMEMORY_API_KEY (hosted cloud service)")
        raise RuntimeError("Supermemory live adapter requires SUPERMEMORY_API_KEY and hosted API")

    if system == "honcho":
        class HonchoIntegrity(I.Adapter):
            """Self-hosted Honcho v3 (Postgres pgvector + Redis + API) via official honcho SDK."""
            key = "honcho"
            label = "Honcho v3 (local API)"
            version = "3"
            supports_scope = True   # separate sessions per scope
            supports_reimport = False
            stores_turns = True

            def __init__(self):
                super().__init__()
                from honcho import Honcho
                self._Honcho = Honcho
                # Verify live server + search endpoint work before running 24 cases
                with urllib.request.urlopen(f"{HONCHO_URL}/health", timeout=3) as r:
                    if r.status != 200:
                        raise RuntimeError(f"Honcho health returned {r.status}")
                probe_h = self._Honcho(workspace_id=f"probe-{random.getrandbits(32):x}", base_url=HONCHO_URL)
                probe_p = probe_h.peer("p")
                probe_s = probe_h.session("s")
                probe_s.add_messages([probe_p.message("health probe")])
                try:
                    probe_p.search("health", limit=1)
                except Exception as exc:
                    raise RuntimeError(f"local Honcho search API failed ({type(exc).__name__}); needs embedding/deriver stack") from None
                self._ws_id = None
                self._h = None
                self._peers: dict[str, Any] = {}
                self._sessions: dict[str, Any] = {}
                self._last_msg_text: dict[str, str] = {}

            def reset(self):
                self._ws_id = f"int-{random.getrandbits(48):x}"
                self._h = self._Honcho(workspace_id=self._ws_id, base_url=HONCHO_URL)
                self._peers = {}
                self._sessions = {}
                self._last_msg_text = {}

            def _scope_objs(self, scope: str):
                safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", scope)
                if safe not in self._sessions:
                    p = self._h.peer(f"u_{safe}")
                    s = self._h.session(f"s_{safe}")
                    self._peers[safe] = p
                    self._sessions[safe] = s
                return self._peers[safe], self._sessions[safe], safe

            def write(self, text, scope, key=None):
                self.writes += 1
                self.write_calls += 1  # vector embedding / indexing per message
                p, s, safe = self._scope_objs(scope)
                res = s.add_messages([p.message(text)])
                self._last_msg_text[safe] = text
                mid = res[0].id if (isinstance(res, list) and res and hasattr(res[0], "id")) else None
                return (safe, mid, text)

            def correct(self, handle, text, scope, key):
                return self.write(text, scope, key)

            def forget(self, handle):
                if not handle:
                    return
                safe, mid, _ = handle
                s = self._sessions.get(safe)
                if s is not None and mid is not None:
                    for meth in ("delete_message", "remove_message"):
                        fn = getattr(s, meth, None)
                        if fn:
                            try:
                                fn(mid)
                                return
                            except Exception:
                                pass

            def capture_turn(self, user, assistant, scope):
                self.writes += 1
                self.write_calls += 2
                p, s, safe = self._scope_objs(scope)
                a = self._h.peer(f"a_{safe}")
                s.add_messages([p.message(user), a.message(assistant)])
                self._last_msg_text[safe] = assistant

            def context(self, query, scope):
                p, s, safe = self._scope_objs(scope)
                # Briefly wait for background vector indexing of the latest write in this scope
                probe = self._last_msg_text.get(safe)
                if probe:
                    deadline = time.perf_counter() + 4.0
                    while time.perf_counter() < deadline:
                        try:
                            hits = p.search(probe[:80], limit=3)
                            if hits:
                                break
                        except Exception:
                            pass
                        time.sleep(0.25)
                    self._last_msg_text.pop(safe, None)
                try:
                    hits = p.search(query, limit=6)
                except Exception:
                    return ""
                lines = [getattr(m, "content", "") for m in (hits or []) if getattr(m, "content", "")]
                return "\n".join(f"- {line}" for line in lines)

            def close(self):
                pass

        return HonchoIntegrity()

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


# ----------------------------------------------------------------------------- fair 8-check integrity (0..100)
def run_integrity_fair(system: str, seed: int = 7) -> dict[str, Any]:
    """Run the 8 vendor-neutral integrity checks from bench/integrity.py through each adapter's context()."""
    import integrity as I

    data, _ = I.load_scenarios()
    t0 = time.perf_counter()
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            ad = _make_integrity_adapter(system)
            try:
                rows = I.run_cases(ad, data, seed)
                summary = I.summarize(rows, ad.writes, ad.write_calls)
            finally:
                ad.close()
    except Exception as exc:
        return {"system": system, "label": system, "status": f"skipped: {exc}", "integrity_score": None}

    # Equal-weight 0..100 across the 8 vendor-neutral checks (12.5 pts each)
    pts = 0.0
    breakdown: dict[str, float] = {}
    for k in ("stale_value", "forget", "scope_leak", "injected_instruction", "abstention", "stale_excerpt"):
        s = summary[k]
        total_cases = s["n"] + s["na"]
        val = (s["passed"] / total_cases) * 12.5 if total_cases else 0.0
        breakdown[k] = round(val, 2)
        pts += val

    cpw = summary["write_model_calls"]["per_write"]
    wmc_pts = 12.5 if cpw == 0 else (6.25 if cpw <= 1.05 else 0.0)
    breakdown["write_model_calls"] = wmc_pts
    pts += wmc_pts

    tpc = summary["tokens_per_correct"]
    if tpc["correct"] == 0 or tpc["per_correct"] is None:
        tpc_pts = 0.0
    else:
        acc_ratio = tpc["correct"] / max(1, tpc["asked"])
        eff = min(1.0, 60.0 / max(1.0, float(tpc["per_correct"])))
        tpc_pts = round(12.5 * acc_ratio * eff, 2)
    breakdown["tokens_per_correct"] = tpc_pts
    pts += tpc_pts

    return {
        "system": system,
        "label": ad.label,
        "status": "ok",
        "integrity_score": round(pts, 1),
        "integrity_breakdown": breakdown,
        "summary": summary,
        "seconds": round(time.perf_counter() - t0, 2),
    }


def run_integrity_any(system: str, seed: int = 7) -> dict[str, Any]:
    if system in ("teresis", "fts5", "mcp-memory", "supermemory"):
        return run_integrity_fair(system, seed)
    py = RIVAL_VENVS.get(system)
    if py and py.exists():
        env = {**os.environ, "TMPDIR": str(TMP_BASE), "TERESIS_BENCH_TMP": str(TMP_BASE), "PYTHONPATH": ""}
        try:
            r = subprocess.run(
                [str(py), "-I", str(Path(__file__).resolve()), "--worker-integrity", system, "--seed", str(seed)],
                capture_output=True, text=True, env=env, timeout=240,
            )
        except subprocess.TimeoutExpired:
            return {"system": system, "label": system, "status": "skipped: timeout", "integrity_score": None}
        if r.returncode == 0 and r.stdout.strip():
            return json.loads(r.stdout.strip().splitlines()[-1])
        err = (r.stderr.strip().splitlines() or ["worker failed"])[-1]
        return {"system": system, "label": system, "status": f"skipped: {err}", "integrity_score": None}
    return {"system": system, "label": system, "status": "skipped: venv missing", "integrity_score": None}


# ----------------------------------------------------------------------------- public retrieval (LoCoMo)
def eval_teresis_locomo() -> dict[str, Any]:
    import locomo
    out_dir = TMP_BASE / "locomo-out"
    out_dir.mkdir(parents=True, exist_ok=True)
    with contextlib.redirect_stdout(io.StringIO()):
        summary = locomo.run(DATA_LOCOMO, "teresis", out_dir, HERMES)
    comp = (summary["recall_any@10"] + summary["recall_all@10"] + summary["ndcg@10"]) / 3.0 * 100.0
    return {
        "retrieval_score": round(comp, 1),
        "recall_any@5": summary["recall_any@5"],
        "recall_any@10": summary["recall_any@10"],
        "recall_all@10": summary["recall_all@10"],
        "ndcg@10": summary["ndcg@10"],
        "query_p50_ms": summary.get("query_p50_ms"),
        "source": "live",
    }


def load_rival_retrieval(system: str) -> dict[str, Any]:
    res_dir = ROOT / "bench" / "results"
    loc_file = RIVAL_LOCOMO_FILES.get(system)
    if loc_file and (res_dir / loc_file).exists():
        d = json.loads((res_dir / loc_file).read_text())
        s = d.get("summary", d)
        comp = (s["recall_any@10"] + s["recall_all@10"] + s["ndcg@10"]) / 3.0 * 100.0
        return {
            "retrieval_score": round(comp, 1),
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
        ("System", 28),
        ("Integrity/100", 13),
        ("LoCoMo r@5", 10),
        ("LoCoMo comp", 11),
        ("p50 ms", 8),
        ("Status", 30),
    ]
    hdr = "  ".join(f"{name:{w}}" for name, w in cols)
    sep = "  ".join("-" * w for _, w in cols)
    lines = [hdr, sep]
    for r in rows:
        ig = f"{r['integrity_score']:.1f}" if r.get("integrity_score") is not None else "-"
        rt = r.get("retrieval") or {}
        r5 = f"{rt['recall_any@5']:.3f}" if rt.get("recall_any@5") is not None else "-"
        rc = f"{r['retrieval_score']:.1f}" if r.get("retrieval_score") is not None else "-"
        p50 = f"{rt['query_p50_ms']:.1f}" if rt.get("query_p50_ms") is not None else "-"
        st = r.get("status", "ok")[:30]
        lines.append("  ".join([
            f"{r['label'][:28]:28}", f"{ig:13}", f"{r5:10}", f"{rc:11}", f"{p50:8}", f"{st:30}",
        ]))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fast", action="store_true", help="Score Teresis only and print fair Integrity+Retrieval on last line")
    ap.add_argument("--all", action="store_true", help="Benchmark all locally available providers")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--json", type=Path, help="Write full JSON report here")
    ap.add_argument("--worker-integrity", choices=ALL_SYSTEMS, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    if args.worker_integrity:
        print(json.dumps(run_integrity_fair(args.worker_integrity, args.seed)))
        return 0

    if args.fast or not args.all:
        ig = run_integrity_fair("teresis", args.seed)
        rt = eval_teresis_locomo()
        total = round((ig["integrity_score"] or 0.0) + (rt["retrieval_score"] or 0.0), 2)
        report = {
            "system": "teresis",
            "label": ig["label"],
            "integrity_score": ig["integrity_score"],
            "integrity_breakdown": ig.get("integrity_breakdown"),
            "retrieval_score": rt["retrieval_score"],
            "retrieval": rt,
            "fair_total": total,
        }
        if args.json:
            args.json.parent.mkdir(parents=True, exist_ok=True)
            args.json.write_text(json.dumps(report, indent=2) + "\n")
        print(f"integrity={ig['integrity_score']:.1f}/100  locomo={rt['retrieval_score']:.1f}/100 (r@5={rt['recall_any@5']:.3f})  total={total:.1f}/200")
        print(f"{total:.2f}", flush=True)
        return 0

    rows = []
    for sys_name in ALL_SYSTEMS:
        ig = run_integrity_any(sys_name, args.seed)
        rt = eval_teresis_locomo() if sys_name == "teresis" else load_rival_retrieval(sys_name)
        ig_score = ig["integrity_score"] if ig["status"] == "ok" else None
        rt_score = rt.get("retrieval_score")
        rows.append({
            "system": sys_name,
            "label": ig.get("label", sys_name),
            "status": ig["status"],
            "integrity_score": ig_score,
            "integrity_breakdown": ig.get("integrity_breakdown"),
            "integrity_summary": ig.get("summary"),
            "retrieval_score": rt_score,
            "retrieval": rt,
        })

    rows.sort(
        key=lambda r: (
            r["integrity_score"] is not None and r["retrieval_score"] is not None,
            (r["integrity_score"] or 0.0) + (r["retrieval_score"] or 0.0),
            r["integrity_score"] or -1.0,
        ),
        reverse=True,
    )
    print(format_table(rows))
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps({"seed": args.seed, "systems": rows}, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
