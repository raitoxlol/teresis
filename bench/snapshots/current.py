"""Supplementary quality control. Fresh v1 store per issue, no latency claims."""
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path

from _mmap_native import Engine
from prepare import issues
from replay import ASCII, read_doc


@lru_cache(maxsize=1)
def trees(root, name):
    return json.loads((root / "trees" / (name.replace("/", "__") + ".json")).read_text())


def run(task):
    root, name, base, question, instance = task
    tree = trees(root, name)[base]
    paths = sorted(tree)
    cmd = ["git", "--no-lazy-fetch", "-C", root / "repos" / name, "cat-file", "--batch"]
    with tempfile.TemporaryDirectory() as directory:
        store = Engine(str(Path(directory) / "base.teresis"))
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as source:
            try:
                for path in paths:
                    store.add(read_doc(source, path, tree[path]).decode("ascii"))
            finally:
                source.stdin.close()
            if source.wait():
                raise RuntimeError(name)
        hits = store.hybrid(question.encode().translate(ASCII).decode("ascii"))
        del store
    return dict(task=instance, paths=[paths[hit.id - 1] for hit in hits])


if __name__ == "__main__":
    root = Path(sys.argv[1])
    tasks = [(root, r["repo"], r["base_commit"], r["problem_statement"], r["instance_id"]) for r in issues(root)]
    with ProcessPoolExecutor(max_workers=int(sys.argv[3])) as pool, open(sys.argv[2], "w") as output:
        for record in pool.map(run, tasks):
            print(json.dumps(record), file=output, flush=True)
