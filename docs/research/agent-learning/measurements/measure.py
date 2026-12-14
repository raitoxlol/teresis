"""Measure two local Teresis paths against one reproducible synthetic project.

Use a fresh working directory for the two profile files. See ../performance.md.
"""
import cProfile
import hashlib
import json
import math
import os
import platform
import pstats
import random
import statistics
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from teresis import MemoryStore
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import Server
from teresis.text import estimate_tokens

ROWS = int(os.environ.get("ROWS", 10000))
RUNS = int(os.environ.get("RUNS", 100))
SCOPE = "project/atlas"
NOW = 1800000000
QUERIES = (
    "How do I fix checkout rounding in Atlas?",
    "Which typography did we pick for the dashboard?",
    "What did we try for the inventory import?",
    "Which style do we use on mobile?",
    "checkout retries",
    "Which template handles invoices?",
    "What caused the old sidebar layout to fail?",
    "When did the team rotate report formats?",
    "Which library powers the animation?",
    "How does the billing worker handle refunds?",
)


def records():
    rng = random.Random(110)
    topics = (
        "checkout rounding dashboard typography inventory import mobile style retries "
        "template invoices sidebar layout format library animation billing worker refunds "
        "design motion test page search meeting launch today color brush sample zone chart "
        "route flow copy benchmark indexing cache revision docs token latency upload write "
        "terminal slot"
    ).split()
    kinds = ("episode", "preference", "lesson", "fact", "episode")
    for i in range(ROWS):
        yield {
            "id": f"row{i:08}",
            "scope": SCOPE,
            "kind": kinds[i % len(kinds)],
            "created_at": NOW - ROWS + i,
            "content": f"Atlas case {i} reviewed " + " ".join(rng.sample(topics, 5)) + ".",
        }


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def measure(name, query):
    start = time.perf_counter_ns()
    query(QUERIES[0])
    first_ms = (time.perf_counter_ns() - start) / 1e6
    warmup = {q: digest(query(q)) for q in QUERIES}
    times, lengths, sequence = [], [], []
    for i in range(RUNS):
        q = QUERIES[i % len(QUERIES)]
        start = time.perf_counter_ns()
        text = query(q)
        times.append((time.perf_counter_ns() - start) / 1e6)
        lengths.append(estimate_tokens(text))
        sequence.append(digest(text))
        # MCP records reads. Later answers can change order as access counts grow.
        if name == "hermes" and sequence[-1] != warmup[q]:
            raise RuntimeError(f"Unstable prefetch for {q!r}")

    with cProfile.Profile() as profiler:
        for q in QUERIES:
            query(q)
    with Path(f"{name}-profile.txt").open("x", encoding="utf-8") as out:
        stats = pstats.Stats(profiler, stream=out).strip_dirs()
        stats.sort_stats("cumulative").print_stats(35)
        stats.sort_stats("time").print_stats(25)
    return {
        "first_ms": round(first_ms, 2),
        "warm_p50_ms": round(statistics.median(times), 2),
        "warm_p95_ms": round(sorted(times)[math.ceil(.95 * RUNS) - 1], 2),
        "mean_estimated_tokens": sum(lengths) / len(lengths),
        "warmup_outputs": warmup,
        "sequence_sha256": digest("".join(sequence)),
        "samples_ms": [round(x, 3) for x in times],
    }


def main():
    if min(ROWS, RUNS) < 1:
        raise ValueError("ROWS and RUNS must be positive")
    for key in list(os.environ):
        if key.startswith("TERESIS_"):
            del os.environ[key]
    with TemporaryDirectory() as folder:
        os.environ["HOME"] = os.environ["HERMES_HOME"] = folder
        db = Path(folder) / "bench.db"
        data = {
            "python": platform.python_version(),
            "rows": ROWS,
            "runs_per_path": RUNS,
            "queries": len(QUERIES),
        }
        with MemoryStore(db, embedder=None, reranker=None, clock=lambda: NOW) as store:
            if store.import_(records()) != ROWS:
                raise RuntimeError("Incomplete import")
        provider = TeresisMemoryProvider(
            {"client": "", "db_path": str(db), "scope": SCOPE, "capture_turns": True}
        )
        provider.initialize("test-session", hermes_home=folder, agent_identity="main")
        try:
            provider._store.clock = lambda: NOW
            data["hermes"] = measure("hermes", provider.prefetch)
        finally:
            provider.shutdown()
        with MemoryStore(db, embedder=None, reranker=None, clock=lambda: NOW) as store:
            server = Server(store, default_scope=SCOPE)
            data["mcp"] = measure(
                "mcp",
                lambda q: server.call_tool("memory_context", {"query": q, "budget_tokens": 1200})[0],
            )
        print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
