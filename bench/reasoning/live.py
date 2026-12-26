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


def intervals(root, repo):
    """Compare all parent-child intervals with SQLite, preserving direction."""
    from teresis.agent_store import AgentStore, Entry

    with tempfile.TemporaryDirectory() as tmp, closing(sqlite3.connect(":memory:")) as sql:
        rows = list(commits(root, repo))
        sql.execute("CREATE TABLE dates(id TEXT PRIMARY KEY, day TEXT)")
        sql.executemany("INSERT INTO dates VALUES (?, date(?, 'unixepoch'))", [(k, t) for k, t, _ in rows])
        entries = [Entry(k, datetime.fromtimestamp(t, timezone.utc).date().isoformat()) for k, t, _ in rows]
        path = Path(tmp) / "history.agent"
        with AgentStore(path) as db:
            imported = db.write("import", entries)
            ids = {entry.key: i for entry, i in zip(entries, imported.ids, strict=True)}
            db.checkpoint()
        with AgentStore(path) as db:
            for child, _, parents in rows:
                for parent in parents:
                    start, end, days = sql.execute(
                        "SELECT p.day, c.day, julianday(c.day) - julianday(p.day) "
                        "FROM dates p, dates c WHERE p.id=? AND c.id=?", (parent, child)).fetchone()
                    before = perf_counter_ns()
                    result = db.interval(parent, child, at=imported.revision)
                    elapsed = perf_counter_ns() - before
                    correct = (result.revision == imported.revision and result.days == days and
                               (result.start.id, result.start.key, result.start.date) == (ids[parent], parent, start)
                               and (result.end.id, result.end.key, result.end.date) == (ids[child], child, end))
                    yield dict(repo=repo, parent=ids[parent], child=ids[child], days=result.days,
                               correct=correct, read_ns=elapsed)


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
    cli.add_argument("--intervals", action="store_true")
    args = cli.parse_args()
    for repo in REVISIONS:
        for row in (intervals if args.intervals else replay)(args.repos, repo):
            print(json.dumps(row, separators=(",", ":")))
            if not row["correct"]:
                raise SystemExit("event mismatch")
