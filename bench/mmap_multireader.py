"""Compare native v1 on the same filesystem and interpreter on both revisions."""

import argparse
import multiprocessing as mp
import os
import shutil
from pathlib import Path
import statistics
import tempfile
import time

from teresis.mmap_store import MmapStore


def reader(path, barrier, results, count):
    try:
        store = MmapStore(path)
    except RuntimeError as exc:
        if 'lock .teresis' not in str(exc) and 'generation locked' not in str(exc):
            raise
        store = None
    barrier.wait(timeout=30)
    if store is None:
        results.put(None)
        return
    with store:
        samples = []
        started = time.perf_counter()
        for i in range(count):
            before = time.perf_counter()
            if store.get(1 + i % len(store)).id <= 0:
                raise AssertionError('invalid point read')
            samples.append(time.perf_counter() - before)
        results.put((started, time.perf_counter(), statistics.median(samples)))


def seed(path, count):
    vector = [[float(j + 1) for j in range(384)]]
    with MmapStore(path) as store:
        for i in range(count):
            store.add(f'Operation asset{i:07d} audit register inventory reference.', vector, key=f'asset/{i}')
        store.checkpoint()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--records', type=int, default=50000)
    parser.add_argument('--parent', type=Path)
    parser.add_argument('--seed-parent', type=Path, help='build the fixture elsewhere, then copy and sync it')
    args = parser.parse_args()
    if args.records < 1:
        parser.error('--records must be positive')
    with tempfile.TemporaryDirectory(dir=args.parent) as work:
        path = Path(work) / 'bench.teresis'
        if args.seed_parent:
            with tempfile.TemporaryDirectory(dir=args.seed_parent) as scratch:
                source = Path(scratch) / path.name
                seed(source, args.records)
                shutil.copyfile(source, path)
            with path.open('r+b') as fixture:
                os.fsync(fixture.fileno())
            directory = os.open(work, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        else:
            seed(path, args.records)
        opened, first, steady = [], [], []
        for _ in range(12):
            before = time.perf_counter()
            with MmapStore(path) as store:
                opened.append(time.perf_counter() - before)
        for _ in range(3):
            # Reopen a clean generation before timing its first change.
            with MmapStore(path) as store:
                for i in range(51):
                    before = time.perf_counter()
                    node = store.add(f'run update {i}', key='live')
                    if (store.lookup('live') != node or store.get(node).content != f'run update {i}' or
                            store.resume([node]).goals != [(node, node)]):
                        raise AssertionError('live update is not visible')
                    (first if not i else steady).append(time.perf_counter() - before)
                store.checkpoint()
        ctx = mp.get_context('spawn')
        readers, count = 4, 10000
        barrier, results = ctx.Barrier(readers), ctx.Queue()
        children = [ctx.Process(target=reader, args=(path, barrier, results, count)) for _ in range(readers)]
        for child in children:
            child.start()
        runs = [results.get(timeout=60) for _ in children]
        for child in children:
            child.join(10)
            assert child.exitcode == 0
        runs = [run for run in runs if run is not None]
        if not runs:
            raise RuntimeError('no readers opened the file')
        throughput = count * len(runs) / (max(r[1] for r in runs) - min(r[0] for r in runs))
        cpus = len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else os.cpu_count()
        print(f'{os.uname().machine}, {cpus} available CPUs, {os.uname().sysname}')
        print(f'open median: {statistics.median(opened)*1e3:.3f} ms')
        print(f'first write+read median: {statistics.median(first)*1e3:.3f} ms')
        print(f'steady write+read median: {statistics.median(steady)*1e3:.3f} ms')
        print(f'readers: {len(runs)}/{readers}; {throughput:.0f} ops/s; '
              f'median per-reader latency: {statistics.median(r[2] for r in runs)*1e6:.2f} us')


if __name__ == '__main__':
    main()
