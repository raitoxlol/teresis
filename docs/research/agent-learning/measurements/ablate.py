"""Cost of two existing MCP options on the same synthetic corpus.

These controls change semantics. Never treat this experiment as a release benchmark.
"""
from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import random
import shutil
import statistics
from tempfile import TemporaryDirectory
import time

from measure import NOW, QUERIES, ROWS, RUNS, SCOPE, digest, records
from teresis import MemoryStore, Weights
from teresis.mcp import Server
from teresis.text import estimate_tokens


def experiment(folder, seed):
    variants = ("default", "no_hops", "no_background", "neither")
    source = folder / "source.db"
    with MemoryStore(source, embedder=None, reranker=None, clock=lambda: NOW) as store:
        if store.import_(records()) != ROWS:
            raise RuntimeError("Incomplete import")

    rng = random.Random(seed)
    times = {name: [] for name in variants}
    answers = {name: [] for name in variants}
    tokens = {name: [] for name in variants}
    with ExitStack() as stack:
        servers = {}
        for name in variants:
            path = folder / f"{name}.db"
            shutil.copyfile(source, path)
            weights = Weights()
            if name in ("no_hops", "neither"):
                weights.entity_hop = 0
            store = stack.enter_context(MemoryStore(
                path, weights=weights, embedder=None, reranker=None, clock=lambda: NOW
            ))
            servers[name] = Server(store, default_scope=SCOPE)
        warmup = [QUERIES[0], *QUERIES]
        for i in range(-len(warmup), RUNS):
            q = warmup[i] if i < 0 else QUERIES[i % len(QUERIES)]
            for name in rng.sample(variants, len(variants)):
                options = {"query": q, "budget_tokens": 1200}
                if name in ("no_background", "neither"):
                    options["include_background"] = False
                start = time.perf_counter_ns()
                text = servers[name].call_tool("memory_context", options)[0]
                elapsed = (time.perf_counter_ns() - start) / 1e6
                if i >= 0:
                    times[name].append(elapsed)
                    answers[name].append(digest(text))
                    tokens[name].append(estimate_tokens(text))
    results = {"seed": seed, "rows": ROWS, "samples_per_variant": RUNS}
    for name in variants:
        results[name] = {
            "p50_ms": round(statistics.median(times[name]), 2),
            "p95_ms": round(sorted(times[name])[math.ceil(.95 * RUNS) - 1], 2),
            "sequence_sha256": digest("".join(answers[name])),
            "different_from_default": sum(a != b for a, b in zip(answers[name], answers["default"])),
            "mean_estimated_tokens": statistics.mean(tokens[name]),
        }
    return results


if __name__ == "__main__":
    for key in list(os.environ):
        if key.startswith("TERESIS_"):
            del os.environ[key]
    for seed in (11, 17, 23):
        with TemporaryDirectory() as directory:
            os.environ["HOME"] = os.environ["HERMES_HOME"] = directory
            print(json.dumps(experiment(Path(directory), seed)), flush=True)
