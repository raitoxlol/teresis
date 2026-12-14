"""Local adapter timing. No model outputs or task success claims."""
import json
import math
import platform
import sqlite3
import statistics
import tempfile
from pathlib import Path
from time import perf_counter_ns, process_time_ns

from teresis import MemoryStore, clients, goal_runner
from teresis.mcp import Server

SCOPE = "project/atlas"
N = 250


def elapsed(fn, timer=perf_counter_ns):
    start = timer()
    result = fn()
    return (timer() - start)/1e6, result


def stats(samples):
    return {"median_ms": round(statistics.median(samples), 4),
            "p95_ms": round(sorted(samples)[math.ceil(.95*len(samples))-1], 4)}


def run(path):
    with MemoryStore(path, embedder=None, reranker=None) as store:
        owner = store.project(SCOPE)
        for client in ("editor", "worker"):
            clients.grant(store, client, SCOPE, write=True)
        editor = Server(store, SCOPE, client="editor")
        gid = owner.goal("create", outcome="Check guide previews", learning=True)["id"]
        for i in range(2):
            task = store.remember(f"Review guide {i}", key=f"guide-{i}", scope=SCOPE).id
            editor.call_tool("memory_handoff", dict(operation="offer_review", id=task))
            owner.goal("link", id=gid, task=task, family="guide")
            source = store.remember(f"Layout verdict {i}", key=f"verdict-{i}", scope=SCOPE).id
            owner.goal("choice", id=gid, family="guide", facet="layout", task=f"draft-{i}",
                       event_id=str(i), selected="single column", alternative="grid", source=source)
        cpu, tick = elapsed(lambda: goal_runner.tick(owner), process_time_ns)
        owner.goal("approve", id=gid, proposal=tick["proposals"][0])
        worker = store.project(SCOPE, client="worker")
        warm = lambda: worker.goal_context(gid, family="guide", task=task, budget=300)
        assert warm()["text"]
        samples = [elapsed(warm)[0] for _ in range(N)]
        pairs = []
        for i in range(N):
            enabled = {}
            for state in (i % 2 == 0, i % 2 == 1):
                owner.goal("settings", delivery=state)
                ms, report = elapsed(worker.resume)
                assert bool(report.get("guidance")) == state
                enabled[state] = ms
            pairs.append(enabled)
        def receive():
            owner.goal("schedule", id=gid, event_id="check", due=store.clock(), reason="Review captions")
            goal_runner.tick(owner)
            assert worker.resume()["goals"][0]["followups"]
        ready = elapsed(receive)[0]
        edit = elapsed(lambda: owner.goal("steer", id=gid, task=task, version=1, brief="Print edition"))[0]

    with MemoryStore(path, embedder=None, reranker=None) as fresh:
        ms, result = elapsed(fresh.project(SCOPE, client="worker").resume)
        assert result["next"]["id"] != task
    return {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version, "pairs": N,
            "context": stats(samples), "resume_enabled": stats([r[True] for r in pairs]),
            "resume_disabled": stats([r[False] for r in pairs]),
            "paired_overhead": stats([r[True]-r[False] for r in pairs]),
            "first_tick_cpu_ms": round(cpu, 3), "schedule_to_visible_ms": round(ready, 3),
            "steer_ms": round(edit, 3), "first_resume_after_reopen_ms": round(ms, 3)}


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        print(json.dumps(run(Path(folder) / "bench.db"), indent=2))
