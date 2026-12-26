"""Time public sync.merge on synthetic peer exports, with an optional prefilled destination."""
import argparse
import statistics
import tempfile
import time
from pathlib import Path

from teresis import MemoryStore, sync


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--background", type=int, default=1000)
    parser.add_argument("--rows", type=int, default=200)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, MemoryStore(
        Path(tmp) / "receiver.db", embedder=None
    ) as receiver, MemoryStore(Path(tmp) / "sender.db", embedder=None) as sender:
        for start in range(0, args.background, 1000):
            sync.merge(receiver, [
                dict(id=f"background-{j}", content=f"Synthetic entry {j}", created_at=100, scope="p")
                for j in range(start, min(start + 1000, args.background))
            ])
        for size in (80, 1024, 4096):
            scope = f"notes/{size}"
            for i in range(args.rows):
                text = f"Report {i}. " + "The database migration finished. Check the next backup. " * (size // 50 + 1)
                sender.remember(text[:size], scope=scope, key=f"report.{i}")
            rows = list(sender.export(scope=scope, portable=True))
            assert len(rows) == args.rows
            result = sync.merge(receiver, rows)
            assert result["inserted"] == args.rows
            for delta in (False, True):
                timings = []
                for trial in range(8):
                    batch = rows
                    if delta:
                        mem = sender.remember(f"New report {trial}", scope=scope)
                        batch = [*rows, sender.get(mem.id).to_dict()]
                    start = time.perf_counter()
                    result = sync.merge(receiver, batch)
                    elapsed = time.perf_counter() - start
                    assert result["skipped"] == args.rows and result["inserted"] == int(delta)
                    if trial:
                        timings.append(elapsed * 1000)
                print(args.background, size, "plus one" if delta else "replay",
                      f"{statistics.median(timings):.3f} ms", flush=True)


if __name__ == "__main__":
    main()
