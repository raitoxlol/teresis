"""Replay a coding agent's API index over Teresis history without importing historical code.

Run from a full checkout: PYTHONPATH=src python examples/native_resume.py [revision]
"""

import ast
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from teresis.mmap_store import MmapStore, StepState


def git(*args):
    return subprocess.check_output(["git", *args], text=True)


def snapshot(revision):
    files = {}
    for line in git("ls-tree", "-r", revision, "--", "src/teresis").splitlines():
        meta, name = line.split("\t", 1)
        if name.endswith(".py"):
            files[name] = meta.split()[-1]
    return files


def symbols(source):
    types = ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef
    return [n.name for n in ast.parse(source).body if isinstance(n, types) and not n.name.startswith("_")]


def run(db, revision):
    history = git("rev-list", "--first-parent", "--max-count=12", revision, "--", "src/teresis").splitlines()
    if len(history) < 2:
        raise ValueError("use a full checkout with at least two source revisions")
    snapshots = [snapshot(rev) for rev in reversed(history)]
    paths = sorted(set().union(*snapshots))
    parsed = []

    def extract(rows):
        parsed.append(rows[0].key)
        return json.dumps(symbols(rows[0].content))

    def combine(rows):
        return json.dumps({path: json.loads(row.content) for path, row in zip(paths, rows, strict=True)})

    tools = {"symbols/" + path: extract for path in paths}
    tools["api"] = combine
    previous = {}
    sources = {}
    for i, files in enumerate(snapshots):
        with MmapStore(db) as store:
            for path in paths:
                if i == 0 or previous.get(path) != files.get(path):
                    source = git("cat-file", "blob", files[path]) if path in files else ""
                    sources[path] = source or "\n"
                    store.add(sources[path], key=path)
            if i == 0:
                index = [store.compute("symbols/" + p, [store.lookup(p)], extract) for p in paths]
                goal = store.compute("api", index, combine)
                store.checkpoint()
                parsed.clear()
            else:
                plan = store.refresh([goal], tools, budget=len(tools))
                if any(step.state != StepState.CURRENT for step in plan.steps):
                    raise AssertionError("incomplete refresh")
                result = store.get(plan.goals[0][1])
                if json.loads(result.content) != {p: symbols(sources[p]) for p in paths}:
                    raise AssertionError("index differs from a clean parse")
        previous = files
    print(f"{len(history)-1} revisions matched clean rebuilds; "
          f"{len(parsed)} incremental parses vs {len(paths)*(len(history)-1)} full.")


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        run(Path(directory) / "api.teresis", sys.argv[1] if len(sys.argv) > 1 else "HEAD")
