"""Aggregate every ranked outcome. Gains/losses always refer to the candidate."""
import gzip
import json
import math
from pathlib import Path
import sys
import random


def summarize(rows):
    candidate = "scope" if "scope" in rows[0] else "copy"
    n = len(rows)
    report = {"n": n}
    for method in rows[0]:
        ranks = [r[method][0] for r in rows]
        times = sorted(r[method][1] for r in rows)
        report[method] = dict(first=ranks.count(1), hits=n-ranks.count(0),
                              mrr5=round(sum(1/r for r in ranks if r)/n, 6),
                              gains=sum(bool(r[candidate][0]) and not r[method][0] for r in rows),
                              losses=sum(not r[candidate][0] and bool(r[method][0]) for r in rows),
                              us50=times[math.ceil(n*.5)-1], us95=times[math.ceil(n*.95)-1])
    return report


def report(path):
    groups = {}
    seen = set()
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt") as data:
        for name, task, row in map(json.loads, data):
            if (name, task) in seen:
                raise ValueError("duplicate task")
            seen.add((name, task))
            for group in (name, "all"):
                groups.setdefault(group, []).append(row)
            if name.startswith(("locomo-", "ruler_")):
                groups.setdefault(name[:6].rstrip("_"), []).append(row)
    results = {g: summarize(records) for g, records in groups.items()}
    if "all_bm25" in results["all"]:
        # Resample whole projects, preserving dependence across adjacent edits.
        rng = random.Random(143)
        projects = [v for g, v in results.items() if g != "all"]
        intervals = {}
        for method in ("bm25", "all_bm25", "all_dense", "all_expanded", "all_rrf"):
            diffs = []
            for _ in range(10000):
                sample = rng.choices(projects, k=len(projects))
                delta = sum(p["scope"]["hits"] - p[method]["hits"] for p in sample)
                diffs.append(delta / sum(p["n"] for p in sample))
            diffs.sort()
            intervals[method] = [round(diffs[i], 6) for i in (249, 9749)]
        results["project_bootstrap_95"] = intervals
    return results


if __name__ == "__main__":
    print(json.dumps(report(Path(sys.argv[1])), indent=2))
