"""Run from the checkout root with PYTHONPATH=src. Compare two candidate selections only."""
import json
import statistics
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from teresis import hermes_preferences as prefs
from teresis.hermes import TeresisMemoryProvider


def scan(store, scope, frame):
    """Control with the same parser and stop condition, scanning all live preferences in scope."""
    active, params = store._active_sql("m")
    rows = store._conn.execute(
        "SELECT m.id, m.content FROM memories m WHERE m.scope=? AND m.kind='preference' AND "
        + active, (scope, *params))
    for row in rows:
        shape = prefs._shape(row["content"])
        if shape and shape[0] == frame:
            yield store.get(row["id"]), shape[1]


def sample(size, mode, *, shared_terms=False):
    with TemporaryDirectory() as folder:
        p = TeresisMemoryProvider(dict(
            db_path=str(Path(folder) / "probe.db"), scope="project/atlas",
            auto_extract=True, capture_turns=True, embed="", rerank=""))
        p.initialize("demo", hermes_home=folder, platform="cli")
        try:
            suffix = "Atlas documents with 50 characters" if shared_terms else "a margin of 50 pixels"
            records = ({"id": f"itm{i:013d}", "kind": "preference", "created_at": 1700000000+i,
                        "scope": p._user_scope, "content": f"I prefer {suffix} for project code-{i}."}
                       for i in range(size))
            if p._store.import_(records) != size:
                raise RuntimeError("incomplete fixture")
            durations = []
            with patch.object(prefs, "_matches", scan if mode == "scan" else prefs._matches):
                for i in range(42):
                    msg = f"I prefer a line limit of {70+i%2*10} characters for all Atlas documents."
                    event = dict(role="user", content=msg, message_uid=f"u{i}", timestamp=1700200000+i)
                    start = time.perf_counter_ns()
                    p.sync_turn(msg, "", messages=[event], turn_origin="human")
                    durations.append((time.perf_counter_ns()-start)/1e6)
                    current = p._store._conn.execute(
                        "SELECT content FROM memories WHERE kind='preference' AND superseded_by IS NULL "
                        "AND source='hermes:auto-extract'").fetchall()
                    if len(current) != 1 or current[0][0] != msg:
                        raise RuntimeError(f"wrong current preference at step {i}")
            total = p._store._conn.execute("SELECT count(*) FROM memories WHERE kind='preference'").fetchone()[0]
            if total != size + 42:
                raise RuntimeError("lost or duplicated versions")
            times = sorted(durations[2:])
            return {"rows": size, "shared_terms": shared_terms, "mode": mode,
                    "p50_ms": round(statistics.median(times), 2), "p95_ms": round(times[37], 2)}
        finally:
            p.shutdown()


if __name__ == "__main__":
    results = []
    for size, overlap in [(100, False), (10000, False), (10000, True)]:
        for mode in ("scan", "index", "index", "scan", "scan", "index"):
            results.append(sample(size, mode, shared_terms=overlap))
    print(json.dumps(results, indent=2))
