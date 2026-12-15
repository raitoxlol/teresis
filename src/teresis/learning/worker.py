"""Project switches and short, revocable leases for local replay."""
from __future__ import annotations

import time
import uuid

from ..schema import _execute_schema

_DEFAULTS = {"capture": True, "compute": True, "delivery": True}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS learn_options (
 scope TEXT PRIMARY KEY, capture INTEGER NOT NULL, compute INTEGER NOT NULL, delivery INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS learn_work (
 goal TEXT PRIMARY KEY REFERENCES goals(id) ON DELETE CASCADE,
 generation TEXT NOT NULL, token TEXT NOT NULL, expires REAL NOT NULL, attempts INTEGER NOT NULL,
 state TEXT NOT NULL, duration_ms REAL
);
"""


def settings(project, data=None):
    c = project.store._conn
    choices = dict(_DEFAULTS)
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='learn_options'").fetchone():
        row = c.execute("SELECT * FROM learn_options WHERE scope=?", (project.scope,)).fetchone()
        if row:
            choices.update({k: bool(row[k]) for k in choices})
    if data:
        if project.client:
            raise PermissionError("local owner required")
        if data.keys() - choices.keys() or any(type(value) is not bool for value in data.values()):
            raise ValueError("set project capture, compute or delivery to a boolean")
        choices.update(data)
        _execute_schema(c, _SCHEMA)
        c.execute("INSERT OR REPLACE INTO learn_options VALUES(?,?,?,?)", (project.scope, *choices.values()))
    return choices


def work(project, goal):
    c = project.store._conn
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='learn_work'").fetchone():
        return None
    row = c.execute("SELECT state,attempts,expires,duration_ms FROM learn_work WHERE goal=?",
                    (goal["id"],)).fetchone()
    return dict(row) if row else None


def claim(project, goal):
    c, now = project.store._conn, project.store._read_time()
    row = c.execute("SELECT generation FROM learn_dirty WHERE goal=?", (goal["id"],)).fetchone()
    if not row or not settings(project)["compute"]:
        return None
    _execute_schema(c, _SCHEMA)
    generation = row["generation"]
    previous = c.execute("SELECT * FROM learn_work WHERE goal=? AND generation=?",
                         (goal["id"], generation)).fetchone()
    if previous and previous["state"] == "claimed" and previous["expires"] > now:
        return None
    attempts = previous["attempts"] if previous else 0
    if attempts >= 3:
        c.execute("UPDATE learn_work SET state='failed' WHERE goal=?", (goal["id"],))
        c.execute("DELETE FROM learn_dirty WHERE goal=? AND generation=?", (goal["id"], generation))
        return None
    token = uuid.uuid4().hex
    c.execute("INSERT OR REPLACE INTO learn_work VALUES(?,?,?,?,?,'claimed',NULL)",
              (goal["id"], generation, token, now+60, attempts+1))
    return generation, token, time.monotonic()


def finish(project, goal, lease, state):
    generation, token, start = lease
    c, now = project.store._conn, project.store._read_time()
    changed = c.execute("UPDATE learn_work SET state=?,duration_ms=? WHERE goal=? AND generation=? "
                        "AND token=? AND state='claimed' AND expires>?",
                        (state, round((time.monotonic()-start)*1000, 3), goal["id"], generation, token, now))
    return bool(changed.rowcount)
