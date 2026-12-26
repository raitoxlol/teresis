"""Check snapshot consistency during concurrent corrections. Synthetic, no timing score."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
from threading import Barrier, BrokenBarrierError


def check(path, count, rounds):
    from teresis.agent_store import AgentStore, Entry

    if count % 4 or count < 4*rounds or rounds < 1:
        raise ValueError("use a multiple of four with four fresh keys per round")

    def event(i, month, note=""):
        return Entry(f"events/{i}", f"2024-{month:02d}-{(i//4)%28+1:02d}\n{note}")

    with AgentStore(path) as db:
        for begin in range(0, count, 8192):
            db.write(str(begin), [event(i, 2 + i%2) for i in range(begin, min(begin+8192, count))])
        db.checkpoint()

    with AgentStore(path) as db:
        initial = db.timeline("events").revision
        start = Barrier(5, timeout=60)

        def writer(i):
            # Move one event across a month boundary, revise a description,
            # erase one event, and add a different one. Total stays constant.
            n = 4*i
            saved = db.write(f"edit-{i}", [event(n, 3), event(n+1, 3, "updated"),
                                            Entry(f"events/{n+2}", erase=True), event(count+i, 2)])
            if saved.revision != initial+i+1:
                raise ValueError("nonconsecutive writer revision")

        def reader(i, month, pinned=False):
            bounds = {} if not month else dict(start=f"2024-{month:02d}-01", end=f"2024-{month+1:02d}-01")
            view = db.timeline("events", at=initial if pinned else 0, since=initial, **bounds)
            n = view.revision-initial
            allowed = (0,) if pinned else (i, i+1)
            if n not in allowed:
                raise ValueError("unexpected snapshot")
            # Compute expectations from the returned revision. Either side
            # of the concurrent transaction is legal, a mixture is not.
            expected = {0: (count, n, n, 2*n), 2: (count//2-n, n, 2*n, 0), 3: (count//2+n, n, 0, n)}
            d = view.delta
            if (view.count, d.added, d.removed, d.corrected) != expected[month]:
                raise ValueError("mixed event membership")
            if (d.changes is None) != (d.added+d.removed+d.corrected > 20):
                raise ValueError("partial list of changes")
            span = db.interval(f"events/{4*i}", f"events/{4*i+1}", at=view.revision)
            if span.days != (0 if n > i else 29):
                raise ValueError("interval inconsistent with snapshot")

        def race(operation, *args):
            try:
                for i in range(rounds):
                    start.wait()
                    operation(i, *args)
                    start.wait()
            except BaseException:
                start.abort()
                raise

        with ThreadPoolExecutor(max_workers=start.parties) as pool:
            futures = [pool.submit(race, writer), pool.submit(race, reader, 0, True)]
            futures.extend(pool.submit(race, reader, month) for month in (0, 2, 3))
            failures = [error for future in futures if (error := future.exception()) is not None]
            if failures:
                # A broken barrier in another worker can mask the first bad result.
                raise next((exc for exc in failures if not isinstance(exc, BrokenBarrierError)), failures[0])
        db.compact(keep_revisions=rounds+1)
        reader(rounds-1, 0, True)
        for month in (0, 2, 3):
            reader(rounds-1, month)
        if db.timeline("events").revision != initial+rounds:
            raise ValueError("wrong final revision")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--count", type=int, default=250000)
    cli.add_argument("--rounds", type=int, default=128)
    args = cli.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp) / "concurrent.agent", args.count, args.rounds)
    print(args.count, "initial events,", args.rounds, "writes,", 4*args.rounds, "reader checks plus compaction passed")
