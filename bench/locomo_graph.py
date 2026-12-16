"""LoCoMo10 recall_any@5 with query-time evidence propagation (teresis.graph) on lexical and hybrid seeds.

Builds on bench/locomo_hybrid.py (same fixture, model, cache and locked hybrid setting). ``tune``
picks the propagation setting on conversations 0-4 only; ``serve`` reports before/after on any
split with live query embedding and per-query latency. Run inside ``unshare -Urn`` with
HF_HUB_OFFLINE=1, after ``locomo_hybrid.py encode all``."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import statistics
import sys
import tempfile
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import locomo_hybrid as H  # noqa: E402

HYBRID = ["context", "score", 0.4, 0.15, False]
GRID = [dict(graph=g, graph_seeds=s, graph_alpha=a) for g in (0.1, 0.2, 0.35, 0.5) for s in (10, 20) for a in (0.3, 0.5)]
PIPES = ("lexical", "lexical+graph", "hybrid", "hybrid+graph")


def pct(xs, p):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))], 2) if xs else 0.0


def _setup(adapter, size, ci, np):
    """Store the conversation's turn vectors in SQLite and return the dense index (or None)."""
    path = H.ARTIFACTS / f"{size}-{ci}.npz"
    if not path.exists():
        return None
    mode = HYBRID[0]
    with np.load(path) as vs:
        ids = vs["sid"].tolist()
        lookup = dict(zip(ids, vs[mode], strict=True))
        queries = vs["queries"]
    active = H.active_turns(adapter)
    with adapter.s._write() as writer:
        writer.executemany("INSERT INTO vectors(memory_id, model, vec) VALUES(?, ?, ?)",
                           [(mid, size, lookup[sid].tobytes()) for mid, sid in active.items()])
    ids = [sid for sid in ids if sid in set(active.values())]
    mat = np.stack([lookup[sid] for sid in ids])
    group, positions = H.turn_layout(ids)
    mid_of = {sid: mid for mid, sid in active.items()}
    return dict(ids=ids, mat=mat, idx={s: i for i, s in enumerate(ids)}, group=group, positions=positions,
                mid_of=mid_of, queries=queries)


def _hybrid(lex, dense, vector, query, np):
    sim = dense["mat"] @ vector
    raw = np.clip((sim - np.median(sim)) / max(sim.max() - np.median(sim), 1e-8), 0, 1)
    _, method, weight, expansion, guard = HYBRID
    sc = H.scores_for(H.row_scores(lex, dense["idx"]), H.dense_scores(sim, method), raw, dense["group"],
                      dense["positions"], method, H.guarded_weight(weight, guard, query), expansion)
    order = np.argsort(-sc, kind="stable")[:H.L.C.TOPN]
    return [(dense["ids"][i], float(sc[i])) for i in order if sc[i] > 0]


def _graph(store, ranked, dense, sid_of):
    seeds = {dense["mid_of"][sid]: sc for sid, sc in ranked if sid in dense["mid_of"]}
    out = store.propagate(seeds, scope="bench")
    return [sid_of[mid] for mid, _ in sorted(out.items(), key=lambda kv: -kv[1])[:H.L.C.TOPN] if mid in sid_of]


def tune(size):
    import numpy as np
    hits = {i: Counter() for i in range(len(GRID))}
    base = Counter()
    for ci, units, now, qs in H.data():
        if not H.include(ci, "dev"):
            continue
        with tempfile.TemporaryDirectory() as td:
            adapter = H.L.C.Teresis(Path(td))
            adapter.add_all(units)
            adapter.clock["t"] = now
            dense = _setup(adapter, size, ci, np)
            stock = adapter.s.w
            for n, (qi, query, cat, gold) in enumerate(qs):
                adapter.s.w = stock
                lex = [(adapter.sid[m.id], m.score) for m in adapter.s.recall(query, scope="bench", k=H.L.C.TOPN, touch=False)]
                hyb = _hybrid(lex, dense, dense["queries"][n], query, np)
                base[cat, "lexical"] += int(H.L.C.score([s for s, _ in lex], gold)[H.KEY])
                base[cat, "hybrid"] += int(H.L.C.score([s for s, _ in hyb], gold)[H.KEY])
                for i, setting in enumerate(GRID):
                    adapter.s.w = replace(stock, **setting, graph_ms=1e9)
                    for pipe, seeds in (("lexical", lex), ("hybrid", hyb)):
                        hits[i][cat, pipe] += int(H.L.C.score(_graph(adapter.s, seeds, dense, adapter.sid), gold)[H.KEY])
            adapter.s.w = stock
            adapter.close()
        print(f"tune c{ci} done", flush=True)
    table = []
    for i, setting in enumerate(GRID):
        h = hits[i]
        row = dict(setting=setting, **{p: sum(v for (c, q), v in h.items() if q == p) for p in ("lexical", "hybrid")},
                   worst_cat_delta=min(h[c, "hybrid"] - base[c, "hybrid"] for c, _ in base))
        table.append(row)
    best = max(table, key=lambda r: (r["worst_cat_delta"] >= -2, r["hybrid"], r["lexical"], -r["setting"]["graph"]))
    return dict(base={p: sum(v for (c, q), v in base.items() if q == p) for p in ("lexical", "hybrid")},
                grid=table, selected=best["setting"])


