"""In a disposable checkout, run git show d1da2b9:src/teresis/ui.py > before_ui.py
then PYTHONPATH=src python3 bench/studio_pages.py.
"""

import importlib.util
import sqlite3
import statistics
import tempfile
import time
from pathlib import Path

from teresis import MemoryStore, ui


def compare(store, baseline, label, **filters):
    params = dict(page="1", limit="20", offset="0", kind="", q="") | filters
    if not params.get("scope"):
        traces = [[], []]
        try:
            for api, trace in zip((baseline, ui), traces):
                store._conn.set_trace_callback(trace.append)
                api._list_items(store, "/api/timeline", params)
        finally:
            store._conn.set_trace_callback(None)
        assert traces[0] == traces[1], label
    samples = [[], []]
    for repeat in range(10):
        pages = []
        for i in (repeat % 2, 1 - repeat % 2):
            api = (baseline, ui)[i]
            start = time.perf_counter()
            pages.append(api._list_items(store, "/api/timeline", params))
            if repeat:
                samples[i].append((time.perf_counter() - start) * 1000)
        assert pages[0] == pages[1]
    print(label, *(f"{statistics.median(times):.2f} ms" for times in samples))


def measure(store, baseline):
    conn = store._conn
    conn.execute("BEGIN")
    conn.executemany("""
        INSERT INTO memories(id, scope, content, content_hash, created_at, updated_at)
        VALUES (?, 'global', ?, ?, ?, ?)
    """, ((str(i), f"memory {i}", str(i), i, i) for i in range(100_000)))
    conn.commit()
    compare(store, baseline, "global", scope="global")
    compare(store, baseline, "all")
    compare(store, baseline, "API 100", limit="100")
    compare(store, baseline, "filtered", kind="fact", q="memory 99")
    conn.execute("UPDATE memories SET scope='other' WHERE rowid % 10=0")
    compare(store, baseline, "mixed global", scope="global")
    compare(store, baseline, "mixed all", scope="")
    conn.execute("ANALYZE")
    compare(store, baseline, "mixed global analyzed", scope="global")
    conn.execute("UPDATE memories SET superseded_by='1' WHERE id='99998'")
    compare(store, baseline, "with history", scope="global")


if __name__ == "__main__":
    print("SQLite", sqlite3.sqlite_version)
    spec = importlib.util.spec_from_file_location("teresis.old_ui", "before_ui.py")
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    with tempfile.TemporaryDirectory() as directory:
        with MemoryStore(Path(directory) / "studio.db", embedder=None, clock=lambda: 1_700_000_000) as store:
            measure(store, baseline)
