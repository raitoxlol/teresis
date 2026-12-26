"""Run with PYTHONPATH pointing at a native build. Compare separate runs on the same CPU."""
import json
import os
import statistics
import tempfile
import time
from pathlib import Path

from teresis import _mmap_native
from teresis.agent_store import AgentStore, Entry
from teresis.mmap_store import MmapStore


def checkpoint(path):
    samples = []
    with AgentStore(path) as store:
        for start in range(0, 75000, 500):
            store.write(str(start), [
                Entry(f"job/{i}", f"Service svc{i % 711} failed run build{i} on host node{i * 7}. "
                      f"Review trace tr{i * 13}, retry after deployment. 確認待ち")
                for i in range(start, start + 500)])
        indexed = store.checkpoint()
        assert indexed == 75000
        for i in range(31):
            key = f"job/{i * 1997}"
            start = time.perf_counter_ns()
            state = store.sync("worker")
            read = store.observe(f"read{i}", "worker", [key], version=max(state.head, state.receipt))
            prior = store.get(key, at=read.revision)
            store.publish(f"finish{i}", "worker", [Entry(key, prior.text + f" Resolved by patch fix{i}.")],
                          receipt=read.revision)
            indexed = store.checkpoint()
            samples.append((time.perf_counter_ns() - start) / 1e6)
            assert indexed == 1
    with AgentStore(path) as reopened:
        reopened.verify()
        for i in range(31):
            assert reopened.get(f"job/{i * 1997}").text.endswith(f"fix{i}.")
    return statistics.median(samples)


def partial(path):
    # Setup is excluded. Stage once instead of waiting for 30,000 individual disk flushes.
    def rows():
        for i in range(30000):
            prefix = "deployment configuration" if i % 8 == 0 else "maintenance report"
            suffix = " kubernetes" if i >= 29995 else ""
            yield f"{prefix} for production cluster {i} reviewed by operations team on Friday{suffix}", ""

    _mmap_native._stage_migration_log(os.fsencode(path.parent), rows())
    with MmapStore(path) as store:
        store.checkpoint()
    times = {}
    with MmapStore(path, read_only=True) as store:
        for word, expected in [("deploym", [1, 9, 17, 25, 33]), ("kubern", list(range(29996, 30001))),
                               ("zyxwvut", [])]:
            assert not store.hybrid(word)
            assert [hit.id for hit in store.recall(word)] == expected
            samples = []
            for _ in range(21):
                start = time.perf_counter_ns()
                for _ in range(10):
                    hits = store.recall(word)
                samples.append((time.perf_counter_ns() - start) / 10000)
                assert [hit.id for hit in hits] == expected
            times[word] = statistics.median(samples)
    return times


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        print(json.dumps({"build": _mmap_native.__file__, "load": os.getloadavg(), "scratch": folder,
                          "update_and_checkpoint_ms": checkpoint(Path(folder) / "jobs.agent"),
                          "partial_us": partial(Path(folder) / "snapshot.teresis")}))
