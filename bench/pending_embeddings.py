"""Run with PYTHONPATH=src taskset -c 0 python3 bench/pending_embeddings.py."""
import sqlite3
import statistics
import tempfile
import time
from pathlib import Path

from teresis.store import MemoryStore


def measure(store, label, allowed, expected):
    wall, cpu = [], []
    for trial in range(18):
        start = time.perf_counter_ns()
        used = time.process_time_ns()
        rows = store.pending_embeddings("p", allowed=allowed)
        cpu.append((time.process_time_ns() - used) / 1e6)
        wall.append((time.perf_counter_ns() - start) / 1e6)
        assert rows == [(f"{i:08}", f"Memory {i}") for i in expected]
    print(f"{label}: median wall {statistics.median(wall[3:]):.4f} ms, "
          f"CPU {statistics.median(cpu[3:]):.4f} ms")


def main():
    print("SQLite", sqlite3.sqlite_version)
    with tempfile.TemporaryDirectory() as tmp:
        store = MemoryStore(Path(tmp) / "queue.db")
        try:
            with store._write() as c:
                c.executemany(
                    "INSERT INTO memories(id,scope,content,content_hash,created_at,updated_at) "
                    "VALUES (?, 'hermes/max', ?, ?, 1, 1)",
                    ((f"{i:08}", f"Memory {i}", str(i)) for i in range(50_000)))
                c.execute("INSERT INTO pending_embeddings SELECT id, 'p' FROM memories")
            measure(store, "unfiltered", None, range(32))
            measure(store, "permitted", lambda s: s == "hermes/max", range(32))
            with store._write() as c:
                c.execute("UPDATE memories SET scope='other' WHERE id='00000000'")
            measure(store, "one denied first", lambda s: s == "hermes/max", range(1, 33))

            def touch_first(scope):
                # Simulate recall bookkeeping between the first and second pages.
                if scope == "other":
                    store._touch(["00000001"])
                return scope == "hermes/max"

            measure(store, "one denied with recall touch", touch_first, range(1, 33))
            with store._write() as c:
                c.execute("UPDATE memories SET scope='other' WHERE id < '00049000'")
            measure(store, "49k denied first", lambda s: s == "hermes/max", range(49_000, 49_032))
            measure(store, "all denied", lambda s: False, range(0))
        finally:
            store.close()


if __name__ == "__main__":
    main()
