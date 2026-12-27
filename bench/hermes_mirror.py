"""Time explicit Hermes mirror hooks against a large synthetic private profile.

Run the same command on each version using its native extension. Journal creation,
provider startup and result verification are outside the timed sections.
"""

import argparse
import json
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter_ns, process_time_ns

from teresis.agent_store import AgentStore, Entry
from teresis.hermes_agent import JournalProvider


def measure(size, repeats):
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        path = home / "teresis/memory.agent"
        path.parent.mkdir(mode=0o700)
        with AgentStore(path) as store:
            # Put the old mirrors behind unrelated records in newest-first order.
            store.write("originals", [Entry(f"@hermes/memory/fixture{i}", f"Desk {i} in Kyoto")
                                      for i in range(repeats)])
            for base in range(0, size, 1024):
                store.write(f"seed-{base}", [Entry(f"note/{n}", f"Weekly archive {n} for the design team")
                                             for n in range(base, min(base + 1024, size))])
        provider = JournalProvider({"db_path": str(path)})
        provider.initialize("benchmark", hermes_home=home)
        times, cpu = {}, {}

        def hook(case, action, content, previous=None):
            start, work = perf_counter_ns(), process_time_ns()
            provider.on_memory_write(action, "memory", content, {"previous_content": previous})
            times.setdefault(case, []).append((perf_counter_ns() - start) / 1e6)
            cpu.setdefault(case, []).append((process_time_ns() - work) / 1e6)

        try:
            for i in range(repeats):
                original, changed = f"Desk {i} in Kyoto", f"Desk {i} in Nagoya"
                hook("duplicate_old", "add", original)
                hook("replace_old", "replace", changed, original)
                hook("add_new", "add", f"New desk {i} in Tokyo")
                hook("remove_recent", "remove", changed)
        finally:
            provider.shutdown()
        with AgentStore(path) as store:
            recent, total = store.browse(limit=repeats)
            assert total == size + repeats
            assert {r.text for r in recent} == {f"New desk {i} in Tokyo" for i in range(repeats)}
            for i in range(repeats):
                assert not store.get(f"@hermes/memory/fixture{i}").id
                assert store.history(f"@hermes/memory/fixture{i}")[0].text == f"Desk {i} in Nagoya"
        return {"background_records": size, "repeats": repeats,
                "median_ms": {key: round(median(values), 4) for key, values in times.items()},
                "median_cpu_ms": {key: round(median(values), 4) for key, values in cpu.items()}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", type=int, default=10000)
    parser.add_argument("--repeats", type=int, default=7)
    args = parser.parse_args()
    print(json.dumps(measure(args.size, args.repeats)))
