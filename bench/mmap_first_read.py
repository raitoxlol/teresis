"""Time fresh Python processes through a verified native key lookup and fetch.

PYTHONPATH=src python bench/mmap_first_read.py path.teresis existing-key
The OS file cache is left intact. Time excludes handle teardown.

To reproduce the large uncheckpointed workload, populate an empty file once
with the following, then pass the same file and task99999 to both builds.

    from teresis.mmap_store import MmapStore
    with MmapStore("large.teresis") as store:
        for i in range(100_000):
            text = (f"Incident ticket{i} review for deploy region {i % 23}. " +
                    "The service worker recovered after the team restarted the queue "
                    "and checked the production logs. " * 8)
            store.add(text, [[1, i % 5 + 1]], key=f"task{i}")
"""

import argparse
import statistics
import subprocess
import sys
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path")
    parser.add_argument("key")
    parser.add_argument("--runs", type=int, default=7)
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        from teresis._mmap_native import Engine
        from teresis.mmap_store import MmapStore

        start = time.perf_counter_ns()
        with MmapStore(args.path, read_only=True) as store:
            if type(store._engine) is not Engine:
                raise RuntimeError("expected the native mmap Engine")
            node = store.get(store.lookup(args.key))
            if node.key != args.key or node.superseded_by:
                raise RuntimeError("expected the current record for the requested key")
            print(time.perf_counter_ns() - start, flush=True)
        return

    samples = []
    for _ in range(args.runs):
        start = time.perf_counter_ns()
        with subprocess.Popen([sys.executable, __file__, args.path, args.key, "--child"],
                              stdout=subprocess.PIPE) as child:
            line = child.stdout.readline()
            elapsed = time.perf_counter_ns() - start
            if child.wait():
                raise RuntimeError("native first read failed")
            samples.append((int(line) / 1e6, elapsed / 1e6))
    for label, times in zip(("open + fetch", "process start through fetch"), zip(*samples)):
        print(f"{label} median {statistics.median(times):.3f} ms")


if __name__ == "__main__":
    main()
