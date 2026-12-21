"""What an agent session pays in practice: one fact per commit, a new process per session.

agent_scale.py loads 256 records per transaction and checkpoints by hand. Agents
do neither. Usage: agent_fleet.py MODULE_DIR WORK SCALE ACTION
"""
import importlib.util
import json
import os
import random
import resource
import sys
import threading
from pathlib import Path
from time import perf_counter

import numpy as np

DIM = 384


def load(folder):
    found = next(Path(folder).glob("_mmap_native*.so"))
    spec = importlib.util.spec_from_file_location("_mmap_native", found)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def corpus(n, seed=20261222):
    rng = random.Random(seed)
    words = ["".join(rng.choices("abcdefghijklmnopqrstuvwxyz", k=rng.randint(3, 10))) for _ in range(12000)]
    weights = [1 / (i + 5) for i in range(len(words))]
    total = 0
    cumulative = []
    for w in weights:
        total += w
        cumulative.append(total)
    rows = []
    for i in range(n):
        # A tenth of commits revise an existing key, as agents do.
        key = f"area{i % 40}/item{rng.randrange(i)}" if i and rng.random() < .1 else f"area{i % 40}/item{i}"
        rows.append((key, " ".join(rng.choices(words, cum_weights=cumulative, k=rng.randint(12, 45)))))
    return words, rows


def vectors(n, seed=20261222):
    # Clustered, as text embeddings are. Uniform random vectors have no near neighbours.
    rng = np.random.default_rng(seed)
    centers = rng.normal(size=(max(8, n // 400), DIM)).astype(np.float32)
    out = centers[rng.integers(len(centers), size=n)] + .7 * rng.normal(size=(n, DIM)).astype(np.float32)
    return out / np.linalg.norm(out, axis=1, keepdims=True)


def peak():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def summary(times):
    return {f"p{p}": round(float(np.percentile(times, p)), 3) for p in (50, 95, 99)}


def main(folder, work, scale, action):
    native = load(folder)
    scale = int(scale)
    path = str(Path(work) / f"{scale}.agent")
    out = dict(module=Path(folder).name, scale=scale, action=action)
    if action == "build":
        _, rows = corpus(scale)
        vecs = vectors(scale)
        db = native.AgentEngine(path)
        start = perf_counter()
        for i, (key, text) in enumerate(rows):
            db.commit("write", f"w{i}", "main", "", "", 0, [native.AgentEntry(key, text, (), vecs[i].tolist())])
        out.update(seconds=round(perf_counter() - start, 2), mib=os.path.getsize(path) / 2**20)
    elif action in ("open", "checkpoint"):
        base = peak()
        start = perf_counter()
        db = native.AgentEngine(path)
        out["open_ms"] = round((perf_counter() - start) * 1000, 1)
        start = perf_counter()
        db.get("main", "area1/item1", 0)
        out["get_ms"] = round((perf_counter() - start) * 1000, 3)
        out["rss_mib"] = round(peak() - base, 1)
        if action == "checkpoint":
            start = perf_counter()
            db.checkpoint()
            out["checkpoint_ms"] = round((perf_counter() - start) * 1000, 1)
            out["mib"] = os.path.getsize(path) / 2**20
    elif action in ("query", "dump"):
        words, rows = corpus(scale)
        vecs = vectors(scale)
        rng = random.Random(7)
        nrng = np.random.default_rng(7)
        queries = []
        for _ in range(200):
            row = rng.randrange(scale)
            text = " ".join(rng.sample(rows[row][1].split(), 5))
            v = vecs[row] + .03 * nrng.normal(size=DIM).astype(np.float32)
            queries.append((text, v.tolist()))
        db = native.AgentEngine(path)
        answers = {}
        for name, text, vec, expanded in (("bm25", 1, 0, False), ("vector", 0, 1, False),
                                          ("expanded", 1, 0, True), ("hybrid", 1, 1, True)):
            times = []
            answers[name] = []
            for q, v in queries:
                start = perf_counter()
                hits = db.search("main", q if text else "", v if vec else [], 10, 0, expanded, "")
                times.append((perf_counter() - start) * 1000)
                answers[name].append([(h.id, h.score) for h in hits])
            out[name] = summary(times)
        if action == "dump":
            print(json.dumps(answers))
            return
    elif action == "writers":
        # Threads share one server handle. Each write is acknowledged only once durable.
        for threads in (1, 8, 32):
            each = 320 // threads
            db = native.AgentEngine(path)
            times = []
            tag = f"{os.getpid()}-{threads}"

            def run(t):
                for i in range(each):
                    start = perf_counter()
                    db.commit("write", f"{tag}-{t}-{i}", "main", "", "", 0,
                              [native.AgentEntry(f"agent{t}/note", f"step {i} finished", (), [])])
                    times.append((perf_counter() - start) * 1000)

            workers = [threading.Thread(target=run, args=(t,)) for t in range(threads)]
            start = perf_counter()
            for w in workers:
                w.start()
            for w in workers:
                w.join()
            out[f"t{threads}"] = dict(per_second=round(320 / (perf_counter() - start), 1), **summary(times))
    elif action == "mixed":
        # One agent saves continuously while four others search the same handle.
        words, _ = corpus(scale)
        db = native.AgentEngine(path)
        stop = perf_counter() + 5
        reads, writes = [], []

        def reader(seed):
            rng = random.Random(seed)
            while (start := perf_counter()) < stop:
                db.search("main", " ".join(rng.sample(words[:3000], 4)), [], 10, 0, True, "")
                reads.append((perf_counter() - start) * 1000)

        def writer():
            i = 0
            while (start := perf_counter()) < stop:
                db.commit("write", f"{os.getpid()}-m{i}", "main", "", "", 0,
                          [native.AgentEntry("agent/progress", f"step {i} finished", (), [])])
                writes.append((perf_counter() - start) * 1000)
                i += 1

        workers = [threading.Thread(target=reader, args=(i,)) for i in range(4)] + [threading.Thread(target=writer)]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        out.update(reads=len(reads), read_ms=summary(reads), writes=len(writes), write_ms=summary(writes))
    print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:])
