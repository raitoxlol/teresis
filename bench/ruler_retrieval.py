"""Offline answer-span retrieval on MemoryAgentBench's two RULER-QA contexts.

Stage the Accurate_Retrieval parquet and BGE-small snapshot before isolating
the network. PyArrow is only needed for this runner, not Teresis.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import resource
import statistics
import tempfile
import time
from pathlib import Path

from locomo_production_hybrid import MODELS, PREFIX

from teresis import MemoryStore
from teresis.embed import FastEmbedEmbedder


def documents(context):
    return [doc.strip() for doc in re.split(r"(?m)^Document \d+:\n", context)[1:] if doc.strip()]


def tokens(text):
    return " ".join(re.findall(r"\w+", text.casefold()))


def run(data, model):
    from pyarrow.parquet import ParquetFile

    rows = ParquetFile(data).read().to_pylist()
    embedder = FastEmbedEmbedder(specific_model_path=str(model), query_prefix=PREFIX)
    results = {}
    for row in rows:
        source = row["metadata"]["source"]
        if source not in {"ruler_qa1_197K", "ruler_qa2_421K"}:
            continue
        docs = documents(row["context"])
        if not docs or source in results:
            raise ValueError(f"unexpected context for {source}")
        now = 1_700_000_000.0
        with tempfile.TemporaryDirectory() as root, MemoryStore(
            Path(root) / "memory.db", embedder=None, reranker=None, clock=lambda: now
        ) as store:
            for i, doc in enumerate(docs):
                store.remember(doc, scope="bench", key=f"document/{i}")
            store.embedder = embedder
            store.embed_missing()
            latencies = []
            count = hits = covered = hybrid = 0
            normalized = [f" {tokens(doc)} " for doc in docs]
            for question, answers in zip(row["questions"], row["answers"], strict=True):
                aliases = {f" {s} " for answer in answers if (s := tokens(answer))}
                count += 1
                covered += any(a in d for d in normalized for a in aliases)
                start = time.perf_counter()
                ranked = store.recall(question, scope="bench", k=5, touch=False, explain=True)
                latencies.append((time.perf_counter() - start) * 1000)
                hybrid += any("hybrid" in (m.why or {}) for m in ranked)
                hits += any(a in f" {tokens(m.content)} " for m in ranked for a in aliases)
        results[source] = dict(hits=hits, count=count, corpus_covered=covered, hybrid=hybrid,
                               p50_ms=round(statistics.median(latencies), 2))
        print(f"{source}: {json.dumps(results[source], sort_keys=True)}", flush=True)
    if len(results) != 2:
        raise ValueError("expected both MemoryAgentBench RULER-QA contexts")
    print(f"peak RSS: {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.2f} MiB")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("--model", type=Path, default=MODELS / "bge-small")
    args = parser.parse_args()
    devices = [line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]]
    if devices != ["lo"] or os.environ.get("HF_HUB_OFFLINE") != "1" or os.environ.get("OPENBLAS_NUM_THREADS") != "1":
        parser.error("run in unshare -Urn env HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1")
    run(args.data, args.model)


if __name__ == "__main__":
    main()
