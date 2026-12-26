"""Compare two native builds on the same disk journal, using public calls only.

Run with PYTHONPATH=src python bench/continuation/suggest.py /path/to/baseline/src
where both source trees contain their own built extension.
Optionally pass a third build after the baseline to compare all six orders.
"""
from itertools import permutations
import json
import os
from pathlib import Path
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

from teresis.agent_store import AgentStore, Entry


def seed(path, count, events):
    rng = random.Random(714)
    with AgentStore(path) as db:
        for i in range(0, count, 500):
            batch = [Entry(f"project/{j % 10}/{j}", f"task {j}") for j in range(i, i + 500)]
            head = db.write(f"seed{i}", batch).revision
        for i in range(events):
            team = i % 10
            keys = [f"project/{team}/{j}" for j in rng.sample(range(team, count, 10), 5)]
            head = db.work(f"work{i}", f"agent{i % 8}", keys, version=head).revision
        db.index()
        return head


def measure(path, head):
    results = []
    times = {}
    with AgentStore(path) as db:
        assert db.sync("agent0").head == head
        for label, prefix in [("new", "project/0/new"), ("existing", "project/0/"),
                              ("root", "inbox/"), ("mixed", "project/"), ("after_write", "inbox/"),
                              ("team", "project/")]:
            samples = []
            for i in range(50 if label == "after_write" else 200):
                if label == "after_write":
                    edit = db.write(f"edit{i}", [Entry("project/0/0", str(i))])
                    assert edit.revision == head + i + 1
                suffix = f"{i % 10}/draft{i}" if label == "mixed" else str(i * 10)
                key = prefix + suffix
                if label == "team":
                    # Eight reads per edit, including two project fallbacks.
                    turn, reader = divmod(i, 8)
                    team = turn % 10
                    if not reader:
                        edit = db.write(f"team{turn}", [Entry(f"project/{team}/{team}", str(turn))])
                        assert edit.revision == head + 51 + turn
                    key = f"project/{team}/{team + reader * 10}"
                    if reader >= 4:
                        key = f"project/{team}/draft{i}" if reader < 6 else f"inbox/draft{i}"
                start = time.perf_counter_ns()
                hits = db.suggest(key)
                samples.append(time.perf_counter_ns() - start)
                results.append([(h.key, h.id, h.latest, h.support, h.depth, h.exact, h.weight) for h in hits])
            times[label] = [round(t / 1000, 2) for t in
                            (samples[0], statistics.median(samples), statistics.mean(samples))]
    print(json.dumps([times, results]))


if __name__ == "__main__":
    if sys.argv[1] == "--measure":
        measure(sys.argv[2], int(sys.argv[3]))
    else:
        builds = [sys.argv[1], "src", *sys.argv[2:]]
        for count, events in [(2000, 500), (2000, 2000), (100000, 5000)]:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "seed.agent"
                head = seed(path, count, events)
                reference = None
                for source in (s for order in permutations(builds) for s in order):
                    copy = Path(tmp) / "team.agent"
                    shutil.copyfile(path, copy)
                    shutil.copyfile(f"{path}-index", f"{copy}-index")
                    output = subprocess.check_output(
                        [sys.executable, __file__, "--measure", copy, str(head)], env=dict(os.environ, PYTHONPATH=source))
                    times, results = json.loads(output)
                    if reference is None:
                        reference = results
                    assert results == reference
                    print(count, head, source, "first/median/mean us", times, flush=True)
