"""Reproducible, non-benchmaxxed large-scale agentic memory benchmark suite.

Evaluates Teresis's native C++ engine against pre-optimization native revisions,
SQLite FTS5 (with durable WAL + synchronous=FULL), and pure-Python Teresis
(MemoryStore) on the same seeded multi-domain agentic corpus (50k to 250k+
memories), with the same durability settings and realistic Zipfian / long-tail
queries, interleaved writes/edits/deletes/scoped recall/keyed-fact history,
cold vs. warm cache timings, multi-agent concurrent readers, and per-process
peak RSS isolation.

Hardware output reports generic machine specs only (no hostnames or usernames).
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes
from dataclasses import dataclass
import hashlib
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import platform
import random
import resource
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

import numpy as np

DIM = 384
NUM_TOPICS = 120
DEFAULT_SEED = 20260419

DOMAIN_VOCAB = {
    "coding": [
        "compiler", "linker", "deadlock", "mutex", "allocator", "profiler", "stacktrace",
        "endpoint", "middleware", "migration", "postgres", "redis", "grpc", "protobuf",
        "container", "kubernetes", "pipeline", "artifact", "regression", "refactor",
        "benchmark", "checksum", "serializer", "snapshot", "checkpoint", "mmap", "pagefault",
        "cacheline", "simd", "avx2", "neon", "vectorize", "threadpool", "backpressure",
        "timeout", "retry", "idempotent", "transaction", "isolation", "sharding", "replica",
        "index", "compaction", "tombstone", "rollback", "canary", "telemetry", "span",
        "latency", "throughput", "p99", "oom", "sanitizer", "asan", "ubsan", "tsan",
        "parser", "lexer", "ast", "bytecode", "jit", "ffi", "pybind", "buffer",
    ],
    "research": [
        "hypothesis", "ablation", "baseline", "variance", "confidence", "quantile",
        "distribution", "zipfian", "longtail", "entropy", "perplexity", "embedding",
        "quantization", "int8", "cosine", "maxsim", "bm25", "retrieval", "recall",
        "precision", "ndcg", "mrr", "reranker", "corpus", "benchmark", "locomo", "ruler",
        "context", "horizon", "episodic", "semantic", "provenance", "contradiction",
        "staleness", "revision", "derivation", "causal", "graph", "traversal", "hop",
        "centroid", "cluster", "manifold", "gradient", "convergence", "overfitting",
        "generalization", "holdout", "validation", "seed", "reproducibility", "protocol",
        "throughput", "memory", "footprint", "scaling", "saturation", "contention",
        "amortized", "heuristic", "threshold", "tradeoff", "empirical", "evidence",
    ],
    "assistant": [
        "schedule", "meeting", "deadline", "milestone", "onboarding", "runbook", "incident",
        "postmortem", "escalation", "oncall", "handover", "checklist", "preference",
        "timezone", "budget", "approval", "vendor", "invoice", "contract", "renewal",
        "compliance", "audit", "rotation", "credential", "policy", "quota", "region",
        "cluster", "deployment", "maintenance", "window", "rollback", "notification",
        "digest", "summary", "followup", "action", "owner", "reviewer", "stakeholder",
        "roadmap", "priority", "blocker", "dependency", "estimate", "capacity", "forecast",
        "quarterly", "retrospective", "template", "workflow", "automation", "trigger",
        "webhook", "alert", "dashboard", "slo", "sla", "uptime", "recovery", "backup",
    ],
}

FILLER_WORDS = [
    "the", "of", "in", "to", "for", "with", "on", "at", "from", "by", "about", "as",
    "into", "after", "before", "during", "under", "across", "within", "between",
    "observed", "confirmed", "updated", "verified", "recorded", "reported", "measured",
    "resolved", "investigated", "triggered", "scheduled", "completed", "pending",
    "session", "agent", "memory", "service", "module", "worker", "config", "state",
]


def generic_hardware_info(work_dir: Path) -> dict[str, Any]:
    """Collect generic hardware & OS specs without exposing hostnames or user paths."""
    cpu_model = platform.processor() or "unknown"
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        for line in cpuinfo.read_text(errors="ignore").splitlines():
            if line.lower().startswith("model name"):
                cpu_model = line.split(":", 1)[1].strip()
                break
    ram_gib = None
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        for line in meminfo.read_text(errors="ignore").splitlines():
            if line.startswith("MemTotal:"):
                ram_gib = round(int(line.split()[1]) / (1024 * 1024), 1)
                break
    fs_type = "unknown"
    try:
        out = subprocess.check_output(["stat", "-f", "-c", "%T", str(work_dir)], text=True).strip()
        if out:
            fs_type = out
    except Exception:
        pass
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1)
    rel_parts = platform.release().split("-")[0].split(".")
    os_ver = ".".join(rel_parts[:2]) if rel_parts else ""
    return {
        "arch": platform.machine(),
        "cpu_model": cpu_model,
        "logical_cpus": cpus,
        "ram_gib": ram_gib,
        "os": f"{platform.system()} {os_ver}".strip(),
        "filesystem": fs_type,
        "python": platform.python_version(),
    }


def evict_page_cache(paths: list[Path]) -> bool:
    """Drop OS file page cache for regular files via posix_fadvise(DONTNEED)."""
    if not hasattr(os, "posix_fadvise") or not hasattr(os, "POSIX_FADV_DONTNEED"):
        return False
    ok = True
    for p in paths:
        if not p.exists() or not p.is_file():
            continue
        fd = os.open(str(p), os.O_RDONLY)
        try:
            os.fsync(fd)
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        except OSError:
            ok = False
        finally:
            os.close(fd)
    return ok


def pcts(values_ms: list[float]) -> dict[str, float]:
    if not values_ms:
        return {"count": 0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0, "mean_ms": 0.0}
    s = sorted(values_ms)
    n = len(s)
    return {
        "count": n,
        "p50_ms": round(s[min(n - 1, int(0.50 * (n - 1)))], 4),
        "p95_ms": round(s[min(n - 1, int(0.95 * (n - 1)))], 4),
        "p99_ms": round(s[min(n - 1, int(0.99 * (n - 1)))], 4),
        "mean_ms": round(sum(s) / n, 4),
    }


def peak_rss_mib() -> float:
    # Prefer /proc/self/status VmHWM on Linux because ru_maxrss can inherit the parent's HWM across fork+exec.
    status = Path("/proc/self/status")
    if status.exists():
        for line in status.read_text().splitlines():
            if line.startswith("VmHWM:"):
                return round(int(line.split()[1]) / 1024.0, 2)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # Linux reports KiB, macOS reports bytes.
    if sys.platform == "darwin":
        return round(rss / (1024.0 * 1024.0), 2)
    return round(rss / 1024.0, 2)


def _build_zipf_vocab(rng: random.Random) -> tuple[list[str], list[float]]:
    base = []
    for dom in ("coding", "research", "assistant"):
        base.extend(DOMAIN_VOCAB[dom])
    seen = set()
    vocab = []
    for w in base + FILLER_WORDS:
        if w not in seen:
            seen.add(w)
            vocab.append(w)
    # Expand to 4,000 realistic technical/domain tokens with power-law frequencies.
    prefixes = ("svc", "mod", "cfg", "err", "exp", "run", "task", "doc", "node", "metric")
    for i in range(4000 - len(vocab)):
        vocab.append(f"{prefixes[i % len(prefixes)]}{i:04d}")
    weights = [1.0 / ((r + 2.7) ** 1.05) for r in range(len(vocab))]
    total = sum(weights)
    cdf = []
    acc = 0.0
    for w in weights:
        acc += w / total
        cdf.append(acc)
    cdf[-1] = 1.0
    return vocab, cdf


def _sample_zipf(cdf: list[float], rng: random.Random) -> int:
    u = rng.random()
    lo, hi = 0, len(cdf) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if cdf[mid] < u:
            lo = mid + 1
        else:
            hi = mid
    return lo


def ensure_fixture(fixture_dir: Path, n: int, seed: int) -> Path:
    """Create or reuse a deterministic seeded corpus + 384d embeddings + query workload."""
    out = fixture_dir / f"agentic_n{n}_s{seed}"
    meta_file = out / "meta.json"
    if meta_file.exists():
        return out
    out.mkdir(parents=True, exist_ok=True)
    tmp_meta = out / "meta.json.tmp"

    rng = random.Random(seed)
    np_rng = np.random.default_rng(seed)

    vocab, cdf = _build_zipf_vocab(rng)
    domains = ("coding", "research", "assistant")
    domain_probs = (0.40, 0.35, 0.25)

    # 120 unit-normalized topic centroids in R^384
    centroids = np_rng.standard_normal((NUM_TOPICS, DIM), dtype=np.float32)
    centroids /= np.maximum(np.linalg.norm(centroids, axis=1, keepdims=True), 1e-6)

    # Topic-specific vocabulary slices (6 words per topic)
    topic_words: list[list[str]] = []
    for t in range(NUM_TOPICS):
        dom = domains[0] if t < 48 else (domains[1] if t < 90 else domains[2])
        pool = DOMAIN_VOCAB[dom]
        topic_words.append([pool[(t * 5 + j * 7) % len(pool)] for j in range(6)])

    num_keys = max(250, n // 15)
    num_sessions = max(100, n // 25)
    num_interleaved = 1500
    total_vecs = n + num_interleaved + 300  # corpus + interleaved writes + 300 queries

    # Generate all 384d clustered float32 vectors in batches and write flat binary file.
    vec_path = out / "vectors.f32"
    topics_all = np_rng.integers(0, NUM_TOPICS, size=total_vecs, dtype=np.int32)
    # Use skewed topic popularity (Zipf-like mixture: 50% hot topics, 50% uniform)
    hot_mask = np_rng.random(total_vecs) < 0.50
    topics_all[hot_mask] = np_rng.integers(0, 20, size=int(hot_mask.sum()), dtype=np.int32)

    with vec_path.open("wb") as vf:
        batch = 8192
        for start in range(0, total_vecs, batch):
            end = min(total_vecs, start + batch)
            k = end - start
            c = centroids[topics_all[start:end]]
            noise = np_rng.standard_normal((k, DIM), dtype=np.float32)
            v = 0.72 * c + 0.28 * noise
            v /= np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-6)
            vf.write(np.ascontiguousarray(v, dtype=np.float32).tobytes())

    # Generate corpus records JSONL: [content, key, session, derive_src, domain_idx]
    records_path = out / "records.jsonl"
    active_key_id: dict[str, int] = {}
    needle_targets: list[tuple[int, str, str, int]] = []  # (1-based id, needle_tok, topic_word, topic)
    retracted_keys: set[str] = set()

    with records_path.open("w", encoding="utf-8") as rf:
        for idx in range(n):
            rec_id = idx + 1
            topic = int(topics_all[idx])
            dom = domains[0] if topic < 48 else (domains[1] if topic < 90 else domains[2])
            tw = topic_words[topic]

            # Realistic heavy-tailed document length mixture (including >512-word docs!)
            r_len = rng.random()
            if r_len < 0.60:
                n_words = rng.randint(18, 60)
            elif r_len < 0.90:
                n_words = rng.randint(65, 160)
            elif r_len < 0.985:
                n_words = rng.randint(180, 380)
            else:
                n_words = rng.randint(520, 580)

            words = [dom, f"topic{topic:03d}", tw[0], tw[1], tw[2]]
            needle = ""
            # Inject ~250 unique long-tail needles spread across the entire corpus (not overwritten)
            if idx % max(1, n // 250) == (n // 500) and len(needle_targets) < 220:
                needle = f"needle{rec_id:07x}"
                words.append(needle)
            elif rng.random() < 0.15:
                words.append(f"ticket{rng.randint(1, n // 4):06d}")

            rem = max(4, n_words - len(words))
            for _ in range(rem):
                u = rng.random()
                if u < 0.28:
                    words.append(tw[rng.randrange(len(tw))])
                else:
                    words.append(vocab[_sample_zipf(cdf, rng)])

            key = ""
            if not needle and rng.random() < 0.18:
                kid = rng.randrange(num_keys)
                key = f"{dom}.fact.{kid}"
                # 15% of updates to an existing key are explicit retractions / tombstones
                if key in active_key_id and rng.random() < 0.15:
                    words = [dom, "retracted", "obsolete", key.replace(".", " "), tw[0], "superseded"]
                    retracted_keys.add(key)
                active_key_id[key] = rec_id

            session = ""
            if rng.random() < 0.65:
                sid = rng.randrange(num_sessions)
                session = f"{dom}-sess-{sid:05d}"

            derive_src = 0
            if not needle and rec_id > 50 and rng.random() < 0.10:
                derive_src = rng.randint(max(1, rec_id - 2000), rec_id - 1)

            content = " ".join(words)
            if needle:
                needle_targets.append((rec_id, needle, tw[0], topic))

            rf.write(json.dumps([content, key, session, derive_src], separators=(",", ":")) + "\n")

    # Build 300 realistic queries across 3 buckets:
    # 100 head/skewed, 100 body/multi-term, 100 long-tail/needle (with ground-truth target_id)
    queries = []
    q_vec_base = n + num_interleaved

    # Re-open vectors to place exact perturbed target vectors for needle queries
    vecs_mm = np.memmap(vec_path, dtype=np.float32, mode="r+", shape=(total_vecs, DIM))

    for qi in range(100):
        # Head/skewed query: popular topics & common domain terms
        t = qi % 20
        tw = topic_words[t]
        qtext = f"{tw[0]} {tw[1]} {vocab[qi % 15]}"
        qvec = 0.85 * centroids[t] + 0.15 * np_rng.standard_normal(DIM).astype(np.float32)
        qvec /= max(float(np.linalg.norm(qvec)), 1e-6)
        vecs_mm[q_vec_base + qi] = qvec
        queries.append({"bucket": "head", "text": qtext, "vec_idx": q_vec_base + qi, "target_id": 0})

    for qi in range(100):
        # Body/multi-term agentic question
        t = (qi * 3 + 7) % NUM_TOPICS
        tw = topic_words[t]
        dom = domains[0] if t < 48 else (domains[1] if t < 90 else domains[2])
        qtext = f"what caused {tw[0]} {tw[1]} {tw[2]} in {dom} {tw[3]}"
        qvec = 0.80 * centroids[t] + 0.20 * np_rng.standard_normal(DIM).astype(np.float32)
        qvec /= max(float(np.linalg.norm(qvec)), 1e-6)
        vecs_mm[q_vec_base + 100 + qi] = qvec
        queries.append({"bucket": "body", "text": qtext, "vec_idx": q_vec_base + 100 + qi, "target_id": 0})

    rng.shuffle(needle_targets)
    selected_needles = needle_targets[:100]
    for qi, (tid, needle, tw0, topic) in enumerate(selected_needles):
        qtext = f"{needle} {tw0}"
        target_vec = np.array(vecs_mm[tid - 1], dtype=np.float32)
        qvec = 0.94 * target_vec + 0.06 * np_rng.standard_normal(DIM).astype(np.float32)
        qvec /= max(float(np.linalg.norm(qvec)), 1e-6)
        vecs_mm[q_vec_base + 200 + qi] = qvec
        queries.append({"bucket": "tail", "text": qtext, "vec_idx": q_vec_base + 200 + qi, "target_id": tid})

    vecs_mm.flush()
    del vecs_mm

    # Build 1,500 interleaved agentic operations (realistic read/write/edit/delete/scoped-recall mix)
    # Mix: 25% lexical, 20% hybrid, 15% dense, 15% keyed lookup+get, 10% session context,
    #      15% mutations (new episode, keyed-fact edit/revision, soft-delete retraction, derived node)
    all_keys = sorted(active_key_id.keys())
    interleaved = []
    mut_vec_cursor = n
    for oi in range(num_interleaved):
        u = rng.random()
        if u < 0.25:
            q = queries[oi % len(queries)]
            interleaved.append({"op": "lexical", "q_idx": oi % len(queries), "stale": (oi % 5 == 0)})
        elif u < 0.45:
            interleaved.append({"op": "hybrid", "q_idx": (oi * 7) % len(queries), "stale": (oi % 5 == 0)})
        elif u < 0.60:
            interleaved.append({"op": "dense", "q_idx": (oi * 11) % len(queries), "stale": False})
        elif u < 0.75:
            k = all_keys[rng.randrange(len(all_keys))]
            interleaved.append({"op": "lookup_get", "key": k})
        elif u < 0.85:
            sid = rng.randrange(num_sessions)
            dom = domains[sid % 3]
            interleaved.append({"op": "context", "session": f"{dom}-sess-{sid:05d}", "text": "follow up status check"})
        else:
            # Mutation: edit/revise key, soft-delete key, new derived episode, or plain episode
            mtype = rng.random()
            t = int(topics_all[mut_vec_cursor])
            tw = topic_words[t]
            dom = domains[0] if t < 48 else (domains[1] if t < 90 else domains[2])
            sess = f"{dom}-sess-{rng.randrange(num_sessions):05d}"
            if mtype < 0.45:
                k = all_keys[rng.randrange(len(all_keys))]
                content = f"{dom} revised update {tw[0]} {tw[1]} {tw[2]} iteration {oi}"
                interleaved.append({"op": "write_edit", "content": content, "key": k, "session": sess,
                                    "vec_idx": mut_vec_cursor, "derive_src": 0})
            elif mtype < 0.65:
                k = all_keys[rng.randrange(len(all_keys))]
                content = f"{dom} deleted retracted obsolete {k.replace('.', ' ')} tombstone {oi}"
                interleaved.append({"op": "write_delete", "content": content, "key": k, "session": sess,
                                    "vec_idx": mut_vec_cursor, "derive_src": 0})
            elif mtype < 0.85:
                src = rng.randint(1, n)
                content = f"{dom} derived conclusion from evidence {tw[0]} {tw[1]} step {oi}"
                interleaved.append({"op": "write_derive", "content": content, "key": "", "session": sess,
                                    "vec_idx": mut_vec_cursor, "derive_src": src})
            else:
                content = f"{dom} new observation {tw[0]} {tw[1]} {tw[2]} {tw[3]} entry {oi}"
                interleaved.append({"op": "write_new", "content": content, "key": "", "session": sess,
                                    "vec_idx": mut_vec_cursor, "derive_src": 0})
            mut_vec_cursor += 1

    workload_path = out / "workload.json"
    workload_path.write_text(json.dumps({
        "queries": queries,
        "interleaved": interleaved,
        "sample_keys": all_keys[:200],
        "num_sessions": num_sessions,
    }, separators=(",", ":")))

    meta = {
        "n": n,
        "dim": DIM,
        "seed": seed,
        "total_vecs": total_vecs,
        "num_keys": len(all_keys),
        "num_sessions": num_sessions,
        "num_queries": len(queries),
        "num_interleaved": len(interleaved),
    }
    tmp_meta.write_text(json.dumps(meta, indent=2))
    tmp_meta.replace(meta_file)
    return out


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------

def _load_native_module(alt_module_dir: str | None):
    if alt_module_dir:
        sys.path.insert(0, alt_module_dir)
        import importlib
        import importlib.util
        so_files = list(Path(alt_module_dir).glob("_mmap_native*.so"))
        if not so_files:
            raise RuntimeError(f"no _mmap_native*.so found in {alt_module_dir}")
        spec = importlib.util.spec_from_file_location("_mmap_native", so_files[0])
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        return mod
    from teresis import _mmap_native
    return _mmap_native


def _copy_and_sync(src: Path, dst: Path) -> None:
    shutil.copyfile(src, dst)
    fd = os.open(str(dst), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    dfd = os.open(str(dst.parent), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def _measure_reader_rss_mib(alt_module_dir: str | None, store_path: Path, queries: list[dict], vecs_path: Path,
                            total_vecs: int, use_list_vectors: bool) -> float:
    """Measure peak RSS in a clean reopened reader process (no ingest allocation residue)."""
    code = (
        "import json, resource, sys, numpy as np\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, str(Path(sys.argv[1]) / 'bench'))\n"
        "import agentic_suite as m\n"
        "mod = m._load_native_module(sys.argv[2] or None)\n"
        "vecs = np.memmap(sys.argv[4], dtype=np.float32, mode='r', shape=(int(sys.argv[5]), m.DIM))\n"
        "qs = json.loads(sys.argv[6])\n"
        "use_list = sys.argv[7] == '1'\n"
        "try:\n"
        "    eng = mod.Engine(sys.argv[3], read_only=True)\n"
        "except TypeError:\n"
        "    eng = mod.Engine(sys.argv[3])\n"
        "sz = len(eng)\n"
        "for i, q in enumerate(qs[:30]):\n"
        "    qv = [vecs[q['vec_idx']].tolist()] if use_list else vecs[q['vec_idx']:q['vec_idx']+1]\n"
        "    eng.hybrid(q['text'], [], 10, include_stale=False)\n"
        "    if i < 10:\n"
        "        eng.hybrid(q['text'], qv, 10, include_stale=False)\n"
        "    eng.get(1 + (i * 997) % sz)\n"
        "print(m.peak_rss_mib())\n"
    )
    repo_root = str(Path(__file__).resolve().parent.parent)
    out = subprocess.check_output(
        [sys.executable, "-c", code, repo_root, alt_module_dir or "", str(store_path),
         str(vecs_path), str(total_vecs), json.dumps(queries[:30]), "1" if use_list_vectors else "0"],
        text=True,
    )
    return float(out.strip().splitlines()[-1])


def _measure_sqlite_reader_rss_mib(db_path: Path, queries: list[dict], vecs_path: Path, total_vecs: int, n: int) -> float:
    """Measure peak RSS in a clean reopened SQLite reader process (with BLAS float32 dense matrix)."""
    code = (
        "import json, sys, numpy as np\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, str(Path(sys.argv[1]) / 'bench'))\n"
        "import agentic_suite as m\n"
        "conn = m._sqlite_connect(Path(sys.argv[2]), read_only=True)\n"
        "vecs = np.memmap(sys.argv[3], dtype=np.float32, mode='r', shape=(int(sys.argv[4]), m.DIM))\n"
        "n = int(sys.argv[5])\n"
        "qs = json.loads(sys.argv[6])\n"
        "rows = conn.execute('SELECT id, vec FROM memories WHERE superseded_by = 0 ORDER BY id').fetchall()\n"
        "doc_vecs = np.empty((len(rows), m.DIM), dtype=np.float32)\n"
        "for idx, (_, blob) in enumerate(rows):\n"
        "    v = np.frombuffer(blob, dtype=np.int8).astype(np.float32)\n"
        "    vn = float(np.linalg.norm(v))\n"
        "    doc_vecs[idx] = (v / vn) if vn > 0 else 0.0\n"
        "for i, q in enumerate(qs[:30]):\n"
        "    conn.execute(\n"
        "        'SELECT m.id, bm25(memories_fts) AS sc FROM memories_fts JOIN memories m ON m.id = memories_fts.rowid '\n"
        "        'WHERE memories_fts MATCH ? AND m.superseded_by = 0 ORDER BY sc LIMIT 10',\n"
        "        (m._fts5_query(q['text']),),\n"
        "    ).fetchall()\n"
        "    if i < 10:\n"
        "        _ = doc_vecs @ vecs[q['vec_idx']]\n"
        "    conn.execute('SELECT id, content FROM memories WHERE id = ?', (1 + (i * 997) % n,)).fetchone()\n"
        "conn.close()\n"
        "print(m.peak_rss_mib())\n"
    )
    repo_root = str(Path(__file__).resolve().parent.parent)
    out = subprocess.check_output(
        [sys.executable, "-c", code, repo_root, str(db_path), str(vecs_path), str(total_vecs), str(n), json.dumps(queries[:30])],
        text=True,
    )
    return float(out.strip().splitlines()[-1])


def _mp_reader_worker(alt_module_dir: str | None, store_path: str, ready_q, stop_ev, out_q, queries_subset):
    mod = _load_native_module(alt_module_dir)
    try:
        try:
            eng = mod.Engine(store_path, read_only=True)
        except TypeError:
            # Pre-PR#136 origin/main had no read_only kwarg (exclusive lock!).
            eng = mod.Engine(store_path)
    except Exception as exc:
        ready_q.put(("denied", str(exc)))
        out_q.put({"admitted": False, "error": str(exc), "ops": 0})
        return
    ready_q.put(("ok", None))
    ops = 0
    lat_ms = []
    n_q = len(queries_subset)
    t0 = time.perf_counter()
    while not stop_ev.is_set():
        q = queries_subset[ops % n_q]
        s = time.perf_counter()
        if ops % 4 == 0:
            eng.hybrid(q["text"], [], 10, include_stale=False)
        else:
            sz = len(eng)
            eng.get(1 + (ops % sz))
        lat_ms.append((time.perf_counter() - s) * 1000.0)
        ops += 1
    dt = time.perf_counter() - t0
    out_q.put({"admitted": True, "ops": ops, "elapsed_s": dt, "p50_ms": pcts(lat_ms)["p50_ms"],
               "p99_ms": pcts(lat_ms)["p99_ms"]})


def run_native_backend(
    backend_name: str,
    fixture_dir: Path,
    work_dir: Path,
    seed_dir: Path | None,
    alt_module_dir: str | None,
    use_list_vectors: bool,
    run_cold: bool,
) -> dict[str, Any]:
    mod = _load_native_module(alt_module_dir)
    meta = json.loads((fixture_dir / "meta.json").read_text())
    n = meta["n"]
    total_vecs = meta["total_vecs"]
    workload = json.loads((fixture_dir / "workload.json").read_text())
    queries = workload["queries"]
    interleaved = workload["interleaved"]
    sample_keys = workload["sample_keys"]

    vecs = np.memmap(fixture_dir / "vectors.f32", dtype=np.float32, mode="r", shape=(total_vecs, DIM))
    store_path = work_dir / f"{backend_name}_{n}.teresis"
    build_path = (seed_dir / f"{backend_name}_{n}.teresis") if seed_dir else store_path
    for base_p in (store_path, build_path):
        for suffix in ("", ".lock", ".pending", ".recovery"):
            p = Path(str(base_p) + suffix)
            if p.exists():
                p.unlink()

    def fmt_vec(idx: int):
        if use_list_vectors:
            return [vecs[idx].tolist()]
        return vecs[idx:idx + 1]

    # 1. Durable ingest
    t0 = time.perf_counter()
    eng = mod.Engine(str(build_path))
    with (fixture_dir / "records.jsonl").open("r", encoding="utf-8") as rf:
        for i, line in enumerate(rf):
            content, key, session, derive_src = json.loads(line)
            ev = [mod.Evidence(derive_src, mod.Relation.DERIVES)] if derive_src else []
            eng.add(content, fmt_vec(i), key=key, replaces=0, evidence=ev, session=session, infer=False)
    ingest_ms = (time.perf_counter() - t0) * 1000.0

    # 2. Checkpoint
    t0 = time.perf_counter()
    eng.checkpoint()
    checkpoint_ms = (time.perf_counter() - t0) * 1000.0
    del eng

    if seed_dir:
        _copy_and_sync(build_path, store_path)
        for suffix in ("", ".lock", ".pending", ".recovery"):
            p = Path(str(build_path) + suffix)
            if p.exists():
                p.unlink()

    disk_mib = round(store_path.stat().st_size / (1024.0 * 1024.0), 2)

    # 3. Cold-cache open & first recalls (if on disk filesystem)
    cold_stats: dict[str, Any] = {}
    if run_cold:
        evicted = evict_page_cache([store_path])
        t0 = time.perf_counter()
        c_eng = mod.Engine(str(store_path))
        cold_open_ms = (time.perf_counter() - t0) * 1000.0
        t0 = time.perf_counter()
        c_eng.hybrid(queries[0]["text"], [], 10, include_stale=False)
        cold_lex_ms = (time.perf_counter() - t0) * 1000.0
        t0 = time.perf_counter()
        c_eng.hybrid(queries[100]["text"], fmt_vec(queries[100]["vec_idx"]), 10, include_stale=False)
        cold_hyb_ms = (time.perf_counter() - t0) * 1000.0
        del c_eng
        cold_stats = {
            "fadvise_evicted": evicted,
            "cold_open_ms": round(cold_open_ms, 3),
            "cold_first_lexical_ms": round(cold_lex_ms, 3),
            "cold_first_hybrid_ms": round(cold_hyb_ms, 3),
        }

    # 4. Warm open (median of 5)
    warm_opens = []
    for _ in range(5):
        t0 = time.perf_counter()
        e_tmp = mod.Engine(str(store_path))
        warm_opens.append((time.perf_counter() - t0) * 1000.0)
        del e_tmp

    eng = mod.Engine(str(store_path))

    # Warm up 10 queries before steady-state measurements
    for q in queries[:10]:
        eng.hybrid(q["text"], fmt_vec(q["vec_idx"]), 10, include_stale=False)

    # 5. Steady-state recall by bucket (head / body / tail) + needle Recall@10 verification
    lex_by_bucket = {"head": [], "body": [], "tail": []}
    dense_ms = []
    hybrid_by_bucket = {"head": [], "body": [], "tail": []}
    needle_lex_hits = 0
    needle_hyb_hits = 0
    needle_total = 0

    for q in queries:
        b = q["bucket"]
        t0 = time.perf_counter()
        lhits = eng.hybrid(q["text"], [], 10, include_stale=False)
        lex_by_bucket[b].append((time.perf_counter() - t0) * 1000.0)

        qv = fmt_vec(q["vec_idx"])
        t0 = time.perf_counter()
        eng.search(qv, 10, include_stale=False)
        dense_ms.append((time.perf_counter() - t0) * 1000.0)

        t0 = time.perf_counter()
        hhits = eng.hybrid(q["text"], qv, 10, include_stale=False)
        hybrid_by_bucket[b].append((time.perf_counter() - t0) * 1000.0)

        if q["target_id"]:
            needle_total += 1
            if any(h.id == q["target_id"] for h in lhits):
                needle_lex_hits += 1
            if any(h.id == q["target_id"] for h in hhits):
                needle_hyb_hits += 1

    # Point reads, keyed lookups, session context
    get_ms, lookup_ms, ctx_ms = [], [], []
    for i in range(500):
        rid = 1 + ((i * 997) % n)
        t0 = time.perf_counter()
        eng.get(rid)
        get_ms.append((time.perf_counter() - t0) * 1000.0)
    for k in sample_keys:
        t0 = time.perf_counter()
        eng.lookup(k)
        lookup_ms.append((time.perf_counter() - t0) * 1000.0)
    for i in range(200):
        dom = ("coding", "research", "assistant")[i % 3]
        sess = f"{dom}-sess-{i % meta['num_sessions']:05d}"
        t0 = time.perf_counter()
        eng.context("follow up note", sess)
        ctx_ms.append((time.perf_counter() - t0) * 1000.0)

    # 6. Interleaved realistic agentic workload (reads + writes + edits + deletes + scoped recall)
    inter_lat: dict[str, list[float]] = {
        "lexical": [], "hybrid": [], "dense": [], "lookup_get": [], "context": [], "mutations": []
    }
    t_inter0 = time.perf_counter()
    for step in interleaved:
        op = step["op"]
        t0 = time.perf_counter()
        if op == "lexical":
            q = queries[step["q_idx"]]
            eng.hybrid(q["text"], [], 10, include_stale=step["stale"])
            inter_lat["lexical"].append((time.perf_counter() - t0) * 1000.0)
        elif op == "hybrid":
            q = queries[step["q_idx"]]
            eng.hybrid(q["text"], fmt_vec(q["vec_idx"]), 10, include_stale=step["stale"])
            inter_lat["hybrid"].append((time.perf_counter() - t0) * 1000.0)
        elif op == "dense":
            q = queries[step["q_idx"]]
            eng.search(fmt_vec(q["vec_idx"]), 10, include_stale=step["stale"])
            inter_lat["dense"].append((time.perf_counter() - t0) * 1000.0)
        elif op == "lookup_get":
            hid = eng.lookup(step["key"])
            if hid:
                eng.get(hid)
            inter_lat["lookup_get"].append((time.perf_counter() - t0) * 1000.0)
        elif op == "context":
            eng.context(step["text"], step["session"])
            inter_lat["context"].append((time.perf_counter() - t0) * 1000.0)
        else:
            ev = [mod.Evidence(step["derive_src"], mod.Relation.DERIVES)] if step["derive_src"] else []
            eng.add(step["content"], fmt_vec(step["vec_idx"]), key=step["key"], replaces=0,
                    evidence=ev, session=step["session"], infer=False)
            inter_lat["mutations"].append((time.perf_counter() - t0) * 1000.0)
    inter_total_s = time.perf_counter() - t_inter0

    # 7. Multi-agent concurrent scaling (shared handle, 1/2/4/8 threads)
    mt_batch = {}
    mt_lexical = {}
    mt_point = {}
    for n_threads in (1, 2, 4, 8):
        ops_per_t = 80
        barrier = threading.Barrier(n_threads)
        def lex_worker(tid: int):
            barrier.wait()
            for i in range(ops_per_t):
                q = queries[(tid * 37 + i) % len(queries)]
                eng.hybrid(q["text"], [], 10, include_stale=False)
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=n_threads) as ex:
            futs = [ex.submit(lex_worker, t) for t in range(n_threads)]
            for f in futs:
                f.result()
        dt = time.perf_counter() - t0
        mt_lexical[str(n_threads)] = round((n_threads * ops_per_t) / dt, 1)

        pt_ops = 5000
        barrier2 = threading.Barrier(n_threads)
        def pt_worker(tid: int):
            barrier2.wait()
            sz = len(eng)
            for i in range(pt_ops):
                eng.get(1 + ((tid * 1009 + i * 17) % sz))
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=n_threads) as ex:
            futs = [ex.submit(pt_worker, t) for t in range(n_threads)]
            for f in futs:
                f.result()
        dt = time.perf_counter() - t0
        mt_point[str(n_threads)] = round((n_threads * pt_ops) / dt, 1)

        # Same IDs as point reads, grouped like a top-10 result hydration.
        if hasattr(eng, "get_many"):
            batch_start = threading.Barrier(n_threads)

            def batch_worker(tid: int):
                batch_start.wait()
                sz = len(eng)
                for start in range(0, pt_ops, 10):
                    ids = [1 + ((tid * 1009 + i * 17) % sz)
                           for i in range(start, min(start + 10, pt_ops))]
                    eng.get_many(ids)

            t0 = time.perf_counter()
            with ThreadPoolExecutor(max_workers=n_threads) as ex:
                list(ex.map(batch_worker, range(n_threads)))
            dt = time.perf_counter() - t0
            mt_batch[str(n_threads)] = round((n_threads * pt_ops) / dt, 1)

    # 8. Multi-process: 4 concurrent reader processes + 1 active writer doing writes & checkpoint
    ctx = mp.get_context("spawn")
    ready_q, out_q = ctx.Queue(), ctx.Queue()
    stop_ev = ctx.Event()
    q_sub = [{"text": q["text"]} for q in queries[:60]]
    procs = [ctx.Process(target=_mp_reader_worker, args=(alt_module_dir, str(store_path), ready_q, stop_ev, out_q, q_sub))
             for _ in range(4)]
    for p in procs:
        p.start()
    admitted = 0
    for _ in procs:
        status, _ = ready_q.get(timeout=30)
        if status == "ok":
            admitted += 1
    # Writer performs 40 interleaved durable writes + 1 checkpoint while readers run
    t_mp0 = time.perf_counter()
    for wi in range(40):
        eng.add(f"concurrent mp writer turn {wi} checkpoint test", fmt_vec(wi), key="mp.live", session="mp-sess")
        if wi == 19:
            eng.checkpoint()
    stop_ev.set()
    mp_results = [out_q.get(timeout=30) for _ in procs]
    for p in procs:
        p.join(10)
    mp_elapsed = time.perf_counter() - t_mp0
    mp_ops = sum(r["ops"] for r in mp_results if r["admitted"])

    del eng
    reader_rss = _measure_reader_rss_mib(
        alt_module_dir, store_path, queries, fixture_dir / "vectors.f32", total_vecs, use_list_vectors
    )
    # Clean up store files
    for suffix in ("", ".lock", ".pending", ".recovery"):
        p = Path(str(store_path) + suffix)
        if p.exists():
            p.unlink()

    all_lex = lex_by_bucket["head"] + lex_by_bucket["body"] + lex_by_bucket["tail"]
    all_hyb = hybrid_by_bucket["head"] + hybrid_by_bucket["body"] + hybrid_by_bucket["tail"]
    return {
        "backend": backend_name,
        "n": n,
        "ingest_ms": round(ingest_ms, 2),
        "ingest_rec_per_s": round(n / (ingest_ms / 1000.0), 1),
        "checkpoint_ms": round(checkpoint_ms, 2),
        "disk_mib": disk_mib,
        "cold": cold_stats,
        "warm_open_p50_ms": pcts(warm_opens)["p50_ms"],
        "steady": {
            "lexical_all": pcts(all_lex),
            "lexical_head": pcts(lex_by_bucket["head"]),
            "lexical_body": pcts(lex_by_bucket["body"]),
            "lexical_tail": pcts(lex_by_bucket["tail"]),
            "dense_384d": pcts(dense_ms),
            "hybrid_all": pcts(all_hyb),
            "hybrid_head": pcts(hybrid_by_bucket["head"]),
            "hybrid_body": pcts(hybrid_by_bucket["body"]),
            "hybrid_tail": pcts(hybrid_by_bucket["tail"]),
            "get": pcts(get_ms),
            "lookup": pcts(lookup_ms),
            "context": pcts(ctx_ms),
        },
        "needle_recall_at_10": {
            "lexical": f"{needle_lex_hits}/{needle_total}",
            "hybrid": f"{needle_hyb_hits}/{needle_total}",
        },
        "interleaved_1500": {
            "total_ops_per_s": round(len(interleaved) / inter_total_s, 1),
            **{k: pcts(v) for k, v in inter_lat.items()},
        },
        "mt_shared_handle_lexical_qps": mt_lexical,
        "mt_shared_handle_point_ops_s": mt_point,
        "mt_shared_handle_batch10_nodes_s": mt_batch,
        "mp_4readers_1writer": {
            "readers_admitted": f"{admitted}/4",
            "reader_ops": mp_ops,
            "reader_qps": round(mp_ops / max(mp_elapsed, 1e-6), 1),
        },
        "peak_rss_mib": peak_rss_mib(),
        "reader_peak_rss_mib": reader_rss,
    }


def _sqlite_connect(db_path: Path, read_only: bool = False) -> sqlite3.Connection:
    if read_only:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30.0)
    else:
        conn = sqlite3.connect(str(db_path), timeout=30.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA temp_store=MEMORY")
    return conn


def _fts5_query(text: str) -> str:
    toks = [t for t in "".join(c if c.isalnum() else " " for c in text.lower()).split() if t]
    if not toks:
        return ""
    return " OR ".join(f'"{t}"' for t in toks)


def _sqlite_mp_reader(db_path: str, ready_q, stop_ev, out_q, queries_subset):
    conn = _sqlite_connect(Path(db_path), read_only=True)
    ready_q.put(("ok", None))
    ops = 0
    lat_ms = []
    n_q = len(queries_subset)
    t0 = time.perf_counter()
    while not stop_ev.is_set():
        q = queries_subset[ops % n_q]
        s = time.perf_counter()
        if ops % 4 == 0:
            fq = _fts5_query(q["text"])
            conn.execute(
                "SELECT m.id, bm25(memories_fts) AS sc FROM memories_fts "
                "JOIN memories m ON m.id = memories_fts.rowid "
                "WHERE memories_fts MATCH ? AND m.superseded_by = 0 "
                "ORDER BY sc LIMIT 10",
                (fq,),
            ).fetchall()
        else:
            mx = conn.execute("SELECT max(id) FROM memories").fetchone()[0]
            conn.execute("SELECT id, content FROM memories WHERE id = ?", (1 + (ops % mx),)).fetchone()
        lat_ms.append((time.perf_counter() - s) * 1000.0)
        ops += 1
    dt = time.perf_counter() - t0
    conn.close()
    out_q.put({"admitted": True, "ops": ops, "elapsed_s": dt, "p50_ms": pcts(lat_ms)["p50_ms"]})


def run_sqlite_fts5_backend(
    fixture_dir: Path,
    work_dir: Path,
    seed_dir: Path | None,
    run_cold: bool,
) -> dict[str, Any]:
    """Apples-to-apples SQLite FTS5 (Porter tokenizer, WAL + synchronous=FULL) + BLAS float32 dense scan."""
    meta = json.loads((fixture_dir / "meta.json").read_text())
    n = meta["n"]
    total_vecs = meta["total_vecs"]
    workload = json.loads((fixture_dir / "workload.json").read_text())
    queries = workload["queries"]
    interleaved = workload["interleaved"]
    sample_keys = workload["sample_keys"]

    vecs = np.memmap(fixture_dir / "vectors.f32", dtype=np.float32, mode="r", shape=(total_vecs, DIM))
    db_path = work_dir / f"sqlite_fts5_{n}.db"
    build_path = (seed_dir / f"sqlite_fts5_{n}.db") if seed_dir else db_path
    for base_p in (db_path, build_path):
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(base_p) + suffix)
            if p.exists():
                p.unlink()

    conn = _sqlite_connect(build_path)
    conn.executescript("""
        CREATE TABLE memories (
            id INTEGER PRIMARY KEY,
            content TEXT NOT NULL,
            key TEXT NOT NULL DEFAULT '',
            session TEXT NOT NULL DEFAULT '',
            superseded_by INTEGER NOT NULL DEFAULT 0,
            vec BLOB
        );
        CREATE INDEX idx_mem_key ON memories(key, superseded_by);
        CREATE INDEX idx_mem_sess ON memories(session, id);
        CREATE VIRTUAL TABLE memories_fts USING fts5(
            content, key, content='memories', content_rowid='id', tokenize='porter unicode61'
        );
        CREATE TRIGGER mem_ai AFTER INSERT ON memories BEGIN
            INSERT INTO memories_fts(rowid, content, key) VALUES (new.id, new.content, new.key);
        END;
    """)

    def quant_i8(v: np.ndarray) -> bytes:
        mx = float(np.max(np.abs(v)))
        scale = 127.0 / mx if mx > 0 else 0.0
        return np.clip(np.rint(v * scale), -127, 127).astype(np.int8).tobytes()

    t0 = time.perf_counter()
    active_key: dict[str, int] = {}
    with (fixture_dir / "records.jsonl").open("r", encoding="utf-8") as rf:
        conn.execute("BEGIN")
        for i, line in enumerate(rf):
            rec_id = i + 1
            content, key, session, _ = json.loads(line)
            if key and key in active_key:
                conn.execute("UPDATE memories SET superseded_by = ? WHERE id = ?", (rec_id, active_key[key]))
            conn.execute(
                "INSERT INTO memories(id, content, key, session, superseded_by, vec) VALUES (?, ?, ?, ?, 0, ?)",
                (rec_id, content, key, session, quant_i8(vecs[i])),
            )
            if key:
                active_key[key] = rec_id
            if rec_id % 1000 == 0:
                conn.commit()
                conn.execute("BEGIN")
        conn.commit()
    ingest_batched_ms = (time.perf_counter() - t0) * 1000.0

    # Optimize FTS5 index & checkpoint WAL (analogous to Teresis checkpoint)
    t0 = time.perf_counter()
    conn.execute("INSERT INTO memories_fts(memories_fts) VALUES('optimize')")
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    checkpoint_ms = (time.perf_counter() - t0) * 1000.0
    conn.close()

    if seed_dir:
        _copy_and_sync(build_path, db_path)
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(build_path) + suffix)
            if p.exists():
                p.unlink()

    disk_mib = round(db_path.stat().st_size / (1024.0 * 1024.0), 2)

    # Cold open + first FTS5 lexical query
    cold_stats: dict[str, Any] = {}
    if run_cold:
        evicted = evict_page_cache([db_path])
        t0 = time.perf_counter()
        c_conn = _sqlite_connect(db_path)
        cold_open_ms = (time.perf_counter() - t0) * 1000.0
        t0 = time.perf_counter()
        c_conn.execute(
            "SELECT m.id, bm25(memories_fts) AS sc FROM memories_fts "
            "JOIN memories m ON m.id = memories_fts.rowid "
            "WHERE memories_fts MATCH ? AND m.superseded_by = 0 ORDER BY sc LIMIT 10",
            (_fts5_query(queries[0]["text"]),),
        ).fetchall()
        cold_lex_ms = (time.perf_counter() - t0) * 1000.0
        c_conn.close()
        cold_stats = {
            "fadvise_evicted": evicted,
            "cold_open_ms": round(cold_open_ms, 3),
            "cold_first_lexical_ms": round(cold_lex_ms, 3),
        }

    # Warm open + load normalized vector matrix (uses BLAS SGEMV; no per-query cast overhead)
    warm_opens = []
    for _ in range(5):
        t0 = time.perf_counter()
        tmp = _sqlite_connect(db_path)
        tmp.execute("SELECT count(*) FROM memories").fetchone()
        warm_opens.append((time.perf_counter() - t0) * 1000.0)
        tmp.close()

    conn = _sqlite_connect(db_path)

    rows = conn.execute("SELECT id, superseded_by, vec FROM memories ORDER BY id").fetchall()
    vec_mat = np.empty((len(rows), DIM), dtype=np.float32)
    active_mask = np.zeros(len(rows), dtype=bool)
    for idx_r, (rid, sup, blob) in enumerate(rows):
        v = np.frombuffer(blob, dtype=np.int8).astype(np.float32)
        vn = float(np.linalg.norm(v))
        vec_mat[idx_r] = (v / vn) if vn > 0 else 0.0
        active_mask[idx_r] = (sup == 0)

    def sql_lexical(text: str, k: int = 10, stale: bool = False):
        fq = _fts5_query(text)
        if not fq:
            return []
        if stale:
            return conn.execute(
                "SELECT m.id, -bm25(memories_fts) AS sc FROM memories_fts "
                "JOIN memories m ON m.id = memories_fts.rowid "
                "WHERE memories_fts MATCH ? ORDER BY bm25(memories_fts) LIMIT ?",
                (fq, k),
            ).fetchall()
        return conn.execute(
            "SELECT m.id, -bm25(memories_fts) AS sc FROM memories_fts "
            "JOIN memories m ON m.id = memories_fts.rowid "
            "WHERE memories_fts MATCH ? AND m.superseded_by = 0 ORDER BY bm25(memories_fts) LIMIT ?",
            (fq, k),
        ).fetchall()

    def sql_dense(qv: np.ndarray, k: int = 10, stale: bool = False):
        qn = float(np.linalg.norm(qv))
        q = (qv / qn).astype(np.float32) if qn > 0 else qv.astype(np.float32)
        sims = vec_mat @ q
        if not stale:
            sims = np.where(active_mask, sims, -1e9)
        top = np.argpartition(sims, -k)[-k:]
        top = top[np.argsort(sims[top])[::-1]]
        return [(int(i + 1), float(sims[i])) for i in top]

    def sql_hybrid(text: str, qv: np.ndarray, k: int = 10, stale: bool = False):
        lex = sql_lexical(text, max(k, 50), stale)
        den = sql_dense(qv, max(k, 50), stale)
        scores: dict[int, float] = {}
        lmax = max((s for _, s in lex), default=1.0) or 1.0
        for rid, s in lex:
            scores[rid] = scores.get(rid, 0.0) + 0.5 * (s / lmax)
        for rid, s in den:
            scores[rid] = scores.get(rid, 0.0) + 0.5 * max(0.0, s)
        return sorted(scores.items(), key=lambda x: x[1], reverse=True)[:k]

    # Warm up
    for q in queries[:10]:
        sql_lexical(q["text"])

    lex_by_bucket = {"head": [], "body": [], "tail": []}
    dense_ms = []
    hybrid_by_bucket = {"head": [], "body": [], "tail": []}
    needle_lex_hits = 0
    needle_hyb_hits = 0
    needle_total = 0

    for q in queries:
        b = q["bucket"]
        t0 = time.perf_counter()
        lhits = sql_lexical(q["text"], 10, False)
        lex_by_bucket[b].append((time.perf_counter() - t0) * 1000.0)

        qv = vecs[q["vec_idx"]]
        t0 = time.perf_counter()
        sql_dense(qv, 10, False)
        dense_ms.append((time.perf_counter() - t0) * 1000.0)

        t0 = time.perf_counter()
        hhits = sql_hybrid(q["text"], qv, 10, False)
        hybrid_by_bucket[b].append((time.perf_counter() - t0) * 1000.0)

        if q["target_id"]:
            needle_total += 1
            if any(rid == q["target_id"] for rid, _ in lhits):
                needle_lex_hits += 1
            if any(rid == q["target_id"] for rid, _ in hhits):
                needle_hyb_hits += 1

    get_ms, lookup_ms, ctx_ms = [], [], []
    for i in range(500):
        rid = 1 + ((i * 997) % n)
        t0 = time.perf_counter()
        conn.execute("SELECT id, content, key, superseded_by FROM memories WHERE id = ?", (rid,)).fetchone()
        get_ms.append((time.perf_counter() - t0) * 1000.0)
    for k in sample_keys:
        t0 = time.perf_counter()
        conn.execute("SELECT id FROM memories WHERE key = ? AND superseded_by = 0", (k,)).fetchone()
        lookup_ms.append((time.perf_counter() - t0) * 1000.0)
    for i in range(200):
        dom = ("coding", "research", "assistant")[i % 3]
        sess = f"{dom}-sess-{i % meta['num_sessions']:05d}"
        t0 = time.perf_counter()
        conn.execute("SELECT content FROM memories WHERE session = ? ORDER BY id DESC LIMIT 3", (sess,)).fetchall()
        ctx_ms.append((time.perf_counter() - t0) * 1000.0)

    # Interleaved workload (durable per-write commit with synchronous=FULL!)
    inter_lat: dict[str, list[float]] = {
        "lexical": [], "hybrid": [], "dense": [], "lookup_get": [], "context": [], "mutations": []
    }
    next_id = n + 1
    t_inter0 = time.perf_counter()
    for step in interleaved:
        op = step["op"]
        t0 = time.perf_counter()
        if op == "lexical":
            q = queries[step["q_idx"]]
            sql_lexical(q["text"], 10, step["stale"])
            inter_lat["lexical"].append((time.perf_counter() - t0) * 1000.0)
        elif op == "hybrid":
            q = queries[step["q_idx"]]
            sql_hybrid(q["text"], vecs[q["vec_idx"]], 10, step["stale"])
            inter_lat["hybrid"].append((time.perf_counter() - t0) * 1000.0)
        elif op == "dense":
            q = queries[step["q_idx"]]
            sql_dense(vecs[q["vec_idx"]], 10, step["stale"])
            inter_lat["dense"].append((time.perf_counter() - t0) * 1000.0)
        elif op == "lookup_get":
            row = conn.execute("SELECT id FROM memories WHERE key = ? AND superseded_by = 0", (step["key"],)).fetchone()
            if row:
                conn.execute("SELECT id, content, key FROM memories WHERE id = ?", (row[0],)).fetchone()
            inter_lat["lookup_get"].append((time.perf_counter() - t0) * 1000.0)
        elif op == "context":
            conn.execute("SELECT content FROM memories WHERE session = ? ORDER BY id DESC LIMIT 3",
                         (step["session"],)).fetchall()
            inter_lat["context"].append((time.perf_counter() - t0) * 1000.0)
        else:
            key = step["key"]
            if key:
                conn.execute("UPDATE memories SET superseded_by = ? WHERE key = ? AND superseded_by = 0",
                             (next_id, key))
            conn.execute(
                "INSERT INTO memories(id, content, key, session, superseded_by, vec) VALUES (?, ?, ?, ?, 0, ?)",
                (next_id, step["content"], key, step["session"], quant_i8(vecs[step["vec_idx"]])),
            )
            conn.commit()
            next_id += 1
            inter_lat["mutations"].append((time.perf_counter() - t0) * 1000.0)
    inter_total_s = time.perf_counter() - t_inter0

    # Multi-thread concurrent readers (separate per-thread SQLite read connections, standard WAL pattern)
    mt_lexical = {}
    mt_point = {}
    for n_threads in (1, 2, 4, 8):
        ops_per_t = 80
        barrier = threading.Barrier(n_threads)
        def lex_w(tid: int):
            c = _sqlite_connect(db_path, read_only=True)
            barrier.wait()
            for i in range(ops_per_t):
                q = queries[(tid * 37 + i) % len(queries)]
                c.execute(
                    "SELECT m.id, bm25(memories_fts) AS sc FROM memories_fts "
                    "JOIN memories m ON m.id = memories_fts.rowid "
                    "WHERE memories_fts MATCH ? AND m.superseded_by = 0 ORDER BY sc LIMIT 10",
                    (_fts5_query(q["text"]),),
                ).fetchall()
            c.close()
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=n_threads) as ex:
            for f in [ex.submit(lex_w, t) for t in range(n_threads)]:
                f.result()
        mt_lexical[str(n_threads)] = round((n_threads * ops_per_t) / (time.perf_counter() - t0), 1)

        pt_ops = 5000
        barrier2 = threading.Barrier(n_threads)
        def pt_w(tid: int):
            c = _sqlite_connect(db_path, read_only=True)
            barrier2.wait()
            for i in range(pt_ops):
                c.execute("SELECT id, content FROM memories WHERE id = ?",
                          (1 + ((tid * 1009 + i * 17) % n),)).fetchone()
            c.close()
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=n_threads) as ex:
            for f in [ex.submit(pt_w, t) for t in range(n_threads)]:
                f.result()
        mt_point[str(n_threads)] = round((n_threads * pt_ops) / (time.perf_counter() - t0), 1)

    # Multi-process: 4 concurrent readers + 1 writer
    ctx = mp.get_context("spawn")
    ready_q, out_q = ctx.Queue(), ctx.Queue()
    stop_ev = ctx.Event()
    q_sub = [{"text": q["text"]} for q in queries[:60]]
    procs = [ctx.Process(target=_sqlite_mp_reader, args=(str(db_path), ready_q, stop_ev, out_q, q_sub))
             for _ in range(4)]
    for p in procs:
        p.start()
    admitted = sum(1 for _ in procs if ready_q.get(timeout=30)[0] == "ok")
    t_mp0 = time.perf_counter()
    for wi in range(40):
        conn.execute("UPDATE memories SET superseded_by = ? WHERE key = 'mp.live' AND superseded_by = 0", (next_id,))
        conn.execute("INSERT INTO memories(id, content, key, session, superseded_by, vec) VALUES (?, ?, 'mp.live', 'mp-sess', 0, ?)",
                     (next_id, f"concurrent mp writer turn {wi} checkpoint test", quant_i8(vecs[wi])))
        conn.commit()
        next_id += 1
        if wi == 19:
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
    stop_ev.set()
    mp_results = [out_q.get(timeout=30) for _ in procs]
    for p in procs:
        p.join(10)
    mp_elapsed = time.perf_counter() - t_mp0
    mp_ops = sum(r["ops"] for r in mp_results if r["admitted"])

    reader_rss_mib = _measure_sqlite_reader_rss_mib(db_path, queries, fixture_dir / "vectors.f32", total_vecs, n)

    conn.close()
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        if p.exists():
            p.unlink()

    all_lex = lex_by_bucket["head"] + lex_by_bucket["body"] + lex_by_bucket["tail"]
    all_hyb = hybrid_by_bucket["head"] + hybrid_by_bucket["body"] + hybrid_by_bucket["tail"]
    return {
        "backend": "sqlite-fts5",
        "n": n,
        "ingest_ms": round(ingest_batched_ms, 2),
        "ingest_note": "batched 1000/tx during bulk load; synchronous=FULL per-op on interleaved mutations",
        "ingest_rec_per_s": round(n / (ingest_batched_ms / 1000.0), 1),
        "checkpoint_ms": round(checkpoint_ms, 2),
        "disk_mib": disk_mib,
        "cold": cold_stats,
        "warm_open_p50_ms": pcts(warm_opens)["p50_ms"],
        "steady": {
            "lexical_all": pcts(all_lex),
            "lexical_head": pcts(lex_by_bucket["head"]),
            "lexical_body": pcts(lex_by_bucket["body"]),
            "lexical_tail": pcts(lex_by_bucket["tail"]),
            "dense_384d": pcts(dense_ms),
            "hybrid_all": pcts(all_hyb),
            "hybrid_head": pcts(hybrid_by_bucket["head"]),
            "hybrid_body": pcts(hybrid_by_bucket["body"]),
            "hybrid_tail": pcts(hybrid_by_bucket["tail"]),
            "get": pcts(get_ms),
            "lookup": pcts(lookup_ms),
            "context": pcts(ctx_ms),
        },
        "needle_recall_at_10": {
            "lexical": f"{needle_lex_hits}/{needle_total}",
            "hybrid": f"{needle_hyb_hits}/{needle_total}",
        },
        "interleaved_1500": {
            "total_ops_per_s": round(len(interleaved) / inter_total_s, 1),
            **{k: pcts(v) for k, v in inter_lat.items()},
        },
        "mt_shared_handle_lexical_qps": mt_lexical,
        "mt_shared_handle_point_ops_s": mt_point,
        "mt_note": "per-thread read-only SQLite connections (SQLite connections cannot share concurrently without serialization)",
        "mp_4readers_1writer": {
            "readers_admitted": f"{admitted}/4",
            "reader_ops": mp_ops,
            "reader_qps": round(mp_ops / max(mp_elapsed, 1e-6), 1),
        },
        "peak_rss_mib": peak_rss_mib(),
        "reader_peak_rss_mib": reader_rss_mib,
    }


def run_teresis_python_backend(
    fixture_dir: Path,
    work_dir: Path,
    seed_dir: Path | None,
    run_cold: bool,
    query_cap: int = 60,
) -> dict[str, Any]:
    """Pure-Python Teresis MemoryStore (SQLite + FTS5 + Python scoring, synchronous=FULL)."""
    from teresis import MemoryStore

    meta = json.loads((fixture_dir / "meta.json").read_text())
    n = meta["n"]
    workload = json.loads((fixture_dir / "workload.json").read_text())
    queries = workload["queries"]
    interleaved = workload["interleaved"]
    sample_keys = workload["sample_keys"]

    db_path = work_dir / f"teresis_py_{n}.db"
    build_path = (seed_dir / f"teresis_py_{n}.db") if seed_dir else db_path
    for base_p in (db_path, build_path):
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(base_p) + suffix)
            if p.exists():
                p.unlink()

    now = 1_700_000_000.0
    t0 = time.perf_counter()
    store = MemoryStore(build_path, embedder=None, reranker=None, clock=lambda: now)
    store._conn.execute("PRAGMA synchronous=FULL")
    # Bulk-seed via deterministic _capture_id (avoids O(N^2) near-duplicate FTS5 scan during fixture load
    # while preserving exact schema/FTS5/keys/sessions); interleaved mutations below use plain unmodified remember().
    id_map: dict[int, str] = {}
    with (fixture_dir / "records.jsonl").open("r", encoding="utf-8") as rf:
        batch_rows = []
        for i, line in enumerate(rf):
            batch_rows.append((i + 1, json.loads(line)))
            if len(batch_rows) >= 500:
                with store._write():
                    for rid, (content, key, session, _) in batch_rows:
                        m = store.remember(
                            content, scope="bench", kind="episode",
                            key=key or None, meta={"session_id": session} if session else None,
                            scrub_secrets=False, _capture_id=f"seed{rid:08x}",
                        )
                        id_map[rid] = m.id
                batch_rows.clear()
        if batch_rows:
            with store._write():
                for rid, (content, key, session, _) in batch_rows:
                    m = store.remember(
                        content, scope="bench", kind="episode",
                        key=key or None, meta={"session_id": session} if session else None,
                        scrub_secrets=False, _capture_id=f"seed{rid:08x}",
                    )
                    id_map[rid] = m.id
    ingest_ms = (time.perf_counter() - t0) * 1000.0
    store._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    store.close()

    if seed_dir:
        _copy_and_sync(build_path, db_path)
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(build_path) + suffix)
            if p.exists():
                p.unlink()

    disk_mib = round(db_path.stat().st_size / (1024.0 * 1024.0), 2)

    cold_stats: dict[str, Any] = {}
    if run_cold:
        evicted = evict_page_cache([db_path])
        t0 = time.perf_counter()
        c_st = MemoryStore(db_path, embedder=None, reranker=None, clock=lambda: now)
        cold_open_ms = (time.perf_counter() - t0) * 1000.0
        t0 = time.perf_counter()
        c_st.recall(queries[0]["text"], scope="bench", k=10, touch=False)
        cold_lex_ms = (time.perf_counter() - t0) * 1000.0
        c_st.close()
        cold_stats = {
            "fadvise_evicted": evicted,
            "cold_open_ms": round(cold_open_ms, 3),
            "cold_first_lexical_ms": round(cold_lex_ms, 3),
        }

    warm_opens = []
    for _ in range(5):
        t0 = time.perf_counter()
        tmp = MemoryStore(db_path, embedder=None, reranker=None, clock=lambda: now)
        warm_opens.append((time.perf_counter() - t0) * 1000.0)
        tmp.close()

    store = MemoryStore(db_path, embedder=None, reranker=None, clock=lambda: now)
    store._conn.execute("PRAGMA synchronous=FULL")

    # Balanced stratified subset across head/body/tail if query_cap > 0 (pure-Python recall is ~1-5s/query at 50k).
    if query_cap > 0 and query_cap < len(queries):
        per_bucket = max(1, query_cap // 3)
        eval_queries = (
            [q for q in queries if q["bucket"] == "head"][:per_bucket]
            + [q for q in queries if q["bucket"] == "body"][:per_bucket]
            + [q for q in queries if q["bucket"] == "tail"][:per_bucket]
        )
        inter_limit = max(30, query_cap)
    else:
        eval_queries = queries
        inter_limit = 400

    for q in eval_queries[:3]:
        store.recall(q["text"], scope="bench", k=10, touch=False)

    lex_by_bucket = {"head": [], "body": [], "tail": []}
    needle_lex_hits = 0
    needle_total = 0
    for q in eval_queries:
        b = q["bucket"]
        t0 = time.perf_counter()
        hits = store.recall(q["text"], scope="bench", k=10, touch=False)
        lex_by_bucket[b].append((time.perf_counter() - t0) * 1000.0)
        if q["target_id"]:
            needle_total += 1
            expected = id_map.get(q["target_id"])
            if any(h.id == expected for h in hits):
                needle_lex_hits += 1

    get_ms, lookup_ms = [], []
    for i in range(200):
        mid = id_map[1 + ((i * 997) % n)]
        t0 = time.perf_counter()
        store.get(mid)
        get_ms.append((time.perf_counter() - t0) * 1000.0)
    for k in sample_keys[:200]:
        t0 = time.perf_counter()
        store._conn.execute("SELECT id FROM memories WHERE scope='bench' AND key=? AND superseded_by IS NULL", (k,)).fetchone()
        lookup_ms.append((time.perf_counter() - t0) * 1000.0)

    # Run a representative prefix of the interleaved stream (lexical + lookup + durable mutations)
    inter_lat: dict[str, list[float]] = {"lexical": [], "lookup_get": [], "mutations": []}
    t_inter0 = time.perf_counter()
    inter_ops = 0
    for step in interleaved[:inter_limit]:
        op = step["op"]
        t0 = time.perf_counter()
        if op in ("lexical", "hybrid"):
            q = queries[step["q_idx"]]
            store.recall(q["text"], scope="bench", k=10, touch=False)
            inter_lat["lexical"].append((time.perf_counter() - t0) * 1000.0)
            inter_ops += 1
        elif op == "lookup_get":
            row = store._conn.execute("SELECT id FROM memories WHERE scope='bench' AND key=? AND superseded_by IS NULL",
                                      (step["key"],)).fetchone()
            if row:
                store.get(row[0])
            inter_lat["lookup_get"].append((time.perf_counter() - t0) * 1000.0)
            inter_ops += 1
        elif op.startswith("write_"):
            store.remember(step["content"], scope="bench", kind="episode",
                           key=step["key"] or None, meta={"session_id": step["session"]})
            inter_lat["mutations"].append((time.perf_counter() - t0) * 1000.0)
            inter_ops += 1
    inter_total_s = time.perf_counter() - t_inter0

    store.close()
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        if p.exists():
            p.unlink()

    all_lex = lex_by_bucket["head"] + lex_by_bucket["body"] + lex_by_bucket["tail"]
    return {
        "backend": "teresis-python",
        "n": n,
        "query_cap": query_cap,
        "ingest_ms": round(ingest_ms, 2),
        "ingest_note": "batched 500/tx during bulk load (lexical-only, no embedder); synchronous=FULL per-op on interleaved mutations",
        "ingest_rec_per_s": round(n / (ingest_ms / 1000.0), 1),
        "disk_mib": disk_mib,
        "cold": cold_stats,
        "warm_open_p50_ms": pcts(warm_opens)["p50_ms"],
        "steady": {
            "lexical_all": pcts(all_lex),
            "lexical_head": pcts(lex_by_bucket["head"]),
            "lexical_body": pcts(lex_by_bucket["body"]),
            "lexical_tail": pcts(lex_by_bucket["tail"]),
            "get": pcts(get_ms),
            "lookup": pcts(lookup_ms),
        },
        "needle_recall_at_10": {"lexical": f"{needle_lex_hits}/{needle_total}"},
        "interleaved_prefix": {
            "ops": inter_ops,
            "total_ops_per_s": round(inter_ops / max(inter_total_s, 1e-6), 1),
            **{k: pcts(v) for k, v in inter_lat.items()},
        },
        "peak_rss_mib": peak_rss_mib(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scale", type=int, nargs="+", default=[50000, 250000])
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--backends", nargs="+",
                        default=["native-opt", "native-opt-list", "sqlite-fts5", "teresis-python"])
    parser.add_argument("--fixture-dir", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--seed-dir", type=Path,
                        help="optional fast scratch directory for initial bulk seed before copy+fsync to --work-dir")
    parser.add_argument("--alt-module", action="append", default=[],
                        help="name=/path/to/dir containing _mmap_native*.so for pre-opt native baselines")
    parser.add_argument("--cold", action="store_true", help="measure cold page-cache open + first recall via posix_fadvise")
    parser.add_argument("--python-query-cap", type=int, default=60,
                        help="stratified query cap for pure-Python teresis-python backend (0 = uncapped 300 queries)")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--worker", help="internal: run a single backend in this isolated subprocess")
    parser.add_argument("--worker-n", type=int)
    args = parser.parse_args()

    alt_map: dict[str, str] = {}
    for item in args.alt_module:
        name, path = item.split("=", 1)
        alt_map[name] = path

    args.fixture_dir.mkdir(parents=True, exist_ok=True)
    args.work_dir.mkdir(parents=True, exist_ok=True)
    if args.seed_dir:
        args.seed_dir.mkdir(parents=True, exist_ok=True)

    if args.worker:
        fdir = ensure_fixture(args.fixture_dir, args.worker_n, args.seed)
        b = args.worker
        if b == "native-opt":
            res = run_native_backend(b, fdir, args.work_dir, args.seed_dir, None, use_list_vectors=False, run_cold=args.cold)
        elif b == "native-opt-list":
            res = run_native_backend(b, fdir, args.work_dir, args.seed_dir, None, use_list_vectors=True, run_cold=args.cold)
        elif b in alt_map:
            res = run_native_backend(b, fdir, args.work_dir, args.seed_dir, alt_map[b], use_list_vectors=True, run_cold=args.cold)
        elif b == "sqlite-fts5":
            res = run_sqlite_fts5_backend(fdir, args.work_dir, args.seed_dir, run_cold=args.cold)
        elif b == "teresis-python":
            res = run_teresis_python_backend(fdir, args.work_dir, args.seed_dir, run_cold=args.cold, query_cap=args.python_query_cap)
        else:
            raise ValueError(f"unknown backend: {b}")
        print(json.dumps(res))
        return

    report: dict[str, Any] = {
        "hardware": generic_hardware_info(args.work_dir),
        "bulk_seed_filesystem": generic_hardware_info(args.seed_dir or args.work_dir)["filesystem"],
        "bulk_seed_copied": args.seed_dir is not None,
        "seed": args.seed,
        "dim": DIM,
        "runs": [],
    }
    for n in args.scale:
        print(f"=== Preparing seeded fixture N={n} (seed={args.seed}) ===", flush=True)
        ensure_fixture(args.fixture_dir, n, args.seed)
        for b in args.backends:
            cmd = [
                sys.executable, __file__,
                "--worker", b,
                "--worker-n", str(n),
                "--seed", str(args.seed),
                "--fixture-dir", str(args.fixture_dir),
                "--work-dir", str(args.work_dir),
                "--python-query-cap", str(args.python_query_cap),
            ]
            if args.seed_dir:
                cmd.extend(["--seed-dir", str(args.seed_dir)])
            if args.cold:
                cmd.append("--cold")
            for k, v in alt_map.items():
                cmd.extend(["--alt-module", f"{k}={v}"])
            print(f"--- Running backend={b} N={n} ---", flush=True)
            out = subprocess.check_output(cmd, text=True)
            res = json.loads(out.strip().splitlines()[-1])
            report["runs"].append(res)
            if args.out:
                args.out.write_text(json.dumps(report, indent=2) + "\n")
            lex_p50 = res["steady"]["lexical_all"]["p50_ms"]
            hyb_p50 = res["steady"].get("hybrid_all", {}).get("p50_ms", "-")
            den_p50 = res["steady"].get("dense_384d", {}).get("p50_ms", "-")
            print(
                f"  done: ingest={res['ingest_ms']}ms open={res['warm_open_p50_ms']}ms "
                f"lex_p50={lex_p50}ms den_p50={den_p50}ms hyb_p50={hyb_p50}ms "
                f"rss={res['peak_rss_mib']}MiB needle={res['needle_recall_at_10']}",
                flush=True,
            )

    text = json.dumps(report, indent=2)
    if args.out:
        args.out.write_text(text + "\n")
    else:
        print(text)


if __name__ == "__main__":
    main()
