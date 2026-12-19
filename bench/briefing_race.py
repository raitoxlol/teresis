"""Lost updates: eight processes each add 1 to a shared counter 50 times. Takes a work directory."""
import multiprocessing
import sys
import tempfile
import time
from pathlib import Path

from teresis.mmap_store import MmapStore

WORKERS, ROUNDS = 8, 50


def plain(path):
    with MmapStore(path) as store:
        for _ in range(ROUNDS):
            value = int(store.get(store.lookup("count")).content)
            while True:
                try:
                    store.add(str(value + 1), key="count")
                    break
                except RuntimeError:  # another process holds the writer lease
                    time.sleep(0.001)


def guarded(path):
    with MmapStore(path) as store:
        agent = store.briefing()
        value = int(agent.look("count").fresh[0].content)
        for _ in range(ROUNDS):
            while not (update := agent.add(str(value + 1), key="count", timeout=60)).written:
                value = int(update.corrections[-1].now.content)
            value += 1


def main():
    spawn = multiprocessing.get_context("spawn")
    for run in (plain, guarded):
        with tempfile.TemporaryDirectory(dir=sys.argv[1]) as root:
            path = Path(root) / "count.teresis"
            with MmapStore(path) as store:
                store.add("0", key="count")
            workers = [spawn.Process(target=run, args=(path,)) for _ in range(WORKERS)]
            start = time.perf_counter()
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join()
            if any(worker.exitcode for worker in workers):
                raise RuntimeError("a worker failed")
            with MmapStore(path, read_only=True) as store:
                final = store.get(store.lookup("count")).content
            print(f"{run.__name__}: {final} of {WORKERS * ROUNDS} in {time.perf_counter() - start:.1f} s")


if __name__ == "__main__":
    main()
