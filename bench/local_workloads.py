"""Measure local memory operations with synthetic records and no model downloads.

Run from the checkout with PYTHONPATH=src python bench/local_workloads.py.
Use --case project, concurrent, digest, templates, conflicts, transfer, backfill or vectors for the other workloads.
Each case creates a temporary store. Timings exclude setup and one warm-up.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import platform
import sqlite3
import statistics
import string
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

from teresis import MemoryStore, Weights, dream, embed, review, sync
from teresis.text import estimate_tokens

SCOPE = "project/atlas"


def timed(fn, repeats, *, prepare=None):
    times, cpu = [], []
    for i in range(repeats + 1):
        if prepare:
            prepare()
        start = time.perf_counter()
        start_cpu = time.process_time()
        result = fn()
        if i:
            cpu.append((time.process_time() - start_cpu) * 1000)
            times.append((time.perf_counter() - start) * 1000)
    return result, {"median_ms": round(statistics.median(times), 3),
                    "median_cpu_ms": round(statistics.median(cpu), 3)}


def records(n, case):
    tenants = itertools.product(string.ascii_lowercase, repeat=6)
    for i in range(n):
        scope = SCOPE
        kind = "fact"
        key = None
        if case in ("project", "concurrent"):
            key = f"station.{i}"
            text = f"Station {i} has {i % 12 + 1} electric wagons for sample transport."
        elif case == "vectors":
            text = f"Station {i}"
        elif case == "templates":
            tenant = "acme" + "".join(next(tenants)) + "x"
            text = ("Deploy the nightly backup job to the staging cluster after verifying "
                    f"database migrations for tenant {tenant}.")
        elif case == "conflicts":
            text = f"Queued Atlas server status changed last night to build {i}"
        elif case in ("backfill", "transfer"):
            scope = "project/red" if i % 100 == 0 else SCOPE
            text = f"Note {i}: " + "a small note from a user about their settings. " * 4
        else:
            kind = "episode" if i % 5 else ("candidate" if i % 100 == 0 else "fact")
            text = f"Atlas build {i} finished on runner {i % 19}. "
            if kind == "episode":
                text += "Review the build output and the deployment logs. " * 4
            elif kind == "fact":
                key = f"build.{i}"
        yield {
            "id": f"mem{i:06}", "scope": scope, "kind": kind, "key": key,
            "content": text, "created_at": 1_700_000_000 + i,
        }


def reads(store, n, repeats):
    anchor = f"mem{n // 2:06}"
    block = store.context(SCOPE, budget_tokens=120)
    touches = sum(row["access_count"] for row in store.export())
    _, context = timed(lambda: store.context(SCOPE, budget_tokens=120), repeats)
    neighbors, timeline = timed(lambda: store.timeline(anchor), repeats)
    queue, review_time = timed(lambda: review.queue(store), repeats)
    for i in range(6):
        store.set_block(f"guide{i}", f"Project guide {i}. " + "Keep the build reproducible. " * 12, scope=SCOPE)
    pinned = store.context(SCOPE, budget_tokens=120)
    return {
        "context": context, "timeline": timeline, "review": review_time,
        "context_tokens": estimate_tokens(block) if block else 0,
        "context_records": block.count("(id mem"), "context_accesses": touches,
        "pinned_context_tokens": estimate_tokens(pinned) if pinned else 0,
        "timeline_ids": [m.id for m in neighbors], "review_rows": len(queue),
    }


def project_reads(store, n, repeats):
    project = store.project(SCOPE)
    mid = store.remember("Hesperides ballroom opens at noon.", scope=SCOPE, key="ballroom").id
    store.remember("Hesperides ballroom opens at 4 pm.", scope="global", pinned=True)
    result, single = timed(lambda: project.ask("Hesperides"), repeats)
    if [r["id"] for r in result["items"]] != [mid]:
        raise ValueError("exact project answer changed")
    result, broad = timed(lambda: project.ask("electric wagons"), repeats)
    if result["status"] != "found" or len(result["items"]) != 5:
        raise ValueError("broad answer changed")
    overview, resume = timed(project.resume, repeats)
    if overview["highlights"][0]["id"] != mid:
        raise ValueError("newest highlight missing")

    mark, save = timed(lambda: project.checkpoint("departure"), repeats,
                       prepare=lambda: project.drop_checkpoint("departure"))
    if mark["size"] != n + 1:
        raise ValueError("unexpected checkpoint size")
    store.update(mid, "Hesperides ballroom opens at 1 pm.")
    store.update("mem000001", pinned=True)
    store.forget("mem000002")
    store.remember("The return ferry leaves at 6 pm.", scope=SCOPE)
    report, changes = timed(lambda: project.changes("departure"), repeats)
    if report["counts"] != {"added": 1, "revised": 1, "edited": 1, "unavailable": 1}:
        raise ValueError(f"unexpected changes: {report['counts']}")
    return {"ask_single": single, "ask_common": broad, "resume": resume,
            "checkpoint": save, "changes": changes, "counts": report["counts"]}


def maintenance(store, case, repeats):
    store.dismiss_conflict("mem001999", "mem001998")
    if case in ("digest", "templates"):
        result, metrics = timed(lambda: dream.digest(store, scope=SCOPE, limit=20), repeats)
    else:
        result, metrics = timed(lambda: store.conflicts(SCOPE, limit=20), repeats)
    normalized = json.dumps(result, sort_keys=True).replace(str(store.path.resolve()), "fixture.db")
    metrics["sha256"] = hashlib.sha256(normalized.encode()).hexdigest()
    if sys.platform.startswith("linux"):
        import resource

        metrics["peak_process_mib"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 2)
    return metrics


def transfer(store, repeats):
    def encode():
        return sync._payload(store, ["project/red"])

    data, metrics = timed(encode, repeats)
    tracemalloc.start()
    try:
        if encode() != data:
            raise ValueError("scoped payload changed between runs")
        metrics["peak_python_mib"] = round(tracemalloc.get_traced_memory()[1] / 1024**2, 3)
    finally:
        tracemalloc.stop()
    metrics.update(records=data.count(b"\n"), sha256=hashlib.sha256(data).hexdigest())
    return metrics


def backfill(store, repeats):
    class Local:
        name = "synthetic"

        def embed(self, texts):
            return [[1.0, 0.25]] * len(texts)

    def clear():
        with store.transaction() as conn:
            conn.execute("DELETE FROM vectors")

    store.embedder = Local()
    count, metrics = timed(store.embed_missing, repeats, prepare=clear)
    return {**metrics, "vectors": count}


def concurrent_writes(store, n, repeats):
    """Time an independent editor while a checkpoint scans a different project."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    project = store.project(SCOPE)
    started = Event()
    saves, edits = [], []

    def signal():
        if not started.is_set():
            started.set()
        return 0

    def edit(text):
        if not started.wait(30):
            raise TimeoutError("checkpoint did not start")
        start = time.perf_counter()
        editor.set_block("status", text, scope="project/other")
        return (time.perf_counter() - start) * 1000

    with (
        MemoryStore(store.path, embedder=None, reranker=None, clock=store.clock) as editor,
        ThreadPoolExecutor(1) as pool,
    ):
        for i in range(repeats + 1):
            text = f"Shipment {i} left the depot."
            started.clear()
            job = pool.submit(edit, text)
            # Use SQLite's execution progress to start the editor, independent of machine speed.
            store._conn.set_progress_handler(signal, 1000)
            try:
                start = time.perf_counter()
                mark = project.checkpoint("loading")
                elapsed = (time.perf_counter() - start) * 1000
                if not started.is_set():
                    raise ValueError("checkpoint too small to start the editor")
            finally:
                store._conn.set_progress_handler(None, 0)
                started.set()
            edit_ms = job.result()
            if mark["size"] != n or store.get_block("status", scope="project/other")["content"] != text:
                raise ValueError("missing checkpoint member or lost edit")
            project.drop_checkpoint("loading")
            if i:
                saves.append(elapsed)
                edits.append(edit_ms)

    return {"checkpoint_ms": round(statistics.median(saves), 3),
            "editor_ms": round(statistics.median(edits), 3)}


