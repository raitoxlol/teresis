"""Score production MemoryStore ranking with cached local LoCoMo10 embeddings."""

import argparse
import json
import os
import resource
import time
from pathlib import Path

import locomo_hybrid as H
from teresis import MemoryStore


def peak_rss_mib():
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 2)


def prepare(work, cache):
    import numpy as np

    for ci, units, now, questions in H.data():
        directory = work / str(ci)
        directory.mkdir()
        adapter = H.L.C.Teresis(directory)
        try:
            adapter.add_all(units)
            adapter.clock["t"] = now
            active = H.active_turns(adapter)
            with np.load(cache / f"small-{ci}.npz") as vectors:
                by_sid = dict(zip(vectors["sid"], vectors["context"]))
                with adapter.s.transaction() as c:
                    c.executemany("INSERT INTO vectors VALUES (?, ?, ?)",
                                  ((mid, CachedEncoder.name, by_sid[sid].tobytes()) for mid, sid in active.items()))
            (directory / "sid.json").write_text(json.dumps(adapter.sid))
        finally:
            adapter.close()
        print(f"prepared conversation {ci}: {len(active)} active turns, {len(questions)} questions", flush=True)


def profile(work):
    start_rss = peak_rss_mib()
    results = []
    for ci in range(10):
        start = time.perf_counter()
        with MemoryStore(work / str(ci) / "m.db", embedder=None, reranker=None) as store:
            totals = {"processed": 0, "bridges": 0, "conflicts": 0}
            batches = 0
            max_batch = 0.0
            while True:
                tic = time.perf_counter()
                result = store.consolidate_batch()
                max_batch = max(max_batch, time.perf_counter() - tic)
                batches += 1
                for key in totals:
                    totals[key] += result[key]
                if not result["more"]:
                    break
        row = dict(conv=ci, seconds=round(time.perf_counter() - start, 3),
                   max_batch_ms=round(max_batch * 1000, 2), batches=batches, peak_rss_mib=peak_rss_mib(), **totals)
        results.append(row)
        print(json.dumps(row), flush=True)
    (work / "profile.json").write_text(json.dumps({"start_rss_mib": start_rss, "rows": results}, indent=2))


class CachedEncoder:
    name = "BAAI/bge-small-en-v1.5"

    def embed(self, texts):
        return [self.vector]


def evaluate(work, cache):
    import numpy as np

    rows = []
    weights = []
    encoder = CachedEncoder()
    for ci, _, now, questions in H.data():
        directory = work / str(ci)
        ids = json.loads((directory / "sid.json").read_text())
        with np.load(cache / f"small-{ci}.npz") as vectors:
            query_vectors = vectors["queries"]
        with MemoryStore(directory / "m.db", embedder=encoder, reranker=None,
                         clock=lambda: now, adaptive_retrieval=True) as store:
            # Each conversation has a different corpus. Carry only the one logical store's
            # learned ranking state to the next partition, never its memories or links.
            with store.transaction() as c:
                c.execute("DELETE FROM retrieval_weights")
                c.executemany("INSERT INTO retrieval_weights VALUES (?, ?)", weights)
            for (qi, query, category, gold), vector in zip(questions, query_vectors, strict=True):
                encoder.vector = vector
                # Cache entries encode the original question, not the optional sub-queries.
                # Leave missing sub-query vectors unavailable; lexical sub-queries still run.
                values = {}
                for arm in ("hybrid", "bridges", "tuned"):
                    store.consolidated_retrieval = arm != "hybrid"
                    store.adaptive_retrieval = arm == "tuned"
                    found = store.recall(query, scope="bench", k=H.L.C.TOPN, touch=False,
                                         explain=arm == "tuned" and ci < 5)
                    ranked = H.L.C.session_ranking([ids[m.id] for m in found])
                    values[arm] = int(H.L.C.score(ranked, gold)[H.KEY])
                if ci < 5:
                    # Evidence among the returned top five simulates explicit usage.
                    # Unlabeled results are not corrections and yield no negative feedback.
                    store.record_retrieval_feedback(used=[m for m in found[:5] if ids[m.id] in gold])
                rows.append(dict(conv=ci, qi=qi, category=category, **values))
            if ci < 5:
                weights = [tuple(row) for row in store._q("SELECT channel, adjustment FROM retrieval_weights")]
            print(f"evaluated conversation {ci}: {len(questions)} questions", flush=True)
    (work / "eval.json").write_text(json.dumps({"rows": rows, "locked_log_weights": weights}, indent=2))


def compare(work, historical, main):
    eval_data = json.loads((work / "eval.json").read_text())
    lexical = {}
    for arm, path in (("historical", historical), ("main", main)):
        lexical[arm] = {(r["conv"], r["id"]): (r["type"], int(r[H.KEY]))
                        for r in json.loads(path.read_text())["rows"]}
    for row in eval_data["rows"]:
        key = row["conv"], f"c{row['conv']}_q{row['qi']}"
        for arm, scores in lexical.items():
            category, row[arm] = scores.pop(key)
            if category != row["category"]:
                raise ValueError(f"category mismatch for {key}: {category}")
    if any(lexical.values()):
        raise ValueError("lexical and hybrid evaluation questions do not match")
    arms = ("historical", "main", "hybrid", "bridges", "tuned")
    for split, start, end in (("all", 0, 10), ("development", 0, 5), ("held-out", 5, 10)):
        print(f"{split}: category | " + " | ".join(arms))
        for category in (*H.L.CAT_NAMES.values(), "overall"):
            rows = [r for r in eval_data["rows"]
                    if start <= r["conv"] < end and (category == "overall" or r["category"] == category)]
            print(f"{category} | " + " | ".join(f"{sum(r[arm] for r in rows)}/{len(rows)}" for arm in arms))
    print(f"Locked log-weights: {dict(eval_data['locked_log_weights'])}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("prepare", "profile", "eval", "compare"))
    parser.add_argument("--work", type=Path, default=H.ROOT / ".data" / "locomo-consolidation")
    parser.add_argument("--historical", type=Path)
    parser.add_argument("--main", type=Path)
    args = parser.parse_args()
    devices = [line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]]
    if os.environ.get("HF_HUB_OFFLINE") != "1" or devices != ["lo"]:
        parser.error("run in unshare -Urn with HF_HUB_OFFLINE=1")
    cache = H.fixture_cache(H.CACHE, H.DATA)
    if args.mode == "prepare":
        args.work.mkdir()
        prepare(args.work, cache)
    elif args.mode == "profile":
        profile(args.work)
    elif args.mode == "eval":
        evaluate(args.work, cache)
    elif args.historical and args.main:
        compare(args.work, args.historical, args.main)
    else:
        parser.error("compare requires --historical and --main lexical result JSONs")


if __name__ == "__main__":
    main()
