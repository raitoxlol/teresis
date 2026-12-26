"""Alternate two builds on the same journal. Worker startup, IPC and grading are outside timers."""
import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile

from teresis import _mmap_native
from teresis.agent_store import AgentStore
from .packages import RELATIONS, SCOPE, snapshot
from .refresh import DAYS, apply, materialize


def digest(values):
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def prepare(inputs, root):
    records = {}
    with AgentStore(root/"builds.agent") as db:
        for day in DAYS:
            new, oracle, _ = snapshot(inputs, day)
            if not records:
                names = sorted(oracle)
                (root/"names.json").write_text(json.dumps(names))
            at, _ = apply(db, day, records, new)
            records = new
            expected = digest({k: oracle.get(k, ("missing", None)) for k in names})
            yield day, at, expected
        at, _ = apply(db, "rewrite", {}, records)
        yield "rewrite", at, expected


def serve(root):
    names = json.loads((root/"names.json").read_text())
    with AgentStore(root/"builds.agent") as db:
        with open(_mmap_native.__file__, "rb") as f:
            print(sys.version.split()[0], hashlib.file_digest(f, "sha256").hexdigest(), flush=True)
        start = prior = updated = None
        for line in sys.stdin:
            previous, at, method = json.loads(line)
            if start != previous:
                prior = updated if updated is not None else db.resolve_many(SCOPE, names, RELATIONS, at=previous)
                if prior.revision != previous:
                    raise ValueError("wrong baseline")
                start = previous
            state, rows, changed, times = materialize(db, names, at, prior if method == "refresh" else None)
            if method == "refresh":
                updated = state
            print(json.dumps([digest(rows), digest(changed), len(changed), times]), flush=True)
            del state, rows, changed


@contextmanager
def worker(python, root):
    cmd = [python, "-W", "error::ResourceWarning", "-m", "bench.relations.paired", "--serve", root]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as p:
        try:
            yield p
        finally:
            p.stdin.close()
    if p.returncode:
        raise RuntimeError("benchmark worker failed")


def compare(inputs, root, before, after):
    days = list(prepare(inputs, root))
    previous = days[0][1]
    with worker(before, root) as old, worker(after, root) as new:
        a, b = old.stdout.readline().split()
        c, d = new.stdout.readline().split()
        if a != c or b == d:
            raise ValueError("use two different native builds and the same Python version")
        for i, (day, at, expected) in enumerate(days):
            changes = None
            trials = []
            for j in range(4):
                pair = [("before", old), ("after", new)]
                methods = ["rebuild", "refresh"]
                if (i+j) % 2:
                    pair.reverse()
                if (i+j//2) % 2:
                    methods.reverse()
                trial = {}
                for label, p in pair:
                    trial[label] = {}
                    for method in methods:
                        print(json.dumps([previous, at, method]), file=p.stdin, flush=True)
                        answers, delta, count, t = json.loads(p.stdout.readline())
                        if answers != expected or method == "rebuild" and delta != answers:
                            raise ValueError("answers disagree with SQL")
                        if method == "refresh":
                            if changes is not None and (delta, count) != changes:
                                raise ValueError("changed entries differ")
                            changes = delta, count
                        trial[label][method] = t
                trials.append(trial)
            previous = at
            yield day, dict(answers=expected, changes=changes[0], changed=changes[1], trials=trials)


def report(days):
    if list(days) != [*DAYS, "rewrite"] or any(len(d["trials"]) != 4 for d in days.values()):
        raise ValueError("incomplete paired results")
    if days[DAYS[0]]["changed"] or days[DAYS[-1]]["answers"] != days["rewrite"]["answers"]:
        raise ValueError("unexpected control result")
    print("Median milliseconds before / after. Each cell includes four trials per date.")
    groups = {"daily": DAYS[1:], "unchanged": DAYS[:1], "rewrite": ["rewrite"]}
    for label, dates in groups.items():
        trials = [trial for day in dates for trial in days[day]["trials"]]
        for method in ("rebuild", "refresh"):
            for cost in ("call_ns", "with_answers_ns"):
                before = [t["before"][method][cost] for t in trials]
                after = [t["after"][method][cost] for t in trials]
                print(label, method, cost.removesuffix("_ns"), round(median(before)/1e6, 3),
                      round(median(after)/1e6, 3), "faster in", sum(b < a for a, b in zip(before, after)),
                      "of", len(trials))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--serve":
        serve(Path(sys.argv[2]))
    elif len(sys.argv) == 3 and sys.argv[1] == "--report":
        report(json.loads(Path(sys.argv[2]).read_bytes()))
    else:
        cli = argparse.ArgumentParser(description=__doc__)
        cli.add_argument("inputs", type=Path)
        cli.add_argument("scratch", type=Path)
        cli.add_argument("before", type=Path, help="Python with the original wheel")
        cli.add_argument("after", type=Path, help="Python with the packed wheel")
        args = cli.parse_args()
        with tempfile.TemporaryDirectory(dir=args.scratch) as tmp:
            results = dict(compare(args.inputs, Path(tmp), args.before, args.after))
            print(json.dumps(results, indent=2))
