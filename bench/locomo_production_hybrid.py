"""Score exact dialogue-turn recall@5 through production MemoryStore, offline.

Stage the fixture and models first, then run each configuration in a fresh process:

    unshare -Urn env HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1 \
        python bench/locomo_production_hybrid.py --encoder bge-small --split dev --out .data/bge-dev.json

Use --encoder lexical for the control, arctic-m for the larger local encoder, or
--rerank-weight {0.20,0.25,0.30} with bge-small for a local top-15 cross-encoder.
An optional --dense-weight tests the existing fusion knob without adding inference.
Lock the configuration on dev before running --split all.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import resource
import statistics
import tempfile
import time
from collections import Counter
from pathlib import Path

from locomo import CAT_NAMES, ROOT, parse_evidence, units_for_conv

from teresis import MemoryStore, Weights
from teresis.embed import FastEmbedEmbedder, FastEmbedReranker

PREFIX = "Represent this sentence for searching relevant passages: "
MODELS = ROOT / ".data" / "locomo-hybrid"


class MeasuredStore(MemoryStore):
    """Observe dense fallbacks without changing production candidates or scores."""

    def _hybrid_pool(self, *args, **kwargs):
        try:
            pool = super()._hybrid_pool(*args, **kwargs)
        except TimeoutError:
            self.pool_status = "deadline"
            raise
        except Exception:
            self.pool_status = "index-error"
            raise
        self.pool_status = "available" if pool else "no-index-hits"
        return pool

    def dense_status(self, hits, previous):
        if self.embedder is None:
            return "lexical"
        if any("hybrid" in (m.why or {}) for m in hits):
            return "hybrid"
        if self._vector_future is previous:
            return "busy"
        if self.pool_status not in (None, "available"):
            return self.pool_status
        if not self._vector_future.done():
            return "deadline"
        if self._vector_future.exception() is not None:
            return "model-error"
        vectors = self._vector_future.result()
        return "deadline" if vectors and vectors[0] else "empty-query"


class Adapter:
    def __init__(self, path, embedder, reranker, weights):
        self.now = 0.0
        self.s = MeasuredStore(path, embedder=embedder, reranker=reranker, weights=weights, clock=lambda: self.now)
        self.turn_ids = {}

    def ingest(self, units, now):
        for turn, body, self.now in sorted(units, key=lambda unit: unit[2]):
            result = self.s.remember(body, scope="bench", kind="episode", meta={"session_id": turn.split(":", 1)[0]})
            self.turn_ids.setdefault(result.id, turn)
        self.now = now
        if self.s.embedder is not None and not self.s.stats()["vectors"]:
            raise RuntimeError(f"no vectors indexed with {self.s.embedder.name}")


def summarize(rows):
    times = sorted(r["latency_ms"] for r in rows)
    by_category = {}
    for category in [*CAT_NAMES.values(), "total"]:
        group = rows if category == "total" else [r for r in rows if r["category"] == category]
        hits = sum(r["hit"] for r in group)
        by_category[category] = {"hits": hits, "n": len(group), "recall_any@5": hits / len(group)}
    counts = Counter(r["dense_status"] for r in rows)
    return {
        "by_category": by_category,
        "p50_ms": statistics.median(times),
        "p95_ms": times[math.ceil(0.95 * len(times)) - 1],
        "deadline_fallbacks": counts["deadline"],
        "busy_fallbacks": counts["busy"],
        "dense_status": dict(counts),
    }


def run(args):
    embedder = reranker = None
    weights = Weights() if args.dense_weight is None else Weights(hybrid_dense_weight=args.dense_weight)
    if args.encoder == "bge-small":
        embedder = FastEmbedEmbedder(specific_model_path=str(args.models / "bge-small"), query_prefix=PREFIX)
    elif args.encoder == "arctic-m":
        embedder = FastEmbedEmbedder("Snowflake/snowflake-arctic-embed-m", query_prefix=PREFIX,
                                     cache_dir=str(args.models / "fastembed-cache"))
    if args.rerank_weight is not None:
        weights.rerank = args.rerank_weight
        weights.rerank_pool = 15
        reranker = FastEmbedReranker(local_files_only=True, cache_dir=str(args.models / "fastembed-cache"),
                                     providers=["CPUExecutionProvider"])

    data = json.loads(args.data.read_text())
    if len(data) != 10:
        raise ValueError("expected a 10-conversation LoCoMo fixture")
    rows = []
    for ci, item in enumerate(data):
        if args.split != "all" and (ci < 5) != (args.split == "dev"):
            continue
        units, now = units_for_conv(item["conversation"])
        start = time.perf_counter()
        conversation = []
        with tempfile.TemporaryDirectory() as root:
            adapter = Adapter(Path(root) / "memory.db", embedder, reranker, weights)
            with adapter.s:
                adapter.ingest(units, now)
                ingest_seconds = time.perf_counter() - start
                for qi, qa in enumerate(item["qa"]):
                    category = CAT_NAMES.get(int(qa["category"]))
                    gold = parse_evidence(qa.get("evidence") or [])
                    if not category or not gold:
                        continue
                    adapter.s.pool_status = None
                    previous = adapter.s._vector_future
                    t0 = time.perf_counter_ns()
                    hits = adapter.s.recall(qa["question"], scope="bench", k=5, touch=False, explain=True)
                    elapsed = (time.perf_counter_ns() - t0) / 1e6
                    ranked = [adapter.turn_ids[m.id] for m in hits]
                    conversation.append(dict(conv=ci, question_index=qi, category=category, gold=sorted(gold),
                                             ranked=ranked, hit=bool(gold.intersection(ranked)), latency_ms=elapsed,
                                             dense_status=adapter.s.dense_status(hits, previous)))
        rows.extend(conversation)
        print(f"c{ci} {sum(r['hit'] for r in conversation)}/{len(conversation)} hits; "
              f"{len(units)} turns indexed in {ingest_seconds:.2f}s", flush=True)

    splits = {args.split: summarize(rows)}
    if args.split == "all":
        splits["dev"] = summarize([r for r in rows if r["conv"] < 5])
        splits["held-out"] = summarize([r for r in rows if r["conv"] >= 5])
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    return {"encoder": args.encoder, "dense_weight": weights.hybrid_dense_weight, "rerank_weight": args.rerank_weight,
            "peak_rss_mib": rss, "splits": splits}, rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--encoder", required=True, choices=("lexical", "bge-small", "arctic-m"))
    parser.add_argument("--split", required=True, choices=("dev", "held-out", "all"))
    parser.add_argument("--rerank-weight", type=float, choices=(0.20, 0.25, 0.30))
    parser.add_argument("--dense-weight", type=float)
    parser.add_argument("--data", type=Path, default=ROOT / ".data" / "locomo10.json")
    parser.add_argument("--models", type=Path, default=MODELS)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.rerank_weight is not None and args.encoder != "bge-small":
        parser.error("the reranker candidate requires --encoder bge-small")
    if args.dense_weight is not None and not 0 <= args.dense_weight <= 1:
        parser.error("--dense-weight must be between 0 and 1")
    devices = [line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]]
    if devices != ["lo"] or os.environ.get("HF_HUB_OFFLINE") != "1" or os.environ.get("OPENBLAS_NUM_THREADS") != "1":
        parser.error("run in unshare -Urn env HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1")
    summary, rows = run(args)
    args.out.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2) + "\n")
    print(f"{summary['encoder']} dense={summary['dense_weight']} rerank={summary['rerank_weight']} "
          f"peak RSS={summary['peak_rss_mib']:.2f} MiB")
    for split, report in summary["splits"].items():
        categories = "  ".join(f"{cat} {s['hits']}/{s['n']}" for cat, s in report["by_category"].items())
        print(f"{split}: {categories}")
        print(f"  p50/p95={report['p50_ms']:.2f}/{report['p95_ms']:.2f} ms; "
              f"deadline={report['deadline_fallbacks']}, busy={report['busy_fallbacks']}; {report['dense_status']}")


if __name__ == "__main__":
    main()
