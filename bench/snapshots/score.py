"""Grade saved rankings only after retrieval. Require a complete, paired replay."""
import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path

from prepare import issues


def read(path, tasks):
    records = {}
    for line in path.read_text().splitlines():
        row = json.loads(line)
        key = (row["task"], row["revisit"])
        if key in records:
            raise ValueError(f"duplicate {key}")
        records[key] = row
    if set(records) != {(task, revisit) for task in tasks for revisit in (False, True)}:
        raise ValueError("missing or extra replay rows")
    for task in tasks:
        for field in ("hits", "paths"):
            if records[task, False][field] != records[task, True][field]:
                raise ValueError(f"{task} changed after replay")
    return records


def latency(rows, field):
    ms = sorted(r[field] / 1e6 for r in rows)
    return dict(total_s=sum(ms) / 1000, **{f"p{q}_ms": ms[math.ceil(len(ms)*q/100)-1] for q in (50, 95, 99)})


def score(root, sqlite, snapshots, current=None):
    tasks = {r["instance_id"]: r for r in issues(root, grade=True)}
    if len(tasks) != 500:
        raise ValueError("unexpected task count")
    results = {name: read(path, tasks) for name, path in [("sqlite", sqlite), ("snapshots", snapshots)]}
    if current:
        rows = [json.loads(line) for line in current.read_text().splitlines()]
        if [r["task"] for r in rows] != list(tasks):
            raise ValueError("wrong task sequence for current engine")
        results["current"] = {(r["task"], False): r for r in rows}
    report = {}
    found = {}
    for name, records in results.items():
        found[name] = set()
        quality = defaultdict(lambda: dict(issues=0, first=0, any5=0, all5=0))
        for task, row in tasks.items():
            gold = set(re.findall(r"^diff --git a/(\S+) b/\S+$", row["patch"], re.M))
            if not gold:
                raise ValueError(task)
            paths = records[task, False]["paths"]
            if gold.intersection(paths):
                found[name].add(task)
            for repo in (row["repo"], "total"):
                counts = quality[repo]
                counts["issues"] += 1
                counts["first"] += bool(gold.intersection(paths[:1]))
                counts["any5"] += bool(gold.intersection(paths))
                counts["all5"] += gold.issubset(paths)
        report[name] = dict(quality=quality)
        if name == "current":
            continue
        for revisit in (False, True):
            rows = [r for (_, past), r in records.items() if past == revisit]
            report[name]["revisit" if revisit else "forward"] = {
                field: latency(rows, field + "_ns") for field in ("update", "search")}
    pairs = [(results["sqlite"][task, False], results["snapshots"][task, False]) for task in tasks]
    report["ranking_differences"] = [a["task"] for a, b in pairs if a["paths"] != b["paths"]]
    report["exact_hits_and_scores"] = sum(a["hits"] == b["hits"] for a, b in pairs)
    report["distinct_versions"] = sum(max(r["versions"] for r, _ in pairs if r["repo"] == repo)
                                      for repo in {a["repo"] for a, _ in pairs})
    report["file_appearances"] = sum(a["files"] for a, _ in pairs)
    if current:
        for a, b in [("current", "snapshots"), ("snapshots", "current")]:
            report[a + "_only_any5"] = len(found[a] - found[b])
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    score(*map(Path, sys.argv[1:]))
