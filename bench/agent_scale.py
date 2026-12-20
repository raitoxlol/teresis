"""Compare the same versioned corpus and one-vector workload in both native engines."""
import argparse
import json
import os
import tempfile
from pathlib import Path
from time import perf_counter

import numpy as np

from agentic_suite import DEFAULT_SEED, DIM, ensure_fixture, pcts, peak_rss_mib
from teresis.agent_store import AgentStore, Entry
from teresis.mmap_store import MmapStore


def populate(fixture, target, new, vectors):
    with (fixture / "records.jsonl").open() as rows, (AgentStore if new else MmapStore)(target) as db:
        entries = {}
        for i, line in enumerate(rows):
            text, key, _, _ = json.loads(line)
            key = key or f"episode-{i}"
            if new:
                if key in entries or len(entries) >= 256:
                    db.write(str(i), list(entries.values()))
                    entries.clear()
                entries[key] = Entry(key, text, vector=vectors[i])
            else:
                db.add(text, vectors[i:i+1], key=key)
        if entries:
            db.write("last", list(entries.values()))


def measure(work, scale, engine, action):
    new = engine == "agent"
    fixture = ensure_fixture(work / "fixtures", scale, DEFAULT_SEED)
    vectors = np.memmap(fixture / "vectors.f32", dtype=np.float32, mode="r").reshape(-1, DIM)
    target = work / (f"{scale}.agent" if new else f"{scale}.teresis")
    queries = json.loads((fixture / "workload.json").read_text())["queries"]
    cls = AgentStore if new else MmapStore
    if action == "prepare":
        if target.exists():
            raise FileExistsError(target)
        # Bulk loading is untimed. Both journals are created on tmpfs then copied
        # and flushed before reopening on the target filesystem.
        with tempfile.TemporaryDirectory(dir="/dev/shm") as folder:
            initial = Path(folder) / target.name
            populate(fixture, initial, new, vectors)
            with initial.open("rb") as src, target.open("xb") as dst:
                while chunk := src.read(1 << 20):
                    dst.write(chunk)
                dst.flush()
                os.fsync(dst.fileno())
        return
    if not target.is_file():
        raise FileNotFoundError(target)
    stats = dict(scale=scale, engine=engine, bytes=target.stat().st_size)
    start = perf_counter()
    with cls(target) as db:
        stats["open_ms"] = (perf_counter() - start) * 1000
        if action == "checkpoint":
            start = perf_counter()
            db.checkpoint()
            stats.update(checkpoint_ms=(perf_counter()-start)*1000, after_bytes=target.stat().st_size)
        else:
            modes = ["lexical", "dense", "hybrid"]
            if new:
                modes += ["expanded", "expanded_hybrid"]
            for mode in modes:
                times = []
                found = 0
                for q in queries:
                    text = q["text"] if mode != "dense" else ""
                    pos = q["vec_idx"]
                    vec = vectors[pos:pos+1] if mode not in {"lexical", "expanded"} else ()
                    start = perf_counter()
                    if new:
                        hits = db.search(text, vector=vec[0] if len(vec) else (), k=10,
                                         expanded=mode.startswith("expanded"))
                        ids = [r.id for r in hits]
                    else:
                        hits = db.hybrid(text, vec, k=10) if text else db.search(vec, k=10)
                        ids = [r.id for r in db.get_many([h.id for h in hits])]
                    times.append((perf_counter()-start)*1000)
                    found += q["target_id"] > 0 and q["target_id"] in ids
                stats[mode] = dict(ms=pcts(times), needle_hits=found, queries=len(times))
            writes = []
            for i in range(100):
                text = f"deploy check {i}"
                start = perf_counter()
                if new:
                    db.write(f"sample-{i}", [Entry("deploy-check", text)])
                else:
                    db.add(text, key="deploy-check")
                writes.append((perf_counter()-start)*1000)
            stats["durable_single_ms"] = pcts(writes)
    stats["peak_mib"] = peak_rss_mib()
    print(json.dumps(stats), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("work", type=Path)
    parser.add_argument("scale", type=int)
    parser.add_argument("engine", choices=["agent", "v1"])
    parser.add_argument("action", choices=["prepare", "checkpoint", "measure"])
    measure(**vars(parser.parse_args()))
