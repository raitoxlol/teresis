"""Replay actual durable work receipts, verify the order again after reopening."""
import json
from pathlib import Path
import sys
import tempfile
from time import perf_counter_ns

from teresis.agent_store import AgentStore, Entry
from prepare import anchor


def replay(root, heads):
    for line in Path(__file__).with_name(heads).read_text().splitlines():
        name = line.split()[0].split("/")[-1]
        files, events = json.loads((root / (name+".trace")).read_text())
        saved = []
        live = set(files)
        with tempfile.TemporaryDirectory() as work:
            path = Path(work)/"work.agent"
            with AgentStore(path) as db:
                version = 0
                for i in range(0, len(files), 1024):
                    version = db.write(str(i), [Entry(p, p) for p in files[i:i+1024]]).revision
                for i, (rev, paths, deleted) in enumerate(events):
                    if not paths:
                        continue
                    if i >= len(events)-100 and len(paths) >= 2:
                        cue = anchor(rev, paths)
                        start = perf_counter_ns()
                        result = [h.key for h in db.suggest(cue)]
                        us = (perf_counter_ns()-start)//1000
                        if any(p not in live or p == cue for p in result):
                            raise ValueError("foreign result")
                        saved.append((rev, version, cue, result, us, set(paths)-{cue}))
                    edits = [Entry(p, rev) for p in paths if p not in deleted]
                    if edits:
                        version = db.write("edit-"+rev, edits).revision
                    live.update(paths)
                    version = db.work(rev, rev, paths, version=version).revision
                    if deleted:
                        version = db.write("drop-"+rev, [Entry(p, erase=True) for p in deleted]).revision
                        live.difference_update(deleted)
                db.checkpoint()
            with AgentStore(path) as db:
                for rev, version, cue, result, us, gold in saved:
                    if result != [h.key for h in db.suggest(cue, at=version)]:
                        raise ValueError("historical result changed")
                    rank = next((j for j, p in enumerate(result, 1) if p in gold), 0)
                    yield name, rev, {"scope": [rank, us]}


if __name__ == "__main__":
    for row in replay(Path(sys.argv[1]), sys.argv[2]):
        print(json.dumps(row, separators=(",", ":")), flush=True)
