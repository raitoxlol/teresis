"""Scores the built engine's recall for agent_recall_multi.md. For the baseline, build the commit before the rule.

    OPENBLAS_NUM_THREADS=1 python bench/agent_recall_multi.py SETS MODELS locdev|lme|scifact

SETS holds the prepared .json/.npz files, MODELS holds the st-l2 reader. Neither ships with the repo.
The held-out LoCoMo half (conversations 5-9) is deliberately not reachable from here.
"""
import json
import sys
import tempfile
from pathlib import Path

import numpy as np

from teresis._mmap_native import AgentEngine, AgentEntry, AgentModel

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
    rows = {arm: [] for arm in arms}
    for keys, texts, vectors, queries, query_vectors, golds in corpora(Path(sets), name):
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
                    top = [h.key for h in found][:10]
                    five, ten = set(top[:5]), set(top)
                    if name == "lme":  # scored per session, but five places hold five turns, not five sessions
                        five, ten = ({k.rsplit(":", 1)[0] for k in part} for part in (five, ten))
                        top = list(dict.fromkeys(k.rsplit(":", 1)[0] for k in top))
                    ideal = sum(1 / np.log2(i + 2) for i in range(min(10, len(gold))))
                    ndcg = sum(1 / np.log2(i + 2) for i, k in enumerate(top[:10]) if k in gold) / ideal
                    rows[arm].append((bool(five & gold), gold <= five, gold <= ten, ndcg))
            del store
    print(name, len(rows["new"]), "questions: any5 all5 all10 ndcg10")
    for arm, table in rows.items():
        print(f"  {arm:13}", " ".join(f"{100 * x:6.2f}" for x in np.array(table, float).mean(0)))


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
