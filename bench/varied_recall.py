"""Time distinct successful multiword searches on a disk-backed store.

Run this same script with PYTHONPATH pointing at each revision's src directory.
The digest covers ordered IDs, scores and explanations, including default touches.
"""

import argparse
import hashlib
import json
import random
import statistics
import tempfile
import time
from pathlib import Path

from teresis import MemoryStore

QUERIES = """saffron risotto
bicycle repair
kyoto itinerary
passport renewal
marathon training
dentist appointment
guitar lessons
wedding invitation
orchid watering
cabinet hinges
museum tickets
balcony flowers
chocolate muffins
grocery list
mortgage payment
piano practice
airport shuttle
camping supplies
kitchen faucet
luggage storage
network printer
phoenix launch
hiking boots
camera lens
hotel booking
birthday gift
ramen recipe
volleyball tournament
sydney conference
coffee grinder""".splitlines()
WORDS = ("deployment migration schema database release project calendar meeting travel weekend lunch "
         "checklist laptop team server rollback upgrade testing staging backup failure notes weekly "
         "design review customer invoice planning budget alert").split()


def records(n):
    rng = random.Random(32)
    for i in range(n):
        topic = QUERIES[(i // 500) % len(QUERIES)] if i % 500 == 0 else " ".join(rng.sample(WORDS, 6))
        yield {"id": f"m{i}", "scope": "global", "kind": "fact",
               "content": f"Account client{i % 1000} {topic} item{i}", "created_at": 1700000000 + i}


def measure(store, queries):
    times, results = [], []
    for query in queries:
        start = time.perf_counter()
        hits = store.recall(query, explain=True)
        times.append((time.perf_counter() - start) * 1000)
        if not hits:
            raise ValueError(f"No hits for {query}")
        results.append([(m.id, m.score, m.why) for m in hits])
    digest = hashlib.sha256(json.dumps(results, sort_keys=True).encode()).hexdigest()
    return dict(queries=len(times), median_ms=statistics.median(times), mean_ms=statistics.mean(times),
                sha256=digest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=100_000)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, MemoryStore(
        Path(tmp) / "store.db", clock=lambda: 1800000000, embedder=None, reranker=None
    ) as store:
        store.import_(records(args.rows))
        store.recall("weekly review", touch=False)
        print("selective", measure(store, QUERIES))
        print("broad", measure(store, [f"{a} {b}" for a, b in zip(WORDS[::2], WORDS[1::2])]))
