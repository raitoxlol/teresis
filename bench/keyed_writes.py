"""Run with PYTHONPATH=src python bench/keyed_writes.py 100 100000 1000000."""

import statistics
import sys
import tempfile
import time
from pathlib import Path

from teresis import MemoryStore
from teresis.text import content_hash


def seed(n):
    for i in range(n):
        text = f"{'Project' if i % 10 == 0 else 'Account'} {i} prefers weekly delivery on Monday"
        yield str(i), f"account.{i}", text, content_hash(text), i, i


def measure(path, n):
    with MemoryStore(path, embedder=None, reranker=None) as store:
        # Bulk setup only. Keep the regular indexes and FTS triggers enabled.
        with store._write() as conn:
            conn.executemany(
                "INSERT INTO memories(id,scope,kind,key,content,content_hash,created_at,updated_at)"
                " VALUES (?,'global','fact',?,?,?,?,?)", seed(n))
        previous = store.remember("Project color amber", key="color")
        for label, template, expected in [
            ("new", "Project region {}", "created"),
            ("update", "Project color {}", "superseded"),
            ("correction", "Project delivery now goes to route {} on Friday", "superseded"),
            ("duplicate", "Project delivery now goes to route be on Friday", "duplicate"),
            ("control", "Project uses alternate shipping provider{}", "superseded"),
        ]:
            samples = []
            for i in range(31):
                key = f"region.{i}" if label == "new" else "color"
                replaces = previous.id if label == "correction" else None
                content = template.format(chr(97 + i // 26) + chr(97 + i % 26))
                start = time.perf_counter_ns()
                previous = store.remember(content, key=key, replaces=replaces)
                samples.append((time.perf_counter_ns() - start) / 1e6)
                assert previous.status == expected, previous
            print(n, label, round(statistics.median(samples), 3), "ms median", flush=True)
    with MemoryStore(path, embedder=None, reranker=None) as store:
        history = store.history(scope="global", key="color")
        assert len(history) == 94 and history[-1].id == previous.id


if __name__ == "__main__":
    for size in sys.argv[1:]:
        with tempfile.TemporaryDirectory() as directory:
            measure(Path(directory) / "store.db", int(size))
