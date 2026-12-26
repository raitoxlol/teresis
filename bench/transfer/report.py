"""Check every stored proposal, decision and source against its fixed window."""
import argparse
import json
from pathlib import Path

from bench.cases import report as examples
from bench.relations import report as prior
from .evaluate import COUNTS, UNKNOWN
from .learn import bucket

DEFAULTS = Path(__file__).resolve().parents[1]/"results"/"transfer"


def index(root):
    data = json.loads((root/"index.json").read_text())
    if (data["search_questions"]+data["compare_questions"]+data.get("oversize", 0) != 101782
            or data["calibration"] != 12790 or data["node_bytes"] < 1):
        raise ValueError("training inputs changed")
    stats = {k: v for k, v in data.items() if not k.endswith(("_ns", "_peak_bytes"))}
    table = {(i, j): (right, n) for i, j, right, n in data["bins"]}
    if (len(table) != len(data["bins"]) or any(not 0 <= r <= n for r, n in table.values())
            or any(not (0 <= i < 8 and 0 <= j < 8) for i, j in table)
            or sum(n for _, n in table.values()) > data["calibration"]):
        raise ValueError("invalid calibration")
    return stats, table


def validate(data, absent, table):
    r = data["ranked"]
    if (r["ns"] < 0 or not 0 <= r["runner_up"] <= r["points"] <= 32*65536 or
            r["proposal"] not in prior.RIGHT | {"wrong", "abstain"} or absent and r["proposal"] in prior.RIGHT):
        raise ValueError("invalid result")
    if r["proposal"] == "abstain":
        if r["evidence"] or r["points"] or r["tie"]:
            raise ValueError("unexpected quote")
        reason = "no quote"
    else:
        (j, a, n), = r["evidence"]
        if not any(j == doc and lo <= a < a+n <= lo+size for doc, lo, size in data["windows"]):
            raise ValueError("invalid citation")
        right, count = table.get(bucket(r), (0, 0))
        reason = "" if 2*right > count else "low support"
        if (r["points"] or r["tie"]) and r["tie"] != (r["points"] == r["runner_up"]):
            raise ValueError("invalid tie flag")
        if r["tie"]:
            reason = "tie"
    if reason != r["reason"] or r["answer"] != ("abstain" if reason else r["proposal"]):
        raise ValueError("unexpected abstention policy")


def read(root, name, table):
    rows = prior.load(root, name)
    if name in examples.COUNTS:
        saved = examples.read(examples.DEFAULTS, name)
        for original, result in zip(saved, rows, strict=True):
            if original["index"] != result["index"] or set(original["methods"]) != set(result["methods"]):
                raise ValueError("incorrect pairing")
            for mode, record in result["methods"].items():
                original["methods"][mode]["ranked"] = record
        rows = saved
    else:
        prior.validate(rows, name, counts=COUNTS, negatives=UNKNOWN)
        for row in rows:
            examples.validate(row)
    for row in rows:
        for data in row["methods"].values():
            validate(data, row["absent"], table)
    return rows


def paired(rows, mode, reader, metric):
    won = lost = 0
    for row in rows:
        data = row["methods"][mode]
        old = data["examples"]["answer"] in prior.RIGHT
        new = data[reader][metric] in prior.RIGHT
        won += new and not old
        lost += old and not new
    return won, lost


def show(name, rows):
    print(name, len(rows), "unknown", sum(r["absent"] for r in rows))
    print("right, equivalent (included), wrong, declined, false claims, precision %, gained/lost vs value,"
          " right with labeled source | gained/lost vs counts | µs p50 p95 p99")
    for mode in rows[0]["methods"]:
        print(prior.NAMES[mode], "empty searches", sum(not row["methods"][mode]["windows"] for row in rows))
        for reader in (*examples.READERS, "ranked"):
            times = sorted(r["methods"][mode][reader]["ns"] for r in rows)
            us = [round(times[(p*len(times)-1)//100]/1000, 1) for p in (50, 95, 99)]
            for metric in (("answer", "proposal") if reader == "ranked" else ("answer",)):
                o = prior.outcomes(rows, mode, reader, metric)
                print(reader, metric, *o.values(), "|", *paired(rows, mode, reader, metric), "|", *us)
            if name in ("lme", "lme-m"):
                print(reader, "complete evidence", *prior.outcomes(rows, mode, reader, intact=True).values())
    old, new = [prior.outcomes(rows, "pair", k) for k in ("value", "ranked")]
    if name in ("lme", "lme-m", "quac", "qasper"):
        print("progress test", examples.met(name, old, new))
    print("safety minimum", new["false"] == 0 and new["right"] >= old["right"]
          and new["right"] > 0 and new["right"] >= 9*new["wrong"])


def main(root, replay):
    stats, table = index(root)
    if replay and stats != index(replay)[0]:
        raise ValueError("index changed")
    combined = []
    for name in COUNTS:
        rows = read(root, name, table)
        if replay:
            prior.compare(rows, read(replay, name, table))
        show(name, rows)
        if name in examples.DOMAINS:
            combined.extend(rows)
    show("doqa", combined)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", nargs="?", type=Path, default=DEFAULTS)
    cli.add_argument("--replay", type=Path)
    args = cli.parse_args()
    main(args.root, args.replay)
