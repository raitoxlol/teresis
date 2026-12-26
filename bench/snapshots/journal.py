"""Repeat the exposed file-localization tasks on live and reopened journal views."""
import argparse
import gzip
from itertools import groupby
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile

from prepare import issues
from replay import ASCII, read_doc
from teresis.agent_store import AgentStore, Entry


def search(db, row, revision, passages=None):
    question = row["problem_statement"].encode().translate(ASCII).decode()
    if passages == "cost":
        # Negative control from the coverage study. Only paths are graded.
        hits = db.search(question, at=revision, expanded=True, k=50)
        if hits:
            share = 4096 // min(5, len(hits))
            hits[1:] = sorted(hits[1:], reverse=True, key=lambda h:
                              h.score * math.sqrt(min(1, share / len(h.text.encode()))))
        return [(r.key, r.id, r.score) for r in hits[:5]]
    if passages:
        hits = db.passages(question, at=revision, k=5, budget=4096, prefer_complete=passages == "complete")
        return [(r.key, r.id, (r.offset, len(r.text.encode()))) for r in hits]
    return [(r.key, r.id, r.score) for r in db.search(question, at=revision, expanded=True)]


def replay(root, name, rows, work, passages=None):
    trees = json.loads((root / "trees" / (name.replace("/", "__") + ".json")).read_text())
    cmd = ["git", "--no-lazy-fetch", "-C", root / "repos" / name, "cat-file", "--batch"]
    path = work / "replay.agent"
    before, saved = {}, []
    revision = 0
    with AgentStore(path) as db, subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as source:
        try:
            for row in rows:
                task = row["instance_id"]
                tree = trees[row["base_commit"]]
                changes = [Entry(k, erase=True) for k in sorted(before.keys() - tree.keys())]
                changes.extend(Entry(k, read_doc(source, k, oid).decode())
                               for k, oid in sorted(tree.items()) if before.get(k) != oid)
                if changes:
                    revision = db.write(task, changes).revision
                top = search(db, row, revision, passages)
                if any(k not in tree for k, _, _ in top):
                    raise ValueError("checkout contamination")
                saved.append((row, revision, top))
                before = tree
        finally:
            source.stdin.close()
        if source.wait():
            raise RuntimeError(name)
        db.checkpoint()
    with AgentStore(path) as db:
        for row, revision, top in reversed(saved):
            if top != search(db, row, revision, passages):
                raise ValueError("historical ranking changed")
    return [dict(task=row["instance_id"], paths=[p for p, _, _ in top], revision=rev, hits=top)
            for row, rev, top in saved]


def grade(root, path):
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    labels = issues(root, grade=True)
    with gzip.open(Path(__file__).with_name("v1.jsonl.gz"), "rt") as f:
        old = [json.loads(line) for line in f]
    counts = dict(first=0, any5=0, all5=0, same_order=0, issues=len(rows))
    for row, label, previous in zip(rows, labels, old, strict=True):
        if row["task"] != label["instance_id"] or row["task"] != previous["task"]:
            raise ValueError("unexpected task")
        gold = set(re.findall(r"^diff --git a/(\S+) b/\S+$", label["patch"], re.M))
        paths = row["paths"]
        counts["first"] += bool(gold.intersection(paths[:1]))
        counts["any5"] += bool(gold.intersection(paths))
        counts["all5"] += gold.issubset(paths)
        counts["same_order"] += paths == previous["paths"]
    print(json.dumps(counts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--grade", action="store_true")
    parser.add_argument("--passages", choices=("current", "cost", "complete"))
    args = parser.parse_args()
    if not args.grade:
        with args.output.open("w") as out:
            for name, rows in groupby(issues(args.root), key=lambda r: r["repo"]):
                with tempfile.TemporaryDirectory(dir=args.work) as tmp:
                    for record in replay(args.root, name, rows, Path(tmp), args.passages):
                        print(json.dumps(record), file=out, flush=True)
    grade(args.root, args.output)
