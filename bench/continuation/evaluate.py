"""All controls use the same checkpoints and cached, label-independent vectors."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from time import perf_counter_ns

import numpy as np
from teresis.agent_store import AgentStore, Entry
from _prototype import Copies, Experience, WorkHistory
from prepare import anchor, trace_texts, text_sets


def vectors(path, texts):
    with np.load(path) as cache:
        if str(cache["digest"]) != hashlib.sha256(json.dumps(texts).encode()).hexdigest():
            raise ValueError("stale cache")
        return cache["vectors"]


def measure(output, method, run, gold):
    start = perf_counter_ns()
    result = list(run())[:5]
    elapsed = (perf_counter_ns() - start) // 1000
    if len(set(result)) != len(result):
        raise ValueError("duplicate result")
    output[method] = [next((i for i, p in enumerate(result, 1) if p in gold), 0), elapsed]


def controls(output, store, q, vec, project, gold, *, depth=5):
    for mode in ("bm25", "expanded", "dense", "rrf"):
        def search():
            hits = store.search("" if mode == "dense" else q, expanded=mode != "bm25",
                                vector=vec if mode in {"dense", "rrf"} else (), k=depth)
            return project(hits)
        measure(output, mode, search, gold)


def content(root):
    for name, docs, tasks in text_sets(root):
        texts = [t for _, t in docs]
        vec = vectors(root / (name+".npz"), texts + [q for q, _ in tasks])
        with tempfile.TemporaryDirectory() as work:
            path = Path(work)/"text.agent"
            with AgentStore(path) as db:
                for i in range(0, len(docs), 256):
                    db.write(str(i), [Entry(key, text, vector=vec[j])
                                      for j, (key, text) in enumerate(docs[i:i+256], i)])
                db.checkpoint()
            with AgentStore(path) as db:
                experiment = Copies(texts)
                for i, (q, gold) in enumerate(tasks):
                    output = {}
                    controls(output, db, q, vec[len(docs)+i], lambda hits: [h.key for h in hits], gold)
                    measure(output, "copy", lambda: [docs[j][0] for j in experiment.predict(q, 5)], gold)
                    yield name, i, output


def actions(root, heads="heads.txt", audit=False):
    for line in Path(__file__).with_name(heads).read_text().splitlines():
        name = line.split()[0].split("/")[-1]
        files, events = json.loads((root / (name+".trace")).read_text())
        vec = vectors(root / (name+".npz"), trace_texts(events))
        live = dict(zip(files, range(1, len(files)+1)))
        next_id = len(files)+1
        history = {}
        predictor = Experience()
        scopes = WorkHistory()
        last = {}
        with tempfile.TemporaryDirectory() as work, AgentStore(Path(work)/"history.agent") as db:
            for i, (rev, paths, deleted) in enumerate(events):
                if i >= len(events)-100 and len(paths) >= 2:
                    cue = anchor(rev, paths)
                    key = live.get(cue, 0)
                    gold = {live[p] for p in paths if p != cue and p in live}
                    available = set(live.values()) - {key}
                    output = {}

                    def project(hits):
                        return dict.fromkeys(t for hit in hits for t in history[hit.key] if t in available)

                    def vote(recent):
                        scores = Counter()
                        for j, group in enumerate(history.values(), 1):
                            if key in group:
                                for t in group:
                                    if t in available:
                                        scores[t] = j if recent else scores[t]+1
                        return sorted(scores, key=lambda t: (-scores[t], t))

                    def similarity():
                        def grams(p):
                            return set(zip(p, p[1:], p[2:]))
                        g = grams(cue)
                        def score(p):
                            other = grams(p)
                            return -len(g & other) / max(1, len(g | other)), live[p]
                        return [live[p] for p in sorted(live, key=score) if p != cue]

                    if audit:
                        controls(output, db, cue, vec[len(events)+i], project, gold, depth=len(history))
                    else:
                        controls(output, db, cue, vec[len(events)+i], project, gold)
                        measure(output, "path", similarity, gold)
                        measure(output, "count", lambda: vote(False), gold)
                        measure(output, "recent", lambda: vote(True), gold)
                        measure(output, "episode", lambda: [t for t in predictor.predict(key, len(live)+next_id)
                                                            if t in available], gold)
                        measure(output, "global", lambda: sorted(available.intersection(last),
                                key=lambda t: (-last[t], t)), gold)
                        measure(output, "scope", lambda: [t for t in scopes.predict(cue, key, next_id)
                                                           if t in available], gold)
                    yield name, rev, output
                if not paths:
                    continue
                for p in paths:
                    if p not in live:
                        live[p] = next_id
                        next_id += 1
                tokens = [live[p] for p in paths]
                history[rev] = tokens
                predictor.learn(i+1, tokens)
                scopes.learn(i+1, dict(zip(tokens, paths)))
                last.update(dict.fromkeys(tokens, i))
                db.write(rev, [Entry(rev, "\n".join(paths), vector=vec[i])])
                for p in deleted:
                    del live[p]


if __name__ == "__main__":
    for row in {"actions": actions, "content": content,
                "audit": lambda root, heads: actions(root, heads, True)}[sys.argv[2]](Path(sys.argv[1]), *sys.argv[3:]):
        print(json.dumps(row, separators=(",", ":")), flush=True)