def serve(size, split, setting, max_ms):
    import numpy as np
    model = H.init_model(size)
    rows = []
    for ci, units, now, qs in H.data():
        if not H.include(ci, split):
            continue
        with tempfile.TemporaryDirectory() as td, concurrent.futures.ThreadPoolExecutor(max_workers=1) as worker:
            adapter = H.L.C.Teresis(Path(td))
            adapter.add_all(units)
            adapter.clock["t"] = now
            adapter.s._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            dense = _setup(adapter, size, ci, np)
            stock, tuned = adapter.s.w, replace(adapter.s.w, **setting)
            for qi, query, cat, gold in qs:
                adapter.s.w = tuned
                t0 = time.perf_counter()
                lg = [adapter.sid[m.id] for m in adapter.s.recall(query, scope="bench", k=H.L.C.TOPN, touch=False)]
                ms_lg = (time.perf_counter() - t0) * 1000
                adapter.s.w = stock
                t0 = time.perf_counter()
                deadline = t0 + max_ms / 1000
                pending = worker.submit(lambda q: next(model.query_embed(H.PREFIX + q)), query)
                lex = [(adapter.sid[m.id], m.score) for m in adapter.s.recall(query, scope="bench", k=H.L.C.TOPN, touch=False)]
                ms_lex = (time.perf_counter() - t0) * 1000
                hyb, fallback = lex, "deadline"
                try:
                    vector = pending.result(timeout=max(0, deadline - time.perf_counter()))
                    hyb, fallback = _hybrid(lex, dense, vector, query, np), None
                except concurrent.futures.TimeoutError:
                    pending.result()
                ms_h = (time.perf_counter() - t0) * 1000
                adapter.s.w = tuned
                hg = _graph(adapter.s, hyb, dense, adapter.sid)
                ms_hg = (time.perf_counter() - t0) * 1000
                adapter.s.w = stock
                ranked = {"lexical": [s for s, _ in lex], "lexical+graph": lg, "hybrid": [s for s, _ in hyb], "hybrid+graph": hg}
                rows.append(dict(conv=ci, qi=qi, cat=cat,
                                 fallback=fallback, ms={"lexical": ms_lex, "lexical+graph": ms_lg, "hybrid": ms_h, "hybrid+graph": ms_hg},
                                 hit={p: int(H.L.C.score(r, gold)[H.KEY]) for p, r in ranked.items()}))
            adapter.close()
        print(f"serve c{ci}: " + " ".join(f"{p}={sum(r['hit'][p] for r in rows if r['conv'] == ci)}" for p in PIPES)
              + f" /{len(qs)}", flush=True)
    return dict(setting=setting, hybrid=HYBRID, rows=rows, summary=summarize(rows))


def summarize(rows):
    out = {}
    for name, sub in (("all", rows), ("holdout 5-9", [r for r in rows if r["conv"] >= 5]),
                      ("dev 0-4", [r for r in rows if r["conv"] < 5])):
        if not sub:
            continue
        out[name] = {p: dict(hits=sum(r["hit"][p] for r in sub), n=len(sub),
                             p50_ms=pct([r["ms"][p] for r in sub], 50), p95_ms=pct([r["ms"][p] for r in sub], 95),
                             by_cat={c: sum(r["hit"][p] for r in sub if r["cat"] == c) for c in sorted({r["cat"] for r in sub})})
                     for p in PIPES}
        out[name]["cat_n"] = dict(Counter(r["cat"] for r in sub))
        out[name]["hybrid_fallbacks"] = sum(1 for r in sub if r["fallback"])
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["tune", "serve"])
    parser.add_argument("split", choices=["dev", "holdout", "all"])
    parser.add_argument("--size", default="small")
    parser.add_argument("--selected", type=json.loads)
    parser.add_argument("--max-ms", type=float, default=50)
    args = parser.parse_args()
    devices = [line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]]
    if os.environ.get("HF_HUB_OFFLINE") != "1" or devices != ["lo"]:
        raise SystemExit("run in unshare -Urn with HF_HUB_OFFLINE=1")
    H.ARTIFACTS = H.fixture_cache(H.CACHE, H.DATA)
    if args.mode == "tune":
        if args.split != "dev":
            parser.error("tune only on development conversations 0-4")
        out = tune(args.size)
        print(json.dumps({k: out[k] for k in ("base", "selected")}), flush=True)
    else:
        if args.selected is None:
            parser.error("serve requires a locked --selected setting")
        out = serve(args.size, args.split, args.selected, args.max_ms)
        print(json.dumps(out["summary"], indent=1), flush=True)
    (H.ARTIFACTS / f"graph-{args.size}-{args.split}-{args.mode}.json").write_text(json.dumps(out))


if __name__ == "__main__":
    main()
