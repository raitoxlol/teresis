"""Warm local resume through both host adapters with a full 1,000-check manifest."""
import json
import platform
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from teresis import MemoryStore, clients
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import Server

from switch import N, SCOPE, stats


def time_resume(store, resume):
    statements = 0

    def count(_sql):
        nonlocal statements
        statements += 1

    store._conn.set_trace_callback(count)
    try:
        assert "36 px over" in resume()
    finally:
        store._conn.set_trace_callback(None)
    samples = []
    for _ in range(N):
        start = perf_counter_ns()
        report = resume()
        samples.append((perf_counter_ns() - start) / 1e6)
        assert "36 px over" in report and "submit" not in report
    return dict(statements=statements, **stats(samples))


def run(total):
    with TemporaryDirectory() as home, MemoryStore(Path(home) / "bench.db", embedder=None, reranker=None) as store:
        for who in ("worker", "editor"):
            clients.grant(store, who, SCOPE, write=True)
        owner = store.project(SCOPE)
        editor = Server(store, SCOPE, client="editor")
        client = Server(store, SCOPE, client="worker")
        gid = owner.goal("create", outcome="Check every guide", metric="No clipping")["id"]
        checks = []
        for i in range(total):
            task = store.remember(f"Check guide number {i}", key=f"guide-{i}", scope=SCOPE).id
            editor.call_tool("memory_handoff", dict(operation="offer_review", id=task))
            owner.goal("link", id=gid, task=task, family="guide")
            for j in range(1000 // total):
                checks.append(dict(task=task, subject=f"Guide {i}", check="captions", digest="a"*64, width=360+j))
        # The worker owns only the last task. The last check is the only failure.
        client.call_tool("memory_handoff", dict(operation="accept", id=task))
        owner.goal("manifest", id=gid, release="v1", version=1, items=checks)
        check = dict(checks[-1])
        del check["task"]
        owner.goal("receipt", id=gid, release="v1", event_id="preview", origin="local",
                   observed_at=store.clock(), result="fail", measured=check["width"]+36, **check)
        provider = TeresisMemoryProvider(dict(db_path=str(store.path), scope=SCOPE, client="worker"))
        provider.initialize("bench", hermes_home=home)
        try:
            return dict(tasks=total, checks=len(checks),
                        mcp=time_resume(store, lambda: client.call_tool("memory_resume", {})[0]),
                        hermes=time_resume(provider._store, lambda: provider.prefetch("continue")))
        finally:
            provider.shutdown()


if __name__ == "__main__":
    print(json.dumps(dict(python=platform.python_version(), sqlite=sqlite3.sqlite_version, samples=N,
                          results=[run(n) for n in (2, 100)]), indent=2))
