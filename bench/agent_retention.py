"""Bound the revision window under repeated edits and verify against full history."""
import json
import random
import sys
import tempfile
from pathlib import Path
from time import perf_counter

from teresis.agent_store import AgentStore, Entry


def run(path):
    rng = random.Random(20260419)
    with AgentStore(path / "all.agent") as full, AgentStore(path / "window.agent") as window:
        for revision in range(1, 501):
            batch = [Entry(str(key), f"session {revision} result {key} " + "progress " * 128,
                           vector=[rng.uniform(-1, 1) for _ in range(384)])
                     for key in rng.sample(range(100), 10)]
            for db in (full, window):
                if db.write(f"batch-{revision}", batch).revision != revision:
                    raise ValueError("revision changed")
            if revision % 100:
                continue
            size = (path / "window.agent").stat().st_size
            start = perf_counter()
            cutoff = window.compact(keep_revisions=20)
            ms = (perf_counter() - start) * 1000
            if cutoff != revision - 19:
                raise ValueError("wrong cutoff")
            for rev in range(cutoff, revision + 1):
                def hits(store):
                    return [(r.id, r.score, r.text) for r in store.search(
                        "session progress", vector=[1]*384, at=rev, k=100, expanded=True)]
                if hits(full) != hits(window):
                    raise ValueError(f"retained view {rev} changed")
            print(json.dumps(dict(revision=revision, cutoff=cutoff, ms=round(ms, 2),
                                  full=(path / "all.agent").stat().st_size, before=size,
                                  after=(path / "window.agent").stat().st_size)), flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=sys.argv[1]) as work:
        run(Path(work))
