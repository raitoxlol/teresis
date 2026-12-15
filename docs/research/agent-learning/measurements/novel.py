"""Check packets, references and access effects on synthetic local searches.

Run each checkout in its own Python process with PYTHONPATH pointing to its src,
PYTHONHASHSEED=42 and TZ=Asia/Tokyo. Pass its revision as the first argument.
The default measures 80 distinct queries. Use --frozen for measure.py's repeated
sequence, or --concurrent for two synchronized readers of one database with
MCP access credit disabled. RSS is the Linux process high-water mark in KiB.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
import json
import math
import os
from pathlib import Path
import platform
import random
import resource
import sqlite3
import statistics
from tempfile import TemporaryDirectory
from threading import Barrier
import time

from measure import NOW, QUERIES, ROWS, RUNS, SCOPE, digest, records
from teresis import MemoryStore
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import Server


def novel_queries():
    rng = random.Random(834)
    words = sorted({word.strip(".") for row in islice(records(), 100) for word in row["content"].split()[4:]})
    prompts = ["How should we handle " + " and ".join(rng.sample(words, rng.choice([2, 3, 4]))) + "?"
               for _ in range(80)]
    if len(set(prompts)) != len(prompts):
        raise RuntimeError("Repeated prompt")
    return prompts


def measure(call, prompts, warmup, barrier):
    times, outputs, details = [], [], []
    for prompt in [*warmup, *prompts]:
        if barrier:
            barrier.wait(timeout=60)
        start = time.perf_counter_ns()
        text, data = call(prompt)
        times.append((time.perf_counter_ns() - start) / 1e6)
        outputs.append(digest(text))
        if hasattr(data, "to_dict"):
            data = data.to_dict()
        details.append(digest(json.dumps(data, sort_keys=True)))
    samples = times[len(warmup):]
    return {
        "sequence_sha256": digest("".join(outputs[len(warmup):])),
        "details_including_warmup_sha256": digest("".join(details)),
        "empty": outputs.count(digest("")),
        "median_ms": round(statistics.median(samples), 3),
        "p95_ms": round(sorted(samples)[math.ceil(0.95 * len(samples)) - 1], 3),
        "samples_ms": [round(x, 3) for x in samples],
    }


def experiment(folder, args):
    db = folder / "bench.db"
    prompts = [QUERIES[i % len(QUERIES)] for i in range(RUNS)] if args.frozen else novel_queries()
    warmup = [QUERIES[0], *QUERIES] if args.frozen else []
    result = {
        "revision": args.revision,
        "mode": "frozen" if args.frozen else "concurrent" if args.concurrent else "novel",
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "rows": ROWS,
        "warmups": len(warmup),
        "queries": len(prompts),
        "queries_sha256": digest(json.dumps(prompts)),
    }
    with MemoryStore(db, embedder=None, reranker=None, clock=lambda: NOW) as store:
        start = time.perf_counter()
        if store.import_(records()) != ROWS:
            raise RuntimeError("Incomplete import")
        result["import_rows_per_second"] = round(ROWS / (time.perf_counter() - start), 2)

    provider = TeresisMemoryProvider(
        {"client": "", "db_path": str(db), "scope": SCOPE, "capture_turns": True}
    )
    provider.initialize("test-session", hermes_home=str(folder), agent_identity="main")

    def hermes(q):
        text = provider.prefetch(q)
        if provider._last_error:
            raise RuntimeError(provider._last_error)
        return text, provider._last_packet

    try:
        provider._store.clock = lambda: NOW
        with MemoryStore(db, embedder=None, reranker=None, clock=lambda: NOW) as store:
            server = Server(store, default_scope=SCOPE)

            def mcp(q):
                return server.call_tool("memory_context", {
                    "query": q, "budget_tokens": 1200, "include_references": True
                })

            if args.concurrent:
                server.touch = False
                barrier = Barrier(2)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    runs = {name: pool.submit(measure, call, prompts, warmup, barrier)
                            for name, call in (("hermes", hermes), ("mcp", mcp))}
                    result.update({name: run.result() for name, run in runs.items()})
            else:
                result["hermes"] = measure(hermes, prompts, warmup, None)
                result["mcp"] = measure(mcp, prompts, warmup, None)
            effects = [tuple(row) for row in store._conn.execute(
                "SELECT id,access_count,accessed_at FROM memories ORDER BY id"
            )]
            result["accesses"] = sum(count for _, count, _ in effects)
            result["access_sha256"] = digest(json.dumps(effects))
    finally:
        provider.shutdown()
    result["peak_rss_kib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--concurrent", action="store_true")
    mode.add_argument("--frozen", action="store_true")
    for key in list(os.environ):
        if key.startswith("TERESIS_"):
            del os.environ[key]
    with TemporaryDirectory() as directory:
        os.environ["HOME"] = os.environ["HERMES_HOME"] = directory
        print(json.dumps(experiment(Path(directory), parser.parse_args())))
