"""Prepare the offline replay. Only read Git objects, never check out or execute project code."""
import hashlib
import json
import subprocess
import sys
import urllib.request
from itertools import groupby
from pathlib import Path

import pyarrow.parquet as pq

REV = "c104f840cc67f8b6eec6f759ebc8b2693d585d4a"
SHA = "a45b1fe4e2f0c8390b2b2938ac83e92ed5979000856808f3679c07812e9e6dcd"


def issues(root, *, grade=False):
    path = root / "issues.parquet"
    if not path.exists():
        url = f"https://huggingface.co/datasets/princeton-nlp/SWE-bench_Verified/resolve/{REV}/data/test-00000-of-00001.parquet"
        urllib.request.urlretrieve(url, path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != SHA:
        raise ValueError("unexpected dataset digest")
    fields = ["repo", "created_at", "instance_id", "base_commit", "patch" if grade else "problem_statement"]
    rows = pq.read_table(path, columns=fields).to_pylist()
    return sorted(rows, key=lambda r: (r["repo"], r["created_at"], r["instance_id"]))


def prepare(root, name, rows):
    repo = root / "repos" / name
    if not repo.exists():
        subprocess.run(["git", "clone", "--bare", "--filter=blob:none", "--no-tags",
                        f"https://github.com/{name}.git", repo], check=True)

    def git(*args, data=None):
        return subprocess.check_output(["git", "-C", repo, *args], input=data)

    trees = {}
    blobs = set()
    for row in rows:
        base = row["base_commit"]
        if base in trees:
            continue
        files = {}
        for entry in git("ls-tree", "-rz", base).split(b"\0"):
            if not entry:
                continue
            info, path = entry.split(b"\t", 1)
            mode, kind, oid = info.split()
            if mode.startswith(b"100") and kind == b"blob" and path.endswith(b".py"):
                files[path.decode()] = oid.decode()
        trees[base] = files
        blobs.update(files.values())

    # Ask for missing blobs in batches instead of one network round trip per file.
    ids = "".join(oid + "\n" for oid in sorted(blobs)).encode()
    info = git("--no-lazy-fetch", "cat-file", "--batch-check", data=ids)
    missing = [line.split()[0] for line in info.splitlines() if line.endswith(b" missing")]
    print(name, len(trees), "trees,", len(blobs), "blobs,", len(missing), "missing", flush=True)
    for i in range(0, len(missing), 2000):
        git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--no-auto-maintenance",
            "--no-filter", "--refetch", "origin", "--stdin", data=b"\n".join(missing[i:i+2000]) + b"\n")
    directory = root / "trees"
    directory.mkdir(exist_ok=True)
    (directory / (name.replace("/", "__") + ".json")).write_text(json.dumps(trees))


if __name__ == "__main__":
    root = Path(sys.argv[1])
    root.mkdir(parents=True, exist_ok=True)
    for name, rows in groupby(issues(root), key=lambda r: r["repo"]):
        if len(sys.argv) == 2 or name in sys.argv[2:]:
            prepare(root, name, rows)
