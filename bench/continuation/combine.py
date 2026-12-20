"""Require one outcome per task from the prespecified, deep and durable runs."""
import json
from pathlib import Path
import sys


def combine(raw, audit, durable):
    with raw.open() as a, audit.open() as b, durable.open() as c:
        for row, deeper, live in zip(a, b, c, strict=True):
            (name, task, ranks), deep, production = map(json.loads, (row, deeper, live))
            if deep[:2] != [name, task] or production[:2] != [name, task]:
                raise ValueError("task order mismatch")
            if ranks["scope"][0] != production[2]["scope"][0]:
                raise ValueError(f"prototype mismatch on {task}")
            ranks["prototype"] = ranks["scope"]
            ranks.update(production[2])
            ranks.update({"all_"+k: v for k, v in deep[2].items()})
            yield name, task, ranks


if __name__ == "__main__":
    for item in combine(*map(Path, sys.argv[1:])):
        print(json.dumps(item, separators=(",", ":")))
