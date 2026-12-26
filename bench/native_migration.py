"""Compare the same current facts via portable, accelerated and standalone recall.

Run with PYTHONPATH=src on a native install. No user database or network needed.
"""
import argparse
import json
import random
import statistics
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from teresis import MemoryStore, classical
from teresis.mmap_migrate import migrate_facts
from teresis.mmap_store import MmapStore


def trial(n, rounds):
    rng = random.Random(99)
    scope = "project/sample"
    rows = [dict(id=str(i), scope=scope, kind="fact",
                 content=f"Account ticket {rng.getrandbits(48):012x} moved to team {i%20} region {i%9} deadline Friday",
                 created_at=1700000000+i, updated_at=1700000000+i) for i in range(n)]
    questions = []
    for kind in ("id", "typo", "broad"):
        for _ in range(rounds + 1):
            text = rng.choice(rows)["content"]
            key = text.split()[2]
            query = {"id": key, "typo": key[:5]+"x"+key[6:], "broad": "account ticket region Friday"}[kind]
            questions.append((kind, query, text))

    with tempfile.TemporaryDirectory() as folder:
        db = Path(folder) / "memory.db"
        target = db.with_suffix(".teresis")
        with MemoryStore(db, embedder=None, reranker=None) as store:
            store.import_(rows)
        start = time.perf_counter()
        report = migrate_facts(db, target, scope)
        if report["facts"] != n or not report["verified"]:
            raise RuntimeError("incomplete migration")
        print(json.dumps({"rows": n, "copy_seconds": time.perf_counter()-start}), flush=True)

        def measure(label, recall):
            times = {}
            results = []
            found = {"id": 0, "typo": 0}
            for kind, query, expected in questions:
                start = time.perf_counter_ns()
                hits = recall(query)
                elapsed = (time.perf_counter_ns() - start) / 1e6
                results.append(hits)
                if kind in times and kind in found:
                    found[kind] += expected in hits
                times.setdefault(kind, []).append(elapsed)
            print(json.dumps({"path": label, "first_id_ms": times["id"][0], "hits": found,
                              "median_ms": {k: statistics.median(v[1:]) for k, v in times.items()}}), flush=True)
            return results

        def scoped(q):
            return [m.content for m in store.recall(q, scope=scope, inherit=False, k=5, touch=False)]

        for native in (False, True):
            with MemoryStore(db, read_only=True, embedder=None, reranker=None) as store:
                scan = classical._native_columns() if native else None
                with patch.object(classical, "_native_columns", lambda: scan):
                    result = measure("accelerated" if native else "portable", scoped)
                if native and result != reference:
                    raise RuntimeError("scoped results changed")
                reference = result
        with MmapStore(target, read_only=True) as store:
            for search in (store.hybrid, store.recall):
                def standalone(q):
                    return [m.content for m in store.get_many([h.id for h in search(q, k=5)])]
                result = measure(search.__name__, standalone)
                matches = {kind: sum(a == b for (group, _, _), a, b in zip(questions, reference, result)
                                     if group == kind) for kind in ("id", "typo", "broad")}
                print(json.dumps({"ordered_matches": matches, "queries_per_group": rounds + 1}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=2000)
    parser.add_argument("--rounds", type=int, default=40)
    args = parser.parse_args()
    trial(args.rows, args.rounds)
