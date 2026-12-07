"""Objective public IR benchmark: BEIR (SciFact, NFCorpus, ArguAna) nDCG@10 (0..100).

Evaluates memory/retrieval systems on official, unmodified BEIR test splits using exact
TREC/pytrec_eval nDCG@10 (`sum(rel_i / log2(rank_i + 1)) / IDCG@10 * 100`), matching the
standard BEIR evaluation protocol (including ArguAna self-document exclusion when doc_id == qid).

Usage:
    TMPDIR=~/.cache/teresis-kill-tmp PYTHONPATH=src /home/nuc/teresis/.venv/bin/python bench/objective_bench.py --datasets scifact,nfcorpus,arguana --systems bm25,teresis
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "bench"))

TMP_BASE = Path(os.environ.get("TERESIS_BENCH_TMP", Path.home() / ".cache" / "teresis-kill-tmp"))
TMP_BASE.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("TMPDIR", str(TMP_BASE))
tempfile.tempdir = str(TMP_BASE)

BEIR_DIR = Path(os.environ.get("BEIR_DATA_DIR", TMP_BASE / "beir"))
HERMES = Path(os.environ.get("HERMES_AGENT_PATH", Path.home() / ".hermes" / "hermes-agent"))
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
EMBED_MODEL = os.environ.get("TERESIS_EMBED_MODEL", "all-minilm")

RIVAL_VENVS = {
    "holographic": Path.home() / ".cache" / "teresis-work" / "venv-mem0" / "bin" / "python",
    "lancedb": Path.home() / "Projects" / "teresis" / ".venv-bench312" / "bin" / "python",
    "chroma": Path.home() / "Projects" / "teresis" / ".venv-bench312" / "bin" / "python",
    "mem0-hybrid": Path.home() / "Projects" / "teresis" / ".venv-bench312" / "bin" / "python",
    "engram": Path.home() / "Projects" / "teresis" / ".venv-engram" / "bin" / "python",
    "basicmemory": Path.home() / "Projects" / "teresis" / ".venv-basicmem" / "bin" / "python",
    "tam": Path.home() / "Projects" / "teresis" / ".venv-tam" / "bin" / "python",
}

ALL_DATASETS = ("scifact", "nfcorpus", "arguana", "paraphrase")
ALL_SYSTEMS = (
    "bm25", "teresis", "teresis-emb", "lancedb", "chroma", "mem0-hybrid",
    "engram", "holographic", "basicmemory", "tam", "honcho", "supermemory",
)

# 20-case zero-keyword-overlap paraphrase suite (deliberately zero shared content stems
# between stored fact and query, so lexical-only systems are honestly stress-tested against
# embedding/neural systems).
PARAPHRASE_CASES: list[tuple[str, str, str]] = [
    ("p01", "The canine sleeps on the front porch every evening.", "Where does the dog rest at night?"),
    ("p02", "Elena commutes to work on her bicycle.", "How does Elena travel to the office?"),
    ("p03", "The physician prescribed rest and hydration.", "What did the doctor recommend?"),
    ("p04", "Our automobile needs fresh brake pads.", "Which repair does the car require?"),
    ("p05", "The infant napped for two hours.", "How long did the baby sleep?"),
    ("p06", "Marcus purchased a residence near the coast.", "Where did Marcus buy a house?"),
    ("p07", "The beverage was served chilled with citrus.", "How was the drink prepared?"),
    ("p08", "Clara writes software in the evening.", "When does Clara code?"),
    ("p09", "The vessel departed the harbor at dawn.", "When did the ship leave port?"),
    ("p10", "The instructor postponed the assessment until Monday.", "When will the teacher hold the exam?"),
    ("p11", "The cuisine in Osaka was unforgettable.", "Which city had memorable food?"),
    ("p12", "Leo misplaced his spectacles at the cinema.", "Where did Leo lose his glasses?"),
    ("p13", "The tempest uprooted several oaks.", "What damage did the storm cause to trees?"),
    ("p14", "Hannah received a promotion and higher compensation.", "Did Hannah get a raise?"),
    ("p15", "The manuscript contains twelve chapters.", "How many sections are in the book?"),
    ("p16", "The bakery closes at six in the afternoon.", "When does the pastry shop shut?"),
    ("p17", "The athlete injured her ankle during practice.", "How did the runner hurt her foot?"),
    ("p18", "The firm relocated its headquarters to Zurich.", "Which city did the company move to?"),
    ("p19", "The feline climbed onto the bookshelf.", "Where did the cat jump?"),
    ("p20", "The attorney reviewed the agreement thoroughly.", "Who checked the contract?"),
]


def load_beir(dataset: str) -> tuple[dict[str, str], dict[str, str], dict[str, dict[str, int]]]:
    if dataset == "paraphrase":
        corpus = {pid: doc for pid, doc, _ in PARAPHRASE_CASES}
        queries = {pid: q for pid, _, q in PARAPHRASE_CASES}
        qrels = {pid: {pid: 1} for pid, _, _ in PARAPHRASE_CASES}
        return corpus, queries, qrels
    d = BEIR_DIR / dataset
    corpus: dict[str, str] = {}
    with (d / "corpus.jsonl").open(encoding="utf-8") as fh:
        for line in fh:
            obj = json.loads(line)
            title = (obj.get("title") or "").strip()
            text = (obj.get("text") or "").strip()
            body = f"{title}\n{text}".strip() if title else text
            corpus[str(obj["_id"])] = body

    qrels: dict[str, dict[str, int]] = {}
    with (d / "qrels" / "test.tsv").open(encoding="utf-8") as fh:
        reader = csv.reader(fh, delimiter="\t")
        header = next(reader, None)
        for row in reader:
            if len(row) < 3:
                continue
            qid, did, score = str(row[0]), str(row[1]), int(float(row[2]))
            if score > 0:
                qrels.setdefault(qid, {})[did] = score

    queries: dict[str, str] = {}
    with (d / "queries.jsonl").open(encoding="utf-8") as fh:
        for line in fh:
            obj = json.loads(line)
            qid = str(obj["_id"])
            if qid in qrels:
                queries[qid] = (obj.get("text") or "").strip()
    return corpus, queries, qrels


def ndcg_at_k(ranked_ids: list[str], rels: dict[str, int], k: int = 10) -> float:
    if not rels:
        return 0.0
    dcg = 0.0
    seen: set[str] = set()
    rank = 0
    for did in ranked_ids:
        if did in seen:
            continue
        seen.add(did)
        rank += 1
        rel = rels.get(did, 0)
        if rel > 0:
            dcg += rel / math.log2(rank + 1)
        if rank >= k:
            break
    ideal = sorted(rels.values(), reverse=True)[:k]
    idcg = sum(rel / math.log2(i + 2) for i, rel in enumerate(ideal))
    return (dcg / idcg) if idcg > 0 else 0.0


def recall_at_k(ranked_ids: list[str], rels: dict[str, int], k: int = 10) -> float:
    if not rels:
        return 0.0
    top = list(dict.fromkeys(ranked_ids))[:k]
    hits = sum(1 for did in top if rels.get(did, 0) > 0)
    return hits / len(rels)


# ----------------------------------------------------------------------------- adapters
class BM25Adapter:
    label = "SQLite FTS5 (BM25)"

    def __init__(self, tmp: Path):
        self.c = sqlite3.connect(str(tmp / "bm25.db"))
        self.c.execute("CREATE VIRTUAL TABLE docs USING fts5(did UNINDEXED, text, tokenize='porter unicode61')")

    def ingest(self, corpus: dict[str, str]) -> None:
        self.c.executemany("INSERT INTO docs(did, text) VALUES (?,?)", corpus.items())
        self.c.commit()

    def search(self, query: str, k: int = 20) -> list[str]:
        from teresis.text import tokens
        toks = list(dict.fromkeys(tokens(query) or tokens(query, keep_stopwords=True)))[:48]
        if not toks:
            return []
        q = " OR ".join(f'"{t}"' for t in toks if any(c.isalnum() for c in t))
        if not q:
            return []
        try:
            return [r[0] for r in self.c.execute(f"SELECT did FROM docs WHERE docs MATCH ? ORDER BY bm25(docs) LIMIT ?", (q, k))]
        except sqlite3.OperationalError:
            return []

    def close(self) -> None:
        self.c.close()


class TeresisAdapter:
    def __init__(self, tmp: Path, embed: bool = False):
        from teresis import MemoryStore, Weights
        self.embed = embed
        self.label = f"Teresis ({EMBED_MODEL})" if embed else "Teresis (no model)"
        w = Weights(recency=0.0, importance=0.0, access=0.0, temporal=0.0, answer_type=0.0, neighbor=0.0)
        self.s = MemoryStore(tmp / "teresis.db", embedder=None, weights=w)
        self.mid_to_did: dict[str, str] = {}
        self._emb = None
        if embed:
            from teresis.embed import OllamaEmbedder
            self._emb = OllamaEmbedder(EMBED_MODEL, OLLAMA_URL)

    def ingest(self, corpus: dict[str, str]) -> None:
        # Fast bulk ingest via MemoryStore.remember with dedup/entity disabled for corpus indexing speed,
        # or normal remember when store supports it.
        now = 1_700_000_000.0
        self.s.clock = lambda: now
        for did, text in corpus.items():
            r = self.s.remember(text[:2000], scope="beir", kind="fact", key=did, scrub_secrets=False)
            self.mid_to_did[r.id] = did
        if self.embed and self._emb is not None:
            import compare as C
            class _CachedEmb:
                name = self._emb.name
                def embed(_self, texts):
                    return C._embed_batched(self._emb, list(texts), batch=32)
            self.s.embedder = _CachedEmb()
            self.s.embed_missing(batch=64)
            self.s.embedder = self._emb

    def search(self, query: str, k: int = 20) -> list[str]:
        hits = self.s.recall(query[:1200], scope="beir", inherit=False, k=k, touch=False, expand_entities=False)
        return [self.mid_to_did[m.id] for m in hits if m.id in self.mid_to_did]

    def close(self) -> None:
        self.s.close()


def _make_adapter(system: str, tmp: Path):
    if system == "bm25":
        return BM25Adapter(tmp)
    if system == "teresis":
        return TeresisAdapter(tmp, embed=False)
    if system == "teresis-emb":
        return TeresisAdapter(tmp, embed=True)
    if system in ("lancedb", "chroma", "engram", "holographic", "basicmemory", "mem0-hybrid", "tam"):
        import compare as C
        ad = C.make(system, tmp, HERMES)

        class _Wrap:
            label = getattr(ad, "name", system)

            def ingest(self, corpus: dict[str, str]) -> None:
                units = [(did, text[:2000], 1_700_000_000.0) for did, text in corpus.items()]
                ad.add_all(units)

            def search(self, query: str, k: int = 20) -> list[str]:
                return ad.search(query[:1200], 1_700_000_000.0)[:k]

            def close(self) -> None:
                ad.close()

        return _Wrap()
    if system == "honcho":
        raise RuntimeError("local Honcho search API returned 500 without embedding/deriver stack")
    if system == "supermemory":
        raise RuntimeError("Supermemory Local v0.0.9 requires async LLM extraction per doc (not run on 17k BEIR docs)")
    raise ValueError(f"unknown system {system!r}")


def run_one(dataset: str, system: str, query_limit: int = 0) -> dict[str, Any]:
    corpus, queries, qrels = load_beir(dataset)
    qids = sorted(queries)
    if query_limit > 0:
        qids = qids[:query_limit]
    exclude_self = dataset == "arguana"

    with tempfile.TemporaryDirectory(prefix=f"beir-{dataset}-{system}-", dir=str(TMP_BASE)) as td:
        ad = _make_adapter(system, Path(td))
        try:
            t0 = time.perf_counter()
            ad.ingest(corpus)
            ingest_s = round(time.perf_counter() - t0, 2)

            ndcgs: list[float] = []
            recalls: list[float] = []
            q_ms: list[float] = []
            for qid in qids:
                t1 = time.perf_counter()
                ranked = ad.search(queries[qid], k=25)
                q_ms.append((time.perf_counter() - t1) * 1000.0)
                if exclude_self:
                    ranked = [did for did in ranked if did != qid]
                ndcgs.append(ndcg_at_k(ranked, qrels[qid], k=10))
                recalls.append(recall_at_k(ranked, qrels[qid], k=10))
        finally:
            ad.close()

    return {
        "dataset": dataset,
        "system": system,
        "label": ad.label,
        "n_docs": len(corpus),
        "n_queries": len(qids),
        "ndcg@10": round(sum(ndcgs) / len(ndcgs) * 100.0, 2),
        "recall@10": round(sum(recalls) / len(recalls) * 100.0, 2),
        "ingest_s": ingest_s,
        "query_p50_ms": round(statistics.median(q_ms), 2) if q_ms else 0.0,
    }


def run_any(dataset: str, system: str, query_limit: int = 0) -> dict[str, Any]:
    if system in ("honcho", "supermemory"):
        try:
            _make_adapter(system, TMP_BASE)
        except Exception as exc:
            return {"dataset": dataset, "system": system, "label": system, "status": f"skipped: {exc}"}
    if system in ("bm25", "teresis", "teresis-emb"):
        os.environ.setdefault("BENCH_EMBED_CACHE", str(TMP_BASE / "beir_emb_all-minilm.sqlite"))
        return run_one(dataset, system, query_limit)
    py = RIVAL_VENVS.get(system)
    if not py or not py.exists():
        return {"dataset": dataset, "system": system, "label": system, "status": "skipped: venv missing"}
    env = {
        **os.environ,
        "TMPDIR": str(TMP_BASE),
        "TERESIS_BENCH_TMP": str(TMP_BASE),
        "FASTEMBED_CACHE_PATH": str(Path.home() / ".cache" / "fastembed"),
        "HF_HOME": str(Path.home() / ".cache" / "huggingface"),
        "BENCH_EMBED_CACHE": str(TMP_BASE / "beir_emb_all-minilm.sqlite"),
        "PYTHONPATH": "",
    }
    try:
        r = subprocess.run(
            [str(py), "-I", str(Path(__file__).resolve()), "--worker-ds", dataset, "--worker-sys", system, "--limit", str(query_limit)],
            capture_output=True, text=True, env=env, timeout=600,
        )
    except subprocess.TimeoutExpired:
        return {"dataset": dataset, "system": system, "label": system, "status": "skipped: timeout (600s)"}
    if r.returncode == 0 and r.stdout.strip():
        return json.loads(r.stdout.strip().splitlines()[-1])
    err = (r.stderr.strip().splitlines() or ["worker failed"])[-1]
    return {"dataset": dataset, "system": system, "label": system, "status": f"ERROR: {err}"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--datasets", default="scifact,nfcorpus,arguana")
    ap.add_argument("--systems", default="bm25,teresis")
    ap.add_argument("--limit", type=int, default=0, help="0 = full official test split")
    ap.add_argument("--json", type=Path)
    ap.add_argument("--bare", action="store_true", help="Print mean nDCG@10 on last line for hill-climb")
    ap.add_argument("--worker-ds", help=argparse.SUPPRESS)
    ap.add_argument("--worker-sys", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    if args.worker_ds and args.worker_sys:
        print(json.dumps(run_one(args.worker_ds, args.worker_sys, args.limit)))
        return 0

    datasets = [d.strip() for d in args.datasets.split(",") if d.strip()]
    systems = [s.strip() for s in args.systems.split(",") if s.strip()]
    results: dict[str, dict[str, Any]] = {}
    for s in systems:
        results[s] = {}
        for ds in datasets:
            res = run_any(ds, s, args.limit)
            results[s][ds] = res
            if not args.bare:
                print(f"[{s:12} | {ds:9}] nDCG@10={res.get('ndcg@10')}  R@10={res.get('recall@10')}  ingest={res.get('ingest_s')}s  p50={res.get('query_p50_ms')}ms", flush=True)

    # Print comparison matrix (matching BEIR nDCG@10 0..100 format)
    hdr = f"{'Method':28}" + "".join(f"{ds:>12}" for ds in datasets) + f"{'Mean':>12}"
    print("\n" + hdr)
    print("-" * len(hdr))
    last_mean = 0.0
    for s in systems:
        vals = [results[s][ds].get("ndcg@10") for ds in datasets]
        valid = [v for v in vals if isinstance(v, (int, float))]
        mean_v = round(sum(valid) / len(valid), 2) if valid else 0.0
        last_mean = mean_v
        label = results[s][datasets[0]].get("label", s)
        print(f"{label[:28]:28}" + "".join(f"{(f'{v:.2f}' if v is not None else '-'):>12}" for v in vals) + f"{mean_v:>12.2f}")

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps({"benchmark": "beir-ndcg10", "datasets": datasets, "results": results}, indent=2) + "\n")
    if args.bare:
        print(f"{last_mean:.2f}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
