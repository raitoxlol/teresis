"""Use agent_scale.py prepare once, then copy each journal to both directories."""
import argparse
import json
from pathlib import Path
from time import perf_counter

import numpy as np

from agentic_suite import DEFAULT_SEED, DIM, ensure_fixture, peak_rss_mib
from teresis.agent_store import AgentStore


def measure(work, scale, backend, action):
    target = work / backend / f"{scale}.agent"
    if not target.is_file():
        raise FileNotFoundError(target)
    summary = dict(scale=scale, engine=backend, action=action)
    start = perf_counter()
    with AgentStore(target) as store:
        summary["open_ms"] = round(1000 * (perf_counter() - start), 2)
        summary["open_peak_mib"] = peak_rss_mib()
        if action == "checkpoint":
            start = perf_counter()
            summary["indexed"] = store.checkpoint()
            summary["checkpoint_ms"] = round(1000 * (perf_counter() - start), 2)
        elif action == "compare":
            fixture = ensure_fixture(work / "fixtures", scale, DEFAULT_SEED)
            vectors = np.memmap(fixture / "vectors.f32", dtype=np.float32, mode="r").reshape(-1, DIM)
            queries = json.loads((fixture / "workload.json").read_text())["queries"]
            results = {}
            for rev in (1, 0):
                for mode in ("dense", "expanded", "hybrid"):
                    results[f"{rev}-{mode}"] = [
                        [(r.id, r.score) for r in store.search(
                            "" if mode == "dense" else q["text"],
                            vector=() if mode == "expanded" else vectors[q["vec_idx"]],
                            expanded=True, at=rev, k=10)] for q in queries]
            ref = work / f"{scale}.json"
            data = json.dumps(results, sort_keys=True)
            if not ref.exists():
                ref.write_text(data)
            if data != ref.read_text():
                raise ValueError("IDs or scores changed")
            summary["checked"] = sum(map(len, results.values()))
    print(json.dumps(dict(summary, bytes=target.stat().st_size)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("work", type=Path)
    parser.add_argument("scale", type=int)
    parser.add_argument("backend")
    parser.add_argument("action", choices=["checkpoint", "compare", "open"])
    args = parser.parse_args()
    measure(**vars(args))
