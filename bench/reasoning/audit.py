"""Check the recorded counts and compare every non-timing field with a replay."""
import argparse
from collections import Counter
import gzip
import json
from pathlib import Path
from statistics import median

from .data import EXPECTED, RECALL
from .live import summary
from .retrieval import LIMITS, NAMES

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
    if name.startswith("controls/"):
        methods = {"speaker", "complete"}
    elif name.startswith("retrieval/"):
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


def validate_evidence(dataset, answers, retrieval=None):
    """Recheck the stored grades and citations without opening the source text."""
    single = dataset in ("drop", "coqa")
    if single != (retrieval is None):
        raise ValueError(f"{dataset} requires its own source format")
    for a, r in zip(answers, answers if single else retrieval, strict=True):
        if any(a[k] != r[k] for k in ("id", "k", "budget", "absent")):
            raise ValueError(f"{dataset} mismatched question")
        support = {0} if single else set(r["support"])
        for mode, m in a["methods"].items():
            if single:
                available = {0} if m["size"] else set()
            else:
                windows = r["methods"][mode]["windows"]
                if m["size"] != sum(n for _, _, n in windows):
                    raise ValueError(f"{dataset} changed excerpt size")
                available = {doc for doc, _, _ in windows}
            if dataset in RECALL:
                continue  # No short-answer labels in the trace sets.
            readers = [m]
            if (a["k"], a["budget"]) == LIMITS[0]:
                readers.append(m.get("spans"))
            allowed = {"abstain", "wrong"} if a["absent"] else {"abstain", "wrong", "exact", "equivalent"}
            for reader in readers:
                if not reader:
                    raise ValueError(f"{dataset} missing reader")
                cited = set(reader["cited"])
                declined = reader["answer"] == "abstain"
                if (reader["answer"] not in allowed or reader["copy"] not in allowed or
                        (declined and reader["copy"] != "abstain") or bool(reader["reason"]) != declined or
                        bool(cited) == declined or not cited <= available or reader["overlap"] != bool(cited & support)):
                    raise ValueError(f"{dataset} inconsistent answer or citation")


def intact_answers(answers, retrieval):
    """After scoring, separate incomplete sources from failures to use complete ones."""
    for mode in ("original", "pair", "both"):
        outcomes = Counter(
            a["methods"][mode]["spans"]["answer"]
            for a, r in zip(answers, retrieval, strict=True)
            if not a["absent"] and (a["k"], a["budget"]) == LIMITS[0] and r["methods"][mode]["intact"]
        )
        print(NAMES[mode], "with every source in full", sum(outcomes.values()),
              "correct", outcomes["exact"] + outcomes["equivalent"],
              "wrong", outcomes["wrong"], "declined", outcomes["abstain"])


def audit(root, replay=None):
    def check(name):
        data = load(root, name)
        if replay:
            compare(name, data, load(replay, name))
        print(name, len(data))
        return data

    for dataset in EXPECTED:
        answers = check(f"answers/{dataset}")
        validate_questions(f"answers/{dataset}", answers)
        retrieval = None
        if dataset not in {"drop", "coqa"}:
            retrieval = check(f"retrieval/{dataset}")
            validate_questions(f"retrieval/{dataset}", retrieval)
        validate_evidence(dataset, answers, retrieval)
        if dataset in ("lme", "lme-m"):
            intact_answers(answers, retrieval)
            controls = check(f"controls/{dataset}")
            validate_questions(f"controls/{dataset}", controls)
            validate_evidence(dataset, controls, retrieval)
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
