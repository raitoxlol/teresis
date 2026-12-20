"""Interleaved, one synced write and one month query for every Git commit."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from time import perf_counter_ns

from .projects import REVISIONS


def commits(root, repo):
    command = ["git", "--no-replace-objects", "-C", root / repo]
    if subprocess.check_output(command + ["rev-parse", "--is-shallow-repository"]).strip() != b"false":
        raise ValueError("shallow project history")
    log = subprocess.check_output(command + ["log", "--no-show-signature", "--reverse", "--topo-order",
                                              "--format=%H %ct %P", REVISIONS[repo], "--"])
    for line in log.decode("ascii").splitlines():
        sha, timestamp, *parents = line.split()
        yield sha, int(timestamp), parents


def replay(root, repo):
    from teresis.agent_store import AgentStore, Entry

    with tempfile.TemporaryDirectory() as tmp, closing(sqlite3.connect(":memory:")) as sql:
        sql.execute("CREATE TABLE commits(id TEXT PRIMARY KEY, day TEXT, record INTEGER)")
        sql.execute("CREATE INDEX by_month ON commits(day, id)")
        with AgentStore(Path(tmp) / "history.agent") as db:
            for n, (sha, epoch, _) in enumerate(commits(root, repo)):
                key = repo + "/" + sha
                day = datetime.fromtimestamp(epoch, timezone.utc).date().isoformat()
                start = day[:7] + "-01"
                end, = sql.execute("SELECT date(?, '+1 month')", (start,)).fetchone()
                entries = [Entry(key, day)]
                begin = perf_counter_ns()
                saved = db.write(sha, entries)
                written = perf_counter_ns()
                result = db.timeline(repo, start=start, end=end)
                done = perf_counter_ns()
                sql.execute("INSERT INTO commits VALUES (?, date(?, 'unixepoch'), ?)", (key, epoch, saved.ids[0]))
                expected = sql.execute("SELECT day, id, record FROM commits WHERE day >= ? AND day < ? "
                                       "ORDER BY day, id", (start, end)).fetchall()
                span, = sql.execute("SELECT julianday(?) - julianday(?)", (expected[-1][0], expected[0][0])).fetchone()

                def event(e):
                    return e.date, e.key, e.id

                correct = (result.revision == saved.revision and result.count == len(expected) and result.days == span
                           and event(result.first) == expected[0] and event(result.last) == expected[-1]
                           and (list(map(event, result.events)) == expected if result.count <= 20
                                else result.events is None))
                yield dict(repo=repo, n=n, count=result.count, days=result.days, correct=correct,
                           write_ns=written-begin, read_ns=done-written)


def summary(data):
    def distribution(metric):
        times = sorted(r[metric] for r in data)
        return [round(times[math.ceil(p*len(times))-1]/1000, 1) for p in (.5, .95, .99)]
    elapsed = sum(r["read_ns"] + r["write_ns"] for r in data)
    print(len(data), "wrong", sum(not r["correct"] for r in data),
          "read us", distribution("read_ns"), "write us", distribution("write_ns"),
          "pairs/s excluding grading", round(len(data)*1e9/elapsed, 1))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("repos", type=Path)
    args = cli.parse_args()
    for repo in REVISIONS:
        for row in replay(args.repos, repo):
            print(json.dumps(row, separators=(",", ":")))
            if not row["correct"]:
                raise SystemExit("event mismatch")
