"""Compare complete local Hermes turns in separate checkouts with PYTHONHASHSEED=42.

PYTHONPATH=src:tests python bench/hermes_cycles.py 20000
"""
import hashlib
import json
import random
import statistics
import sys
import time

from test_capture_completeness import CaptureTests
from teresis import clients

WORDS = """The team discussed deployment steps for the production cluster and decided to hold updates
until staging tests complete. We checked logs from several machines and found errors when opening database
connections after applying changes. Next time verify performance before rolling back and keep monitoring
active until all services respond again. Yesterday operators replaced broken hardware across three regions
and adjusted alert thresholds following an unexpected outage during maintenance. Build artifacts must be
signed using approved tools then uploaded into storage buckets with limited access.""".split()


def measure(size):
    fixture = CaptureTests()
    try:
        fixture.setUp()
        provider = fixture.p
        store = provider._store
        rng = random.Random(23)
        now = 1800000000
        store.clock = lambda: now
        scope = provider._scope
        target = "Atlas release ticket {} needs violet review from finance before shipping."
        rows = [dict(id=f"ab{i:014x}", scope=scope, kind="episode", source="hermes:cli",
                     created_at=1700000000 + i, updated_at=1700000000 + i,
                     content=target.format(i) if i % max(1, size // 40) == 0 else
                     f"Incident {i} " + " ".join(rng.sample(WORDS, 64))) for i in range(size)]
        rows.extend(dict(id=f"cd{i:014x}", scope=scope, content=f"Region {i} uses staging servers.",
                         created_at=1700000000 + i, updated_at=1700000000 + i) for i in range(100))
        rows.append(dict(id="deadbeef12345678", scope="hermes/sibling", created_at=1700000000,
                         content="PRIVATE " + target.format(0)))
        imported = store.import_(rows)
        assert imported == len(rows)
        history, outputs, times = [], [], []
        # Only the temporary directory varies between runs. Stabilize capture IDs.
        store.native_dialogue.home_id = "synthetic"
        for i in range(25):
            now += 60
            ticket = i * max(1, size // 40)
            query = f"Does Atlas ticket {ticket} need violet review from finance before shipping?"
            reply = f"Team {i} approved the deployment for Tuesday on ticket {ticket}."
            history.extend([dict(role="user", content=query), dict(role="assistant", content=reply)])
            start = time.perf_counter()
            text = provider.prefetch(query)
            provider.sync_turn(query, reply, messages=history)
            times.append((time.perf_counter() - start) * 1000)
            assert text and not provider._last_error and "PRIVATE" not in text
            outputs.append((text, provider._last_ids, provider._last_reasons))
        captured = [m for m in store.export() if m["created_at"] >= 1800000000]
        assert len(captured) == 50, len(captured)
        clients.grant(store, "runner", scope, write=True)
        restricted = fixture.provider(client="runner")
        restricted._store.clock = store.clock
        granted = restricted.prefetch(query)
        assert granted and "PRIVATE" not in granted
        clients.revoke(store, "runner")
        assert restricted.prefetch(query) == "" and not restricted._last_error
        restricted.sync_turn("Please check the forbidden release.", "Checked the forbidden release.")
        assert store._conn.execute("SELECT count(*) FROM memories").fetchone()[0] == imported + 50
        digest = hashlib.sha256(json.dumps([outputs, captured], sort_keys=True).encode()).hexdigest()
        print(size, "cold ms", round(times[0], 2), "median ms", round(statistics.median(times[5:]), 2), digest)
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    measure(int(sys.argv[1]))
