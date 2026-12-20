"""Repeat the exposed file-localization tasks on live and reopened journal views."""
import gzip
from itertools import groupby
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from prepare import issues
from replay import ASCII, read_doc
from teresis.agent_store import AgentStore, Entry


def search(db, row, revision):
    question = row["problem_statement"].encode().translate(ASCII).decode()
    return [(r.key, r.id, r.score) for r in db.search(question, at=revision, expanded=True)]


def replay(root, name, rows, work):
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
                top = search(db, row, revision)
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
            if top != search(db, row, revision):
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
    root, work, output = map(Path, sys.argv[1:4])
    if "--grade" not in sys.argv:
        with output.open("w") as out:
            for name, rows in groupby(issues(root), key=lambda r: r["repo"]):
                with tempfile.TemporaryDirectory(dir=work) as tmp:
                    for record in replay(root, name, rows, Path(tmp)):
                        print(json.dumps(record), file=out, flush=True)
    grade(root, output)
