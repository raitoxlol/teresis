"""Measure fresh Python agent replies and repeated private journal reads.

Run against each installed native wheel with python bench/journal_clients.py.
Use a local temporary directory on the same filesystem for both builds.
"""

import json
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from teresis.agent_store import AgentStore, Entry
from teresis.journal_memory import JournalMemory


def report(name, samples):
    print(f"{name}: {len(samples)} samples, median {statistics.median(samples):.3f} ms, "
          f"p95 {statistics.quantiles(samples, n=20, method='inclusive')[-1]:.3f} ms")


def startup(path):
    cmd = [sys.executable, "-m", "teresis", "agent", "--session", "check", "--db", str(path)]
    packet = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                         "params": {"name": "memory_sync", "arguments": {}}}) + "\n"
    times = []
    for _ in range(32):
        start = time.perf_counter_ns()
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stdin=subprocess.PIPE, text=True) as child:
            child.stdin.write(packet)
            child.stdin.flush()
            reply = child.stdout.readline()
            times.append((time.perf_counter_ns() - start) / 1e6)
            child.stdin.close()
            response = json.loads(reply)["result"]
            assert "structuredContent" in response and not response.get("isError"), response
        assert child.returncode == 0
    report("time to first memory_sync reply", times[2:])


def entry(i):
    key = "atlas/check-in" if i == 9125 else f"planner/event/{i}"
    text = (f"Travel room {i}: meet in the courtyard before the train arrives. "
            "Confirm the next steps at the front desk. ") * 2
    return Entry(key, "Atlas check in" if i == 487 else text)


def readers(path):
    with AgentStore(path) as store:
        for n in range(20):
            store.write(f"seed/{n}", [entry(i) for i in range(n * 500, (n + 1) * 500)])
        store.checkpoint()
    with JournalMemory(path) as journal:
        key = "atlas/check-in"
        hits = journal.recall(key)
        print("exact key ranked first:", bool(hits and hits[0].key == key))
        for name, read, count in (
            ("browse", lambda _: journal.browse(limit=50)[0], 50),
            ("search", lambda _: journal.recall("train", k=25), 25),
            ("different pages", lambda page: journal.browse(limit=50, offset=50 * page)[0], 50),
        ):
            times = []
            for page in range(61):
                start = time.perf_counter_ns()
                rows = read(page)
                times.append((time.perf_counter_ns() - start) / 1e6)
                assert len(rows) == count
            report(name, times[1:])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        startup(Path(folder) / "empty.agent")
        readers(Path(folder) / "planner.agent")
