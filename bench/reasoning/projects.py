"""Compare complete calendar windows of public project histories with SQLite."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from time import perf_counter_ns

REVISIONS = {
    "psf/requests": "76dfda3dbbe33933fa68700320ad889a3b97aa6a",
    "pallets/flask": "49943b5a94413a530761350f04e896f76e8d620e",
    "pytest-dev/pytest": "45dea6ca71ae2a13164154fb1f4c0fb7fd0b2587",
}


def histories(root, timestamp="%ct"):
    for repo, revision in REVISIONS.items():
        git = ["git", "--no-replace-objects", "-C", root / repo]
        if subprocess.check_output(git + ["rev-parse", "--is-shallow-repository"]).strip() != b"false":
            raise ValueError("expected the full commit graph")
        log = subprocess.check_output(git + ["log", "--no-show-signature", f"--format=%H {timestamp}", revision, "--"])
        for line in log.decode("ascii").splitlines():
            sha, epoch = line.split()
            yield repo, repo + "/" + sha, int(epoch)


def windows(sql, repo):
    lo, hi = sql.execute("SELECT min(day), max(day) FROM commits WHERE repo = ?", (repo,)).fetchone()
    yield "", ""
    start = lo[:7] + "-01"
    while start <= hi:
        end, = sql.execute("SELECT date(?, '+1 month')", (start,)).fetchone()
        yield start, end
        start = end


def corrections(root):
    """Simulate a switch from author day to committer day without changing commit identity."""
    from teresis.agent_store import AgentStore, Entry

    def entries(rows):
        return {key: datetime.fromtimestamp(epoch, timezone.utc).date().isoformat() for _, key, epoch in rows}

    with tempfile.TemporaryDirectory() as tmp, closing(sqlite3.connect(":memory:")) as sql:
        path = Path(tmp) / "dates.agent"
        sql.execute("CREATE TABLE commits(repo TEXT, id TEXT, day TEXT, stage INT)")
        old, now = list(histories(root, "%at")), list(histories(root))
        for stage, rows in enumerate((old, now)):
            sql.executemany("INSERT INTO commits VALUES (?, ?, date(?, 'unixepoch'), ?)",
                            [(*row, stage) for row in rows])
        sql.execute("CREATE INDEX by_day ON commits(repo, day, stage)")
        original, final = entries(old), entries(now)
        with AgentStore(path) as db:
            before = db.write("author", [Entry(k, v) for k, v in original.items()])
            edits = [Entry(k, v) for k, v in final.items() if v != original[k]]
            after = db.write("committer", edits)
            old_ids = dict(zip(original, before.ids, strict=True))
            changed = {entry.key: i for entry, i in zip(edits, after.ids, strict=True)}
            db.checkpoint()
        with AgentStore(path) as db:
            for repo in REVISIONS:
                for start, end in windows(sql, repo):
                    def records(stage):
                        return dict(sql.execute("SELECT id, day FROM commits WHERE repo = ? AND "
                                                "day >= ? AND day < ? AND stage = ?",
                                                (repo, start, end or "9999-12-31", stage)))
                    a, b = records(0), records(1)
                    added, removed = b.keys() - a.keys(), a.keys() - b.keys()
                    corrected = {k for k in a.keys() & b.keys() if a[k] != b[k]}
                    timer = perf_counter_ns()
                    result = db.timeline(repo, start=start, end=end, since=before.revision)
                    us = (perf_counter_ns()-timer)//1000
                    delta = result.delta
                    keys = sorted(added | removed | corrected)
                    expected = [(old_ids[k] if k in a else 0, changed[k] if k in b else 0) for k in keys]
                    ids = None if delta.changes is None else [(c.before.id if c.before else 0, c.now.id if c.now else 0)
                                                              for c in delta.changes]
                    correct = (result.count == len(b) and delta.added == len(added) and
                               delta.removed == len(removed) and delta.corrected == len(corrected) and
                               ids == (expected if len(keys) <= 20 else None))
                    yield dict(repo=repo, window=start[:7] or "all", count=result.count, added=delta.added,
                               removed=delta.removed, corrected=delta.corrected, correct=correct, us=us)


def run(root):
    from teresis.agent_store import AgentStore, Entry

    with tempfile.TemporaryDirectory() as tmp, closing(sqlite3.connect(":memory:")) as sql:
        path = Path(tmp) / "history.agent"
        sql.execute("CREATE TABLE commits(repo TEXT, id TEXT PRIMARY KEY, day TEXT)")
        rows = list(histories(root))
        sql.executemany("INSERT INTO commits VALUES (?, ?, date(?, 'unixepoch'))", rows)
        sql.execute("CREATE INDEX calendar ON commits(repo, day, id)")
        with AgentStore(path) as db:
            entries = [Entry(key, datetime.fromtimestamp(epoch, timezone.utc).date().isoformat())
                       for _, key, epoch in rows]
            ids = db.write("import", entries).ids
            by_key = {entry.key: i for entry, i in zip(entries, ids, strict=True)}
            db.checkpoint()
        with AgentStore(path) as db:
            for repo in REVISIONS:
                for start, end in windows(sql, repo):
                    args = (repo, start, end or "9999-12-31")
                    condition = "FROM commits WHERE repo = ? AND day >= ? AND day < ?"
                    expected = sql.execute("SELECT id, day " + condition + " ORDER BY day, id", args).fetchall()
                    span, = sql.execute("SELECT julianday(max(day)) - julianday(min(day)) " + condition, args).fetchone()
                    before = perf_counter_ns()
                    result = db.timeline(repo, start=start, end=end)
                    elapsed = (perf_counter_ns() - before) // 1000

                    def source(event):
                        if event is None:
                            return None
                        if by_key[event.key] != event.id:
                            raise ValueError("source ID mismatch")
                        return event.key, event.date

                    correct = (result.count == len(expected) and span == result.days and
                               source(result.first) == (expected[0] if expected else None) and
                               source(result.last) == (expected[-1] if expected else None) and
                               ([source(e) for e in result.events] == expected if len(expected) <= 20
                                else result.events is None))
                    yield dict(repo=repo, window=start[:7] or "all", count=result.count,
                               days=result.days, correct=correct, us=elapsed)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("repos", type=Path)
    cli.add_argument("--corrections", action="store_true")
    args = cli.parse_args()
    failed = 0
    for row in (corrections if args.corrections else run)(args.repos):
        print(json.dumps(row, separators=(",", ":")))
        failed += not row["correct"]
    if failed:
        raise SystemExit(f"{failed} incorrect windows")