def vector_reads(store, n, repeats):
    """Time vector retrieval alone. The best matches are in the final batch."""
    query = [1.0] + [0.0] * 255

    class Local:
        name = "synthetic"

        def embed(self, texts):
            return [query] * len(texts)

    store.embedder = Local()
    store.w = Weights(fts=0, trigram=0, vector=1, entity_hop=0, neighbor=0, recency=0)
    blobs = [embed.pack([1.0, i / 10, *query[2:]]) for i in range(64)]
    with store.transaction() as conn:
        conn.executemany("INSERT INTO vectors(memory_id,model,vec) VALUES(?,?,?)",
                         ((f"mem{i:06}", Local.name, blobs[min(63, n - 1 - i)]) for i in range(n)))

    def recall():
        hits = store.recall("departure", scope=SCOPE, inherit=False, k=5, touch=False)
        if [m.id for m in hits] != [f"mem{n - 1 - i:06}" for i in range(5)]:
            raise ValueError("vector winners changed")

    _, metrics = timed(recall, repeats)
    tracemalloc.start()
    try:
        recall()
        metrics["peak_python_mib"] = round(tracemalloc.get_traced_memory()[1] / 1024**2, 3)
    finally:
        tracemalloc.stop()
    return {**metrics, "dimensions": len(query), "numpy": "numpy" in sys.modules}


def run(n, case, repeats):
    with tempfile.TemporaryDirectory() as tmp, MemoryStore(
        Path(tmp) / "test.db", embedder=None, reranker=None, clock=lambda: 1_800_000_000
    ) as store:
        store.import_(records(n, case))
        if case == "reads":
            results = reads(store, n, repeats)
        elif case == "project":
            results = project_reads(store, n, repeats)
        elif case == "concurrent":
            results = concurrent_writes(store, n, repeats)
        elif case == "transfer":
            results = transfer(store, repeats)
        elif case == "vectors":
            results = vector_reads(store, n, repeats)
        elif case == "backfill":
            results = backfill(store, repeats)
        else:
            results = maintenance(store, case, repeats)
        return {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
                "rows": n, "case": case, "repeats": repeats, **results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    cases = ("reads", "project", "concurrent", "digest", "templates", "conflicts", "transfer", "backfill", "vectors")
    parser.add_argument("--case", choices=cases, default="reads")
    parser.add_argument("--rows", type=int)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.rows is None:
        args.rows = 2000 if args.case in ("conflicts", "templates") else 20_000
    if args.rows < 100 or args.repeats < 1:
        parser.error("use at least 100 rows and 1 repeat")
    print(json.dumps(run(args.rows, args.case, args.repeats), indent=2))
