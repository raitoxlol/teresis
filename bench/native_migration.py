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


def correction_trials():
    """Reuse the existing correction and look-alike cases, including both holdouts."""
    import corrections
    from corrections_holdout import HOLDOUT
    from corrections_holdout2 import H2

    cases = corrections.CASES + HOLDOUT + H2

    class Native:
        def __init__(self, path, **_):
            self.db = MmapStore(path.with_suffix(".teresis"))

        def remember(self, text, *, scope, key=""):
            assert scope == "bench"
            self.db.add(text, key=key, infer=infer)

        def recall(self, query, *, scope, k, touch):
            assert scope == "bench" and not touch
            return self.db.get_many([h.id for h in self.db.recall(query, k=k)])

        def close(self):
            self.db.close()

    for label, factory, infer in (("sqlite", MemoryStore, False), ("native", Native, False),
                                  ("native_infer", Native, True)):
        with patch.object(corrections, "MemoryStore", factory):
            report = corrections.run(cases)
        print(json.dumps({"corrections": label, "passed": report["passed"], "n": report["n"],
                          "groups": report["by_group"], "failures": report["failures"]}), flush=True)


def trial(n, rounds):
    rng = random.Random(99)
    scope = "project/sample"
    rows = [dict(id=str(i), scope=scope, kind="fact",
                 content=f"Account ticket {rng.getrandbits(48):012x} moved to team {i%20} region {i%9} deadline Friday",
                 created_at=1700000000+i, updated_at=1700000000+i) for i in range(n)]
    by_team_region = {}
    for i, row in enumerate(rows):
        by_team_region.setdefault((i % 20, i % 9), set()).add(row["content"])
    questions = []
    for kind in ("id", "typo", "broad"):
        for _ in range(rounds + 1):
            text = rng.choice(rows)["content"]
            key = text.split()[2]
            if kind == "broad":
                team, region = rng.randrange(20), rng.randrange(9)
                query = f"team {team} region {region} Friday"
                # Agreement can reward an inverted pair. Label the result using
                # the generated attributes, independently of either ranker.
                expected = by_team_region.get((team, region), set())
            else:
                query = key if kind == "id" else key[:5] + "x" + key[6:]
                expected = {text}
            questions.append((kind, query, expected))
    # An exact match on a generic noun can suppress typo recovery entirely.
    # Reuse the same misspelled keys without changing the earlier random draw.
    questions.extend([("context_typo", f"ticket {q}", expected)
                      for kind, q, expected in questions if kind == "typo"])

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
            found = {"id": 0, "typo": 0, "context_typo": 0}
            first = dict.fromkeys(found, 0)
            broad_correct = broad_possible = 0
            for kind, query, expected in questions:
                start = time.perf_counter_ns()
                hits = recall(query)
                elapsed = (time.perf_counter_ns() - start) / 1e6
                results.append(hits)
                if kind == "broad":
                    broad_correct += len(expected.intersection(hits))
                    broad_possible += min(5, len(expected))
                elif kind in times:
                    found[kind] += bool(expected.intersection(hits))
                    first[kind] += bool(hits and hits[0] in expected)
                times.setdefault(kind, []).append(elapsed)
            print(json.dumps({"path": label, "first_id_ms": times["id"][0], "hits": found,
                              "top1": first,
                              "team_region_top5_including_warmup": {"correct": broad_correct,
                                                                     "possible": broad_possible},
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
                                     if group == kind) for kind in ("id", "typo", "broad", "context_typo")}
                print(json.dumps({"ordered_matches": matches, "queries_per_group": rounds + 1}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=2000)
    parser.add_argument("--rounds", type=int, default=40)
    parser.add_argument("--corrections", action="store_true", help="also compare both engines on corrections")
    args = parser.parse_args()
    trial(args.rows, args.rounds)
    if args.corrections:
        correction_trials()
