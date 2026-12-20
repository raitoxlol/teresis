"""Offline trace runner. Emits IDs and scores only, never issue text or code."""
import json
import re
import resource
import sqlite3
import subprocess
import sys
from itertools import groupby
from pathlib import Path
from time import perf_counter_ns as clock

from prepare import issues

# Keep FTS5's ascii tokenizer from treating non-ASCII bytes as letters.
ASCII = bytes(i if 0 < i < 128 else 32 for i in range(256))


class SQLite:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.execute("CREATE VIRTUAL TABLE docs USING fts5(text, tokenize='ascii')")

    def change(self, remove, add):
        with self.db:
            self.db.executemany("DELETE FROM docs WHERE rowid=?", ((i,) for i in remove))
            self.db.executemany("INSERT INTO docs(rowid,text) VALUES (?,?)", add)

    def search(self, query):
        terms = dict.fromkeys(re.findall(rb"[a-z0-9]+", query.lower()))
        if not terms:
            return []
        expr = " OR ".join('"' + term.decode() + '"' for term in terms)
        return self.db.execute("SELECT rowid,-bm25(docs) FROM docs WHERE docs MATCH ? "
                               "ORDER BY bm25(docs),rowid LIMIT 5", (expr,)).fetchall()


def read_doc(proc, path, oid):
    proc.stdin.write(oid.encode() + b"\n")
    proc.stdin.flush()
    actual, kind, size = proc.stdout.readline().split()
    if actual.decode() != oid or kind != b"blob":
        raise ValueError(oid)
    data = proc.stdout.read(int(size))
    if proc.stdout.read(1) != b"\n":
        raise ValueError("truncated blob")
    return (path.encode() + b"\n" + data).translate(ASCII)


def replay(root, name, rows, mode, source):
    trees = json.loads((root / "trees" / (name.replace("/", "__") + ".json")).read_text())
    if mode == "sqlite":
        engine = SQLite()
    else:
        from _snapshots import Index
        engine = Index()
    ids, docs, snapshots, first = {}, {}, {}, {}
    active = set()
    parent = 0
    for revisit, tasks in [(False, rows), (True, reversed(rows))]:
        for row in tasks:
            task = row["instance_id"]
            tree = trees[row["base_commit"]]
            wanted = set()
            for item in sorted(tree.items()):
                if item not in ids:
                    ids[item] = len(ids) + 1
                    docs[ids[item]] = item
                wanted.add(ids[item])
            remove, add = sorted(active - wanted), sorted(wanted - active)
            query = row["problem_statement"].encode().translate(ASCII)
            if mode == "sqlite":
                data = [(i, read_doc(source, *docs[i])) for i in add]
                start = clock()
                engine.change(remove, data)
            elif revisit:
                start = clock()
                parent = snapshots[task]
            else:
                data = [(i, read_doc(source, *docs[i])) for i in add if i > engine.size()]
                start = clock()
                for i, text in data:
                    if engine.append(text) != i:
                        raise ValueError("ID mismatch")
                parent = engine.fork(parent, remove, add)
                snapshots[task] = parent
            ready = clock()
            hits = engine.search(query) if mode == "sqlite" else engine.search(parent, query, 5)
            end = clock()
            if any(i not in wanted for i, _ in hits):
                raise ValueError(f"out-of-snapshot result for {task}")
            if revisit and first[task] != hits:
                raise ValueError(f"past changed for {task}: {first[task]} vs {hits}")
            first[task] = hits
            active = wanted
            yield dict(task=task, repo=name, revisit=revisit, files=len(active), versions=len(ids),
                       update_ns=ready-start, search_ns=end-ready, hits=hits,
                       paths=[docs[i][0] for i, _ in hits])


def main(root, mode, output):
    if mode not in {"sqlite", "snapshots"}:
        raise ValueError(mode)
    with open(output, "w") as out:
        for name, rows in groupby(issues(root), key=lambda r: r["repo"]):
            print(name, flush=True)
            cmd = ["git", "--no-lazy-fetch", "-C", root / "repos" / name, "cat-file", "--batch"]
            with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as source:
                try:
                    for record in replay(root, name, list(rows), mode, source):
                        print(json.dumps(record), file=out, flush=True)
                finally:
                    source.stdin.close()
                if source.wait():
                    raise RuntimeError(name)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print("Peak process bytes", rss if sys.platform == "darwin" else rss * 1024)


if __name__ == "__main__":
    main(Path(sys.argv[1]), *sys.argv[2:])
