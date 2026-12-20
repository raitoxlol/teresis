"""Check the recorded counts and compare every non-timing field with a replay."""
import argparse
import gzip
import json
from pathlib import Path
from statistics import median

from .data import EXPECTED, RECALL
from .live import summary
from .retrieval import LIMITS

EVENT_ROWS = {"projects": 633, "corrections": 633, "intervals": 38099, "live": 30095}
CLOCKS = {"us", "read_ns", "write_ns"}


def load(root, name):
    with gzip.open(root / (name + ".jsonl.gz"), "rt") as f:
        return list(map(json.loads, f))


def untimed(row):
    if isinstance(row, dict):
        return {k: untimed(v) for k, v in row.items() if k not in CLOCKS}
    if isinstance(row, list):
        return list(map(untimed, row))
    return row


def compare(name, left, right):
    if len(left) != len(right):
        raise ValueError(f"{name} changed length")
    for i, (a, b) in enumerate(zip(left, right)):
        if untimed(a) != untimed(b):
            raise ValueError(f"{name} changed at row {i}")


def validate_questions(name, rows):
    dataset = name.split("/")[-1]
    limits = ((8, 4096),) if dataset in RECALL else (LIMITS if dataset in ("lme", "lme-m") else LIMITS[:1])
    ids = {r["id"] for r in rows}
    expected = {(i, k, b) for i in ids for k, b in limits}
    if len(ids) != EXPECTED[dataset] or len(rows) != len(expected) or {
            (r["id"], r["k"], r["budget"]) for r in rows} != expected:
        raise ValueError(f"{name} incomplete or repeated questions")
    methods = {"original", "pair", "both"}
    if name.startswith("retrieval/"):
        methods.update(("speaker", "complete"))
    for r in rows:
        if set(r["methods"]) != methods:
            raise ValueError(f"{name} missing method")
        for m in r["methods"].values():
            if name.startswith("retrieval/"):
                windows = m["windows"]
                if (len({doc for doc, _, _ in windows}) != len(windows) or len(windows) > r["k"]
                        or any(doc < 0 or offset < 0 or size < 1 for doc, offset, size in windows)
                        or sum(size for _, _, size in windows) > r["budget"]):
                    raise ValueError(f"{name} invalid windows")
            elif not 0 <= m["size"] <= r["budget"]:
                raise ValueError(f"{name} exceeded byte budget")


def audit(root, replay=None):
    def check(name):
        data = load(root, name)
        if replay:
            compare(name, data, load(replay, name))
        print(name, len(data))
        return data

    for dataset in EXPECTED:
        kinds = ["answers"] if dataset in {"drop", "coqa"} else ["answers", "retrieval"]
        for kind in kinds:
            name = f"{kind}/{dataset}"
            validate_questions(name, check(name))
    for name, size in EVENT_ROWS.items():
        rows = check(name)
        if len(rows) != size or any(r["correct"] is not True for r in rows):
            raise ValueError(f"{name} incomplete or incorrect")
        if name == "live":
            summary(rows)
        if name == "intervals":
            print("backwards", sum(r["days"] < 0 for r in rows), "same day", sum(r["days"] == 0 for r in rows))
        if name == "corrections":
            print("changed dates", sum(r["corrected"] for r in rows if r["window"] == "all"))
        if name in ("live", "projects") and (root / "timings").exists():
            variants = ("sorted", "incremental") if name == "live" else ("scan", "cached")
            for variant in variants:
                for i in (1, 2, 3):
                    trial = f"timings/{variant}-{i}"
                    # The first incremental replay is the main live file.
                    if variant == "incremental" and i == 1:
                        continue
                    other = load(root, trial)
                    compare(trial, rows, other)
                    if name == "live":
                        print(trial, end=" ")
                        summary(other)
                    else:
                        cold = [r["us"] for r in other if r["window"] == "all"]
                        rest = [r["us"] for r in other if r["window"] != "all"]
                        print(trial, "first read per project in us", cold, "month median in us", median(rest))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("results", type=Path)
    cli.add_argument("--compare", type=Path)
    args = cli.parse_args()
    audit(args.results, args.compare)
