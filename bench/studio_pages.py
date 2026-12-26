"""In a disposable checkout, run git show d1da2b9:src/teresis/ui.py > before_ui.py
then PYTHONPATH=src python3 bench/studio_pages.py.
"""

import importlib.util
import sqlite3
import statistics
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from teresis import MemoryStore, schema, ui

INSERT = """INSERT INTO memories(id, scope, content, content_hash, created_at, updated_at)
            VALUES (?, 'global', ?, ?, ?, ?)"""
STUDIO = {"page": "1", "limit": "20", "offset": "0", "kind": "", "q": ""}
CASES = [
    ("memories", {"page": "1"}),
    ("timeline", {"page": "1"}),
    ("memories", dict(STUDIO, active="1")),
    ("memories", STUDIO),
    ("timeline", STUDIO),
    ("memories", dict(STUDIO, active="1", scope="global")),
    ("timeline", dict(STUDIO, scope="global")),
    ("memories", dict(STUDIO, active="1", kind="fact", q="memory 99")),
    ("timeline", dict(STUDIO, kind="fact", q="memory 99")),
]


def measure(path, indexes, api):
    with patch.object(schema, "_READ_INDEXES", indexes):
        store = MemoryStore(path, embedder=None)
    conn = store._conn
    writes = []
    for start in range(0, 100_000, 10_000):
        rows = [(str(i), f"memory {i}", str(i), i, i) for i in range(start, start + 10_000)]
        begin = time.perf_counter()
        conn.execute("BEGIN")
        conn.executemany(INSERT, rows)
        conn.commit()
        writes.append((time.perf_counter() - begin) * 1000)
    size = conn.execute("PRAGMA page_count").fetchone()[0] * conn.execute("PRAGMA page_size").fetchone()[0]
    print(f"{path.name}: {size:,} bytes, median insert 10k {statistics.median(writes):.2f} ms")
    results = []
    for endpoint, params in CASES:
        samples = []
        for _ in range(10):
            begin = time.perf_counter()
            page = api._list_items(store, "/api/" + endpoint, params)
            samples.append((time.perf_counter() - begin) * 1000)
        results.append(page)
        print(endpoint, params, f"{statistics.median(samples[1:]):.2f} ms")
    updates = []
    for start in range(0, 100_000, 10_000):
        begin = time.perf_counter()
        conn.execute("BEGIN")
        conn.execute("UPDATE memories SET updated_at = updated_at + 1 WHERE rowid BETWEEN ? AND ?",
                     (start + 1, start + 10_000))
        conn.commit()
        updates.append((time.perf_counter() - begin) * 1000)
    print(f"median timestamp update 10k {statistics.median(updates):.2f} ms")
    store.close()
    return results


if __name__ == "__main__":
    print("SQLite", sqlite3.sqlite_version)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        old = {k: v for k, v in schema._READ_INDEXES.items() if not k.startswith("ix_mem_studio_")}
        spec = importlib.util.spec_from_file_location("teresis.old_ui", "before_ui.py")
        baseline = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(baseline)
        before = measure(root / "before.db", old, baseline)
        after = measure(root / "after.db", schema._READ_INDEXES, ui)
        assert before == after
        begin = time.perf_counter()
        upgraded = MemoryStore(root / "before.db", embedder=None)
        print(f"upgrade open {(time.perf_counter() - begin) * 1000:.2f} ms")
        upgraded.close()
