"""Compare native allocation counts. Reuse one real journal for all supplied binaries."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from teresis.agent_store import AgentStore

from .packages import DATES, snapshot
from .refresh import apply


def measure(path, source, programs):
    rows, oracle, _ = snapshot(source, DATES[0])
    with AgentStore(path) as db:
        apply(db, DATES[0], {}, rows)
    names = "".join(k+"\n" for k in sorted(oracle))
    totals = []
    for binary in programs:
        output = subprocess.check_output([binary.resolve(), path], text=True, input=names)
        count, builds, built, updates, copied = map(int, output.split())
        if count != len(oracle):
            raise ValueError("incomplete input")
        totals.append(dict(questions=count, rebuild_calls=builds, rebuild_bytes=built,
                           refresh_calls=updates, refresh_bytes=copied))
    return totals


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("inputs", type=Path)
    cli.add_argument("scratch", type=Path)
    cli.add_argument("program", type=Path, nargs="+")
    args = cli.parse_args()
    with tempfile.TemporaryDirectory(dir=args.scratch) as tmp:
        print(json.dumps(measure(Path(tmp)/"allocations.agent", args.inputs, args.program), indent=2))
