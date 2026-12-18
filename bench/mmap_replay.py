"""Offline incremental tool replay on unseen Cargo.lock graphs (Python 3.11+)."""

import argparse
import hashlib
import json
import tempfile
import time
import tomllib
from graphlib import TopologicalSorter
from pathlib import Path

from fair_eval_offline import isolated_network, percentiles
from teresis.mmap_store import MmapStore, StepState


def graph(source):
    packages = tomllib.loads(source.decode())["package"]
    names = {}
    for row in packages:
        names.setdefault(row["name"], []).append(row["version"])

    def resolve(dep):
        name, *rest = dep.split()
        if not rest and len(names[name]) != 1:
            raise ValueError(f"ambiguous package {dep}")
        return name + " " + (rest[0] if rest else names[name][0])

    edges = {p["name"] + " " + p["version"]: [resolve(d) for d in p.get("dependencies", [])]
             for p in packages}
    if len(edges) != len(packages):
        raise ValueError("multiple sources for a name/version")
    return edges


def digest(task, inputs):
    return hashlib.sha256(json.dumps([task, *inputs]).encode()).hexdigest()


def trial(path):
    source = path.read_bytes()
    edges = graph(source)
    order = list(TopologicalSorter(edges).static_order())
    leaves = sorted(k for k in order if not edges[k])
    roots = sorted(set(order).difference(dep for deps in edges.values() for dep in deps))
    calls = []

    def handler(key):
        def apply(rows):
            calls.append(key)
            return digest(key, [r.content for r in rows])
        return apply

    tools = {k: handler(k) for k in order if edges[k]}
    expected = {}
    ids = {}
    times = []
    total = 0
    with tempfile.TemporaryDirectory() as directory:
        db = Path(directory) / "workflow.teresis"
        with MmapStore(db) as store:
            for k in order:
                expected[k] = digest(k, [expected[d] for d in edges[k]])
                if edges[k]:
                    ids[k] = store.compute(k, [ids[d] for d in edges[k]], tools[k])
                else:
                    ids[k] = store.add(expected[k], key=k)
            goals = [ids[k] for k in roots]
            store.checkpoint()

        with MmapStore(db) as store:
            for leaf in leaves:
                calls.clear()
                # Reference: recompute every derived value from scratch, outside Teresis.
                previous = expected.copy()
                expected[leaf] = digest(leaf, ["changed"])
                for k in tools:
                    expected[k] = digest(k, [expected[d] for d in edges[k]])
                changed = {k for k in tools if previous[k] != expected[k]}
                store.add(expected[leaf], key=leaf)
                start = time.perf_counter()
                plan = store.refresh(goals, tools, budget=len(tools))
                times.append((time.perf_counter() - start) * 1000)
                if sorted(calls) != sorted(changed):
                    raise AssertionError(f"unexpected tool calls for {leaf}")
                if len(plan.steps) != len(order) or any(s.state != StepState.CURRENT for s in plan.steps):
                    raise AssertionError(f"incomplete plan for {leaf}")
                actual = {row.key: row.content for row in (store.get(step.id) for step in plan.steps)}
                if actual != expected:
                    raise AssertionError(f"full rebuild mismatch for {leaf}")
                total += len(calls)
            if store.pending().steps:
                raise AssertionError("stale steps remain")
    return {"fixture": path.name, "sha256": hashlib.sha256(source).hexdigest(), "nodes": len(order),
            "edges": sum(map(len, edges.values())), "goals": len(roots), "updates": len(leaves),
            "values_checked": len(order) * len(leaves), "full_rebuild_calls": len(tools) * len(leaves),
            "refresh_calls": total, "refresh_ms": percentiles(times)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lockfiles", nargs="+", type=Path)
    args = parser.parse_args()
    isolated_network()
    for lockfile in args.lockfiles:
        print(json.dumps(trial(lockfile), indent=2), flush=True)
