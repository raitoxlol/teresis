"""Disk-backed synthetic cold starts. Run with PYTHONPATH=src python bench/hermes_cold.py.

Set BASE_SRC to a second src directory for alternating runs with packet parity checks.
Pass --sequence to follow a selective query with a broad one, with and without sync_turn.
Set TRIALS to override the five fresh processes per source and case.
The process and provider are fresh on every run, the OS page cache is not cleared.
"""
import os
import sys
import time


def measure():
    started = time.perf_counter()
    from teresis.hermes import TeresisMemoryProvider

    imported = time.perf_counter()
    provider = TeresisMemoryProvider(dict(db_path=os.environ["HERMES_HOME"] + "/test.db",
                                          scope="hermes/test", extra_scopes="hermes/private",
                                          client="bench", capture_turns=True, embed="", rerank=""))
    provider.initialize("cold", hermes_home=os.environ["HERMES_HOME"])
    opened = time.perf_counter()
    store = provider._store
    store.clock = lambda: 1_700_000_000.0
    assert store._conn.execute("PRAGMA database_list").fetchone()[2] == str(store.path)
    build = 0.0
    update = store._update_index

    def timed(*args):
        nonlocal build
        start = time.perf_counter()
        update(*args)
        build += time.perf_counter() - start

    store._update_index = timed
    before = time.perf_counter()
    packet = provider.prefetch(sys.argv[3])
    done = time.perf_counter()
    assert "Kestrel" in packet and "SECRET" not in packet, packet
    values = [started - float(sys.argv[2]), imported - started, opened - imported,
              build, done - before, done - float(sys.argv[2])]
    def result(text):
        return text, [(m.id, m.score) for m in provider._last_packet.memories]

    packets = [result(packet)]
    if sys.argv[4] != "single":
        build = 0.0
        if sys.argv[4] == "capture":
            provider.sync_turn("Can you check tomorrow's weather in Tokyo?", "Expect rain in the afternoon.")
        second = time.perf_counter()
        follow = provider.prefetch("What is the Kestrel release ticket?")
        end = time.perf_counter()
        assert "Kestrel" in follow and "SECRET" not in follow, follow
        packets.append(result(follow))
        values.extend([second - done, build, end - second, end - float(sys.argv[2])])
        if sys.argv[4] == "capture":
            assert store._conn.execute("SELECT count(*) FROM memories WHERE content LIKE '%weather%'").fetchone()[0]
    provider.shutdown()
    import json
    print(json.dumps([*values, packets]))


def run():
    import json
    import shutil
    import statistics
    import subprocess
    import tempfile
    from teresis import clients
    from teresis.store import MemoryStore

    sources = [os.environ["PYTHONPATH"]]
    if os.environ.get("BASE_SRC"):
        sources.append(os.environ["BASE_SRC"])
    cases = [("Where is Kestrel?", "single"), ("What is the Kestrel release ticket?", "single")]
    if "--sequence" in sys.argv:
        cases = [("Where is Kestrel?", mode) for mode in ("follow", "capture")]
    for n, suffix in ((500, ""), (20000, ""), (20000, " 担当者に確認してから公開します。")):
        with tempfile.TemporaryDirectory() as home:
            with MemoryStore(home + "/seed.db", embedder=None, reranker=None) as store:
                clients.grant(store, "bench", "hermes/test", write=True)
                store.remember("Kestrel SECRET", kind="episode", scope="hermes/private")
                now = 1_699_999_000.0
                # Keep the normal SQLite triggers while avoiding capture cost in fixture setup.
                with store.transaction() as db:
                    db.executemany(
                        "INSERT INTO memories(id,scope,kind,content,source,content_hash,created_at,updated_at) "
                        "VALUES(?,'hermes/test','episode',?,'hermes:cli',?,?,?)",
                        ((str(i), f"User: Check {'Kestrel' if i == 22 else 'service' + str(i % 70)} "
                          f"release ticket R{i} for region zone{i % 31}.\nAssistant: Deployment log records "
                          f"a pending review by team {i % 57} on build {i}.{suffix}", str(i), now, now)
                         for i in range(n)))
            for query, mode in cases:
                rows = {source: [] for source in sources}
                packet = None
                for trial in range(int(os.environ.get("TRIALS", "5"))):
                    for source in (sources if trial % 2 else reversed(sources)):
                        with tempfile.TemporaryDirectory(dir=home) as profile:
                            shutil.copyfile(home + "/seed.db", profile + "/test.db")
                            env = dict(os.environ, HERMES_HOME=profile, PYTHONPATH=source)
                            row = json.loads(subprocess.check_output(
                                [sys.executable, __file__, "measure", str(time.perf_counter()), query, mode], env=env))
                        result = row.pop()
                        assert packet is None or packet == result
                        packet = result
                        rows[source].append(row)
                for source, trials in rows.items():
                    print(source, n, "mixed" if suffix else "ASCII", query, mode,
                          "median ms (launch, import, open, build within prefetch, prefetch, total"
                          + (", capture, second build, second prefetch, cumulative" if mode != "single" else "") + ")",
                          [round(statistics.median(col) * 1000, 2) for col in zip(*trials)], flush=True)


if __name__ == "__main__":
    measure() if sys.argv[1:2] == ["measure"] else run()
