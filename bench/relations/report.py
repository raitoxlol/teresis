"""Check the anonymized proof traces and summarize all paired outcomes."""
import argparse
from collections import Counter
from pathlib import Path

from bench.reasoning.audit import load
from bench.reasoning.retrieval import NAMES
from .evaluate import BUDGET, COUNTS, K, NEGATIVES

RIGHT = {"exact", "equivalent"}
READERS = ("statement", "value", "plain", "dictionary")
DEFAULTS = Path(__file__).resolve().parents[1] / "results" / "relations"


def validate(rows, name, *, counts=COUNTS, negatives=NEGATIVES):
    if len(rows) != counts[name] or sum(r["absent"] for r in rows) != negatives[name]:
        raise ValueError("incorrect number of questions")
    long_history = name in ("lme", "lme-m")
    modes = set(NAMES) if long_history else {"pair"}
    for i, row in enumerate(rows):
        if row["index"] != i or set(row["methods"]) != modes:
            raise ValueError("missing or reordered result")
        for data in row["methods"].values():
            hits = {j: (o, o+n) for j, o, n in data["windows"]}
            if (len(hits) != len(data["windows"]) or len(hits) > K or
                    sum(b-a for a, b in hits.values()) > BUDGET or
                    any(j < 0 or a < 0 or b <= a for j, (a, b) in hits.items())):
                raise ValueError("invalid input windows")
            for reader in READERS:
                result = data[reader]
                grade = result["answer"]
                proposed = result.get("proposal", grade)
                if (result["ns"] < 0 or proposed not in RIGHT | {"abstain", "wrong"} or
                        grade not in {"abstain", proposed} or row["absent"] and proposed in RIGHT):
                    raise ValueError("invalid grade")
                if reader in READERS[:2]:
                    if set(result["cited"]) - hits.keys() or bool(result["cited"]) != (grade != "abstain"):
                        raise ValueError("bad source ID")
                    continue
                if (bool(result["reason"]) != (grade == "abstain") or
                        bool(result["evidence"]) != (proposed != "abstain") or
                        bool(result["op"]) != bool(result["evidence"])):
                    raise ValueError("invalid proposal")
                for j, start, n in result["evidence"]:
                    if j not in hits or n < 1 or not hits[j][0] <= start < start+n <= hits[j][1]:
                        raise ValueError("citation outside the window")


def outcomes(rows, mode, reader, metric="answer", *, intact=False):
    pos, neg = Counter(), Counter()
    won = lost = cited = 0
    for row in rows:
        data = row["methods"][mode]
        if intact and not data["intact"]:
            continue
        answer = data[reader]
        grade = answer[metric]
        if row["absent"]:
            neg[grade] += 1
            continue
        pos[grade] += 1
        right = grade in RIGHT
        baseline = data["value"]["answer"] in RIGHT
        won += right and not baseline
        lost += baseline and not right
        ids = answer.get("cited", [e[0] for e in answer.get("evidence", [])])
        cited += right and bool(set(ids).intersection(row["support"]))
    correct = pos["exact"] + pos["equivalent"]
    made = correct + pos["wrong"] + neg["wrong"]
    return dict(right=correct, equivalent=pos["equivalent"], wrong=pos["wrong"], declined=pos["abstain"],
                false=neg["wrong"], precision=round(100*correct/made, 1) if made else None,
                won=won, lost=lost, with_source=cited)


def compare(left, right):
    for a, b in zip(left, right, strict=True):
        def untimed(row):
            return {k: untimed(v) for k, v in row.items() if k != "ns"} if isinstance(row, dict) else row
        if untimed(a) != untimed(b):
            raise ValueError(f"non-timing field changed on question {a['index']}")


def main(root, replay):
    for dataset in COUNTS:
        rows = load(root, dataset)
        validate(rows, dataset)
        if replay is not None:
            other = load(replay, dataset)
            validate(other, dataset)
            compare(rows, other)
        print(dataset, len(rows), "unknown", NEGATIVES[dataset])
        print("reader: right, equivalent (included), wrong, declined, false answers on unknowns,"
              " precision %, newly correct, lost, correct with labeled source | µs p50 p95 p99")
        for mode in rows[0]["methods"]:
            print(NAMES[mode], "empty searches", sum(not row["methods"][mode]["windows"] for row in rows))
            for reader in READERS:
                times = sorted(row["methods"][mode][reader]["ns"] for row in rows)
                us = [round(times[(p*len(times)-1)//100]/1000, 1) for p in (50, 95, 99)]
                print(reader, *outcomes(rows, mode, reader).values(), "|", *us)
                if reader in READERS[2:]:
                    print(reader, "without refusals", *outcomes(rows, mode, reader, "proposal").values())
                if dataset in ("lme", "lme-m"):
                    print(reader, "with complete evidence", *outcomes(rows, mode, reader, intact=True).values())


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", nargs="?", type=Path, default=DEFAULTS)
    cli.add_argument("--replay", type=Path)
    args = cli.parse_args()
    main(args.root, args.replay)
