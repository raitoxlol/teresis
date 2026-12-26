"""Compare grant checks on one queue. PYTHONPATH=src taskset -c 0 python3 bench/pending_hermes.py"""
import statistics
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from teresis import clients
from teresis.hermes import _CaptureIndexer
from teresis.store import MemoryStore


def measure(store, worker, first, label, step=1):
    times = [[], []]
    expected = [f"{i:08}" for i in range(first, min(first + 32 * step, 50_000), step)]
    for trial in range(18):
        for index in (trial % 2, 1 - trial % 2):
            predicate = (worker._allowed, worker._queue_filter)[index]
            start = time.perf_counter_ns()
            rows = store.pending_embeddings("p", allowed=predicate(store))
            times[index].append((time.perf_counter_ns() - start) / 1e6)
            assert [mid for mid, _ in rows] == expected
    print(label, *(round(statistics.median(t[3:]), 4) for t in times))


def main():
    with TemporaryDirectory() as tmp, closing(MemoryStore(Path(tmp) / "q.db")) as store:
        clients.grant(store, "runner", "hermes/max", write=True)
        worker = _CaptureIndexer.__new__(_CaptureIndexer)
        worker.client = "runner"
        worker.read_scopes = ["hermes/max"]
        with store._write() as c:
            c.executemany(
                "INSERT INTO memories(id,scope,content,content_hash,created_at,updated_at) "
                "VALUES (?, 'hermes/max', ?, ?, 1, 1)",
                ((f"{i:08}", f"Memory {i}", str(i)) for i in range(50_000)))
            c.execute("INSERT INTO pending_embeddings SELECT id, 'p' FROM memories")
        print("Median ms, uncached and per-read cache")
        for count in (0, 1, 49_000, 50_000):
            with store._write() as c:
                c.execute("UPDATE memories SET scope='hermes/other' WHERE id<?", [f"{count:08}"])
            measure(store, worker, count, f"{count} denied")
        with store._write() as c:
            c.execute("UPDATE memories SET scope='hermes/other/' || id")
        measure(store, worker, 50_000, "unique denied")
        with store._write() as c:
            c.execute("UPDATE memories SET scope=CASE WHEN id % 2=0 THEN 'hermes/other' ELSE 'hermes/max' END")
        measure(store, worker, 1, "alternating", step=2)


if __name__ == "__main__":
    main()
