"""Hill-climb check: remember+recall hot-path wall time for teresis.

Builds a fixed seeded store, then times a fixed write batch and a fixed
recall batch. Prints total seconds as the last stdout line (lower is better).

    python3 bench/climb_hotpath.py [--writes 300] [--reads 150]
"""

from __future__ import annotations

import argparse
import random
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from teresis.bench import _VOCAB, _distractor  # noqa: E402
from teresis.store import MemoryStore  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--writes", type=int, default=300)
    ap.add_argument("--reads", type=int, default=150)
    args = ap.parse_args()

    rng = random.Random(11)
    queries = [" ".join(rng.sample(_VOCAB, 3)) for _ in range(args.reads)]
    scopes = ["global", "project/a", "project/b", "user"]

    with tempfile.TemporaryDirectory() as d:
        store = MemoryStore(Path(d) / "hot.db", embedder="env")
        # Warm-up: schema + caches, untraced.
        for _ in range(20):
            store.remember(_distractor(rng), scope=rng.choice(scopes), kind="note")

        t0 = time.perf_counter()
        for _ in range(args.writes):
            store.remember(_distractor(rng), scope=rng.choice(scopes), kind="note")
        write_s = time.perf_counter() - t0

        t0 = time.perf_counter()
        for q in queries:
            store.recall(q, scope="project/a", k=8, touch=False)
        read_s = time.perf_counter() - t0
        store.close()

    total = write_s + read_s
    print(f"writes={args.writes} reads={args.reads} write_s={write_s:.3f} read_s={read_s:.3f}")
    print(f"{total:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
