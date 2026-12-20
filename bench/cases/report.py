"""Audit every window and decision and compare the fixed answer and error goals."""
import argparse
import json
from pathlib import Path

from bench.relations import report as audit
from .evaluate import COUNTS, DOMAINS, checked

DEFAULTS = Path(__file__).resolve().parents[1]/"results"/"cases"
READERS = (*audit.READERS, "examples")


def validate(row):
    for data in row["methods"].values():
        r = data["examples"]
        spans = r["evidence"]
        reason = r["reason"]
        if (r["ns"] < 0 or not 0 <= r["stable"] <= 5 or not 0 <= r["anchors"] <= r["terms"] <= 64
                or r["proposal"] not in audit.RIGHT | {"wrong", "abstain"}
                or row["absent"] and r["proposal"] in audit.RIGHT
                or r["answer"] != ("abstain" if reason else r["proposal"])):
            raise ValueError("invalid grade")
        if r["proposal"] == "abstain":
            if spans or r["anchors"] or r["stable"] or reason != "no quote":
                raise ValueError("unexpected evidence")
            continue
        if not r["anchors"] or len(spans) != 1 or reason not in ("", "tie", "unstable"):
            raise ValueError("invalid proposal")
        if reason != "tie" and bool(reason) != (r["stable"] != 5):
            raise ValueError("stability rule changed")
        j, pos, n = spans[0]
        if not any(j == doc and off <= pos < pos+n <= off+size for doc, off, size in data["windows"]):
            raise ValueError("quote outside the supplied window")


def read(root, name):
    rows = audit.load(root, name)
    checked(rows, name)
    for row in rows:
        validate(row)
    return rows


def index(root):
    info = json.loads((root/"index.json").read_text())
    if info.pop("ns") <= 0 or info["available"] != 78116 or not 0 < info["indexed"] <= 78116 or info["bytes"] < 1:
        raise ValueError("unexpected book")
    return info


def met(name, old, new):
    if name in ("lme", "lme-m"):
        return new["right"] >= 2*old["right"] and new["wrong"] <= old["wrong"] and new["false"] <= old["false"]
    # Compare fractions before rounding. Both readers have made at least one answer.
    return (new["right"] > old["right"] and
            new["right"]*(old["wrong"]+old["false"]) >= old["right"]*(new["wrong"]+new["false"]))


def show(name, rows):
    print(name, len(rows), "unknown", sum(r["absent"] for r in rows))
    print("reader: right, equivalent (included), wrong, declined, false answers on unknowns,"
          " precision %, newly correct, lost, correct with labeled source | µs p50 p95 p99")
    for mode in rows[0]["methods"]:
        print(audit.NAMES[mode], "empty searches", sum(not row["methods"][mode]["windows"] for row in rows))
        for reader in READERS:
            times = sorted(row["methods"][mode][reader]["ns"] for row in rows)
            us = [round(times[(p*len(times)-1)//100]/1000, 1) for p in (50, 95, 99)]
            results = audit.outcomes(rows, mode, reader)
            print(reader, *results.values(), "|", *us)
            if reader in READERS[2:]:
                print(reader, "without refusals", *audit.outcomes(rows, mode, reader, "proposal").values())
            if name in ("lme", "lme-m"):
                print(reader, "with complete evidence", *audit.outcomes(rows, mode, reader, intact=True).values())
    old, new = [audit.outcomes(rows, "pair", k) for k in ("value", "examples")]
    if name in ("lme", "lme-m", "quoref", "doqa"):
        print("progress test", met(name, old, new))
    print("clears answer safety minimum", new["false"] == 0 and new["right"] >= old["right"]
          and new["right"] > 0 and new["right"] >= 9*new["wrong"])


def main(root, replay):
    stats = index(root)
    print((root/"index.json").read_text())
    if replay and stats != index(replay):
        raise ValueError("example book changed")
    combined = []
    for name in COUNTS:
        rows = read(root, name)
        if replay:
            audit.compare(rows, read(replay, name))
        show(name, rows)
        if name in DOMAINS:
            combined.extend(rows)
    show("doqa", combined)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", nargs="?", type=Path, default=DEFAULTS)
    cli.add_argument("--replay", type=Path)
    args = cli.parse_args()
    main(args.root, args.replay)
