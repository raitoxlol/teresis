"""Reproduces the rule in agent_recall_multi.md by re-ordering AgentStore recall results.

    OPENBLAS_NUM_THREADS=1 python bench/agent_recall_multi.py SETS MODELS locdev|lme|scifact

SETS holds the prepared .json/.npz files, MODELS holds the st-l2 reader. Neither ships with the repo.
The held-out LoCoMo half (conversations 5-9) is deliberately not reachable from here.
"""
import json
import re
import sys
import tempfile
from pathlib import Path

import numpy as np

from teresis._mmap_native import AgentEngine, AgentEntry, AgentModel

TOPS, WINDOW, SLOT = 3, 20, 4  # anchors, how deep the next line may sit, zero-based place it takes


def thread(key):
    return m[1] if (m := re.match(r"(.*[:/#])", key)) else ""


def promote(hits, keys, pos):
    """hits are keys, best first. Give place SLOT to the line after one of the first TOPS."""
    for anchor in hits[:TOPS]:
        at = pos[anchor] + 1
        follower = keys[at] if at < len(keys) and thread(anchor) and thread(keys[at]) == thread(anchor) else None
        if follower in hits[:WINDOW] and follower not in hits[:SLOT]:
            rest = [k for k in hits if k != follower]
            return rest[:SLOT] + [follower] + rest[SLOT:]
    return hits


def corpora(sets, name):
    if name == "lme":
        for part in range(4):
            z = np.load(sets / f"lme{part}.npz")
            for i, r in enumerate(json.loads((sets / f"lme{part}.json").read_text())):
                yield r["keys"], r["texts"], z[f"v{i}"], r["queries"], z["qv"][i:i + 1], r["gold"]
        return
    if name not in ("locdev", "scifact"):
        raise SystemExit("dataset must be locdev, lme or scifact")
    for stem in [f"locomo{i}" for i in range(5)] if name == "locdev" else [name]:
        z = np.load(sets / f"{stem}.npz")
        r = json.loads((sets / f"{stem}.json").read_text())
        yield r["keys"], r["texts"], z["turn" if name == "locdev" else "vec"], r["queries"], z["qv"], r["gold"]


def main(sets, models, name):
    reader = AgentModel(str(Path(models) / "st-l2"))
    arms = {"new": (True, ()), "new+reader": (True, (reader, 2)), "words+reader": (False, (reader, 2))}
    rows = {(arm, rule): [] for arm in arms for rule in (False, True)}
    for keys, texts, vectors, queries, query_vectors, golds in corpora(Path(sets), name):
        pos = {k: i for i, k in enumerate(keys)}
        with tempfile.TemporaryDirectory() as folder:
            store = AgentEngine(folder + "/x.agent")
            for a in range(0, len(keys), 500):
                batch = zip(keys[a:a + 500], texts[a:a + 500], vectors[a:a + 500])
                store.commit("write", f"w{a}", "main", "", "m", 0,
                             [AgentEntry(k, t, [], v.tolist()) for k, t, v in batch])
            for query, qv, gold in zip(queries, query_vectors, golds):
                gold = set(gold)
                for arm, (dense, extra) in arms.items():
                    found = store.recall("main", query, qv.tolist() if dense else [], 50, 0,
                                         "m" if dense else "", *extra)
                    hits = [h.key for h in found]
                    for rule in (False, True):
                        top = (promote(hits, keys, pos) if rule else hits)[:10]
                        if name == "lme":  # scored per session
                            top = list(dict.fromkeys(k.rsplit(":", 1)[0] for k in top))
                        ideal = sum(1 / np.log2(i + 2) for i in range(min(10, len(gold))))
                        ndcg = sum(1 / np.log2(i + 2) for i, k in enumerate(top[:10]) if k in gold) / ideal
                        rows[arm, rule].append((bool(set(top[:5]) & gold), gold <= set(top[:5]),
                                                gold <= set(top[:10]), ndcg))
            del store
    print(name, len(rows["new", False]), "questions: any5 all5 all10 ndcg10")
    for arm in arms:
        before, after = (np.array(rows[arm, rule], float) for rule in (False, True))
        for label, table in ((arm, before), (arm + " +rule", after)):
            print(f"  {label:19}", " ".join(f"{100 * x:6.2f}" for x in table.mean(0)))
        step = after[:, 1] - before[:, 1]
        print(f"  {'':19} all5 questions gained {int((step > 0).sum())}, lost {int((step < 0).sum())}")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
