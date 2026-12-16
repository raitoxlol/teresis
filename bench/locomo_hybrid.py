"""Offline LoCoMo10 hybrid retrieval pilot. See locomo_hybrid.md for staging."""
import argparse
import concurrent.futures
import hashlib
import itertools
import json
import math
import os
import re
import resource
import statistics
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))
import locomo as L

CACHE = ROOT / ".data" / "locomo-hybrid"
ARTIFACTS = CACHE
DATA = ROOT / ".data" / "locomo10.json"
KEY = "recall_any@5"
PREFIX = "Represent this sentence for searching relevant passages: "


def fixture_cache(cache, fixture):
    return cache / hashlib.sha256(fixture.read_bytes()).hexdigest()


def data():
    for ci, item in enumerate(json.loads(DATA.read_text())):
        units, now = L.units_for_conv(item["conversation"])
        questions = [
            (qi, q["question"], L.CAT_NAMES[int(q["category"])], gold)
            for qi, q in enumerate(item["qa"])
            if int(q["category"]) in L.CAT_NAMES
            if (gold := L.parse_evidence(q.get("evidence") or []))
        ]
        yield ci, units, now, questions


def init_model(size):
    from fastembed import TextEmbedding
    name = "Snowflake/snowflake-arctic-embed-m" if size == "arctic-m" else f"BAAI/bge-{size}-en-v1.5"
    return TextEmbedding(
        name, threads=2, local_files_only=True,
        providers=["CPUExecutionProvider"],
        specific_model_path=str(CACHE / (size if size == "arctic-m" else f"bge-{size}")),
    )


def session(sid):
    return sid.partition(":")[0]


def body(text):
    return re.sub(r"^\[[^\]]*\]\s*", "", text)


def get_docs(units, variant):
    for i, (sid, text, _) in enumerate(units):
        focus = body(text)
        if variant == "turn":
            yield focus
        else:
            others = [body(units[j][1])[:240] for j in range(max(0, i-2), min(len(units), i+3))
                      if i != j and session(sid) == session(units[j][0])]
            yield f"{focus}\nNearby dialogue: " + "\n".join(others) if others else focus


def encode(size, split):
    import numpy as np
    model = init_model(size)
    for ci, units, now, qs in data():
        if not include(ci, split):
            continue
        start = time.perf_counter()
        filename = ARTIFACTS / f"{size}-{ci}.npz"
        keys = [u[0] for u in units]
        docs = {v: np.asarray(list(model.passage_embed(get_docs(units, v), batch_size=12)), dtype=np.float32)
                for v in ("turn", "context")}
        ingested = time.perf_counter()
        vectors, times = [], []
        for _, q, _, _ in qs:
            s = time.perf_counter()
            vectors.append(next(model.query_embed(PREFIX + q)))
            times.append((time.perf_counter() - s) * 1000)
        np.savez(filename, **docs, sid=keys, queries=np.asarray(vectors, dtype=np.float32),
                 query_ms=times, ingest_ms=(ingested-start)*1000)
        print(f"{size} c{ci} {len(units)} docs {ingested-start:.1f}s; {len(qs)} queries {statistics.median(times):.2f}ms median", flush=True)


def include(ci, split):
    return split == "all" or (ci < 5) == (split == "dev")


def active_turns(adapter):
    where, params = adapter.s._active_sql()
    return {row[0]: adapter.sid[row[0]] for row in adapter.s._conn.execute(
        f"SELECT m.id FROM memories m WHERE {where}", params
    )}


def lexical(split, dest):
    output, db_sizes, times, active_ids = [], [], [], {}
    for ci, units, now, qs in data():
        if not include(ci, split):
            continue
        with tempfile.TemporaryDirectory() as td:
            adapter = L.C.Teresis(Path(td))
            adapter.add_all(units)
            adapter.clock["t"] = now
            active_ids[str(ci)] = list(active_turns(adapter).values())
            for qi, query, category, gold in qs:
                start = time.perf_counter()
                found = adapter.s.recall(query, scope="bench", k=L.C.TOPN, touch=False)
                times.append((time.perf_counter() - start) * 1000)
                ranks = [(adapter.sid[m.id], m.score) for m in found]
                output.append(dict(conv=ci, qi=qi, cat=category, gold=sorted(gold), lex=ranks, ms=times[-1]))
            adapter.close()
            db_sizes.append((Path(td) / "m.db").stat().st_size)
        print(f"lexical c{ci} {len(qs)} queries", flush=True)
    dest.write_text(json.dumps(dict(rows=output, stats=stats(times), db_sizes=db_sizes, active_ids=active_ids)))


def stats(times):
    return dict(p50_ms=round(statistics.median(times), 3),
                p95_ms=round(sorted(times)[math.ceil(len(times)*.95)-1], 3),
                peak_rss_mib=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 2))


def row_scores(lex, index):
    import numpy as np
    base = np.zeros(len(index), dtype=np.float32)
    for sid, score in lex:
        if sid in index:
            base[index[sid]] = score
    if lex and lex[0][1] > 0:
        base /= lex[0][1]
    return base


def dense_scores(sims, method):
    import numpy as np
    by_sim = np.argsort(-sims, kind="stable")
    chosen = by_sim[:50]
    dense = np.zeros_like(sims)
    if method == "score":
        floor = np.median(sims)
        dense[chosen] = (sims[chosen] - floor) / max(sims[chosen[0]] - floor, 1e-8)
    else:
        dense[chosen] = 8 / (8 + np.arange(len(chosen)))
    return dense


def turn_layout(ids):
    import numpy as np
    layout = [sid.split(":", 1) for sid in ids]
    return np.asarray([group for group, _ in layout]), np.asarray([int(pos) for _, pos in layout])


def expand(dense, score, group, positions, strength):
    import numpy as np
    if not strength:
        return score
    # Encourage an adjacent turn only if it independently matches the question.
    # At most two same-session turns on each side can corroborate it.
    support = np.zeros_like(score)
    for offset in (1, 2):
        distance = positions[offset:] - positions[:-offset]
        nearby = (group[offset:] == group[:-offset]) & (distance >= 1) & (distance <= 2)
        weight = nearby / np.maximum(distance, 1)
        support[offset:] = np.maximum(support[offset:], score[:-offset] * weight)
        support[:-offset] = np.maximum(support[:-offset], score[offset:] * weight)
    # Out-of-pool neighbors can enter via their raw dense similarity.
    return score + strength * dense * support


def params():
    for mode, method, w, support, time_guard in itertools.product(
        ("turn", "context", "mix"), ("score", "rrf"), (.25, .4, .55, .7, .85, 1.0), (0.0, .15, .35), (False, True)
    ):
        if w != 1.0 or not time_guard:
            yield mode, method, w, support, time_guard


def guarded_weight(w, time_guard, query):
    if time_guard and re.match(r"^\s*(when\b|what (time|date|year|month|day)\b|how long\b)", query, re.I):
        return min(w, .25)
    return w


def scores_for(base, dense, raw, group, positions, method, w, support):
    import numpy as np
    if method == "rrf":
        idx = np.argsort(-base, kind="stable")
        scale = np.zeros_like(base)
        scale[idx] = (8 / (8 + np.arange(len(idx)))) * (base[idx] > 0)
        base = scale
    score = (1-w)*base + w*dense
    return expand(raw, score, group, positions, support)


def tune(size, split, selected=None, partial=False):
    import numpy as np
    mode_settings = list(params()) if selected is None else [tuple(selected)]
    lex_path = ARTIFACTS / f"lex-{split}.json"
    if not lex_path.exists():
        lex_path = ARTIFACTS / "lex-all.json"
    lexical_data = json.loads(lex_path.read_text())
    outputs = {setting: [] for setting in mode_settings}
    for ci, units, _, qs in data():
        if not include(ci, split):
            continue
        path = ARTIFACTS / f"{size}-{ci}.npz"
        if partial and not path.exists():
            continue
        active = set(lexical_data["active_ids"][str(ci)])
        with np.load(path) as vs:
            stored_ids = vs["sid"].tolist()
            positions = [i for i, sid in enumerate(stored_ids) if sid in active]
            ids = [stored_ids[i] for i in positions]
            by_mode = {k: vs["queries"] @ vs[k][positions].T for k in ("turn", "context")}
        if not ids:
            raise ValueError(f"no active turns for conversation {ci}")
        idx = {sid: i for i, sid in enumerate(ids)}
        group, positions = turn_layout(ids)
        by_mode["mix"] = .65 * by_mode["turn"] + .35 * by_mode["context"]
        for n, (row, query) in enumerate(zip((r for r in lexical_data["rows"] if r["conv"] == ci), qs, strict=True)):
            assert row["qi"] == query[0]
            base = row_scores(row["lex"], idx)
            baseline = L.C.score([sid for sid, _ in row["lex"]], set(row["gold"]))[KEY]
            raw = {v: np.clip((sim[n]-np.median(sim[n]))/max(sim[n].max()-np.median(sim[n]), 1e-8), 0, 1)
                   for v, sim in by_mode.items()}
            ds = {(v, m): dense_scores(sim[n], m) for v, sim in by_mode.items() for m in ("score", "rrf")}
            for setting in mode_settings:
                v, m, w, b, time_guard = setting
                sc = scores_for(base, ds[v, m], raw[v], group, positions, m,
                                guarded_weight(w, time_guard, query[1]), b)
                ranks = np.argsort(-sc, kind="stable")[:5]
                hits = int(any(ids[i] in row["gold"] for i in ranks if sc[i] > 0))
                outputs[setting].append((ci, row["qi"], row["cat"], int(baseline), hits, [ids[i] for i in ranks]))
    if selected is None:
        if not any(outputs.values()):
            raise ValueError("no encoded conversations for tuning")
        def selection_key(k):
            rows = outputs[k]
            counts = Counter(r[2] for r in rows)
            deltas = Counter()
            for r in rows:
                deltas[r[2]] += r[4] - r[3]
            eligible = k[2] < 1 and all(deltas[cat] / n >= -.05 for cat, n in counts.items())
            return eligible, sum(r[4] for r in rows), -k[3], -k[2]
        ordered = sorted(outputs, key=selection_key, reverse=True)
    else:
        ordered = list(outputs)
    for k in ordered[:10]:
        print(k, sum(r[4] for r in outputs[k]), "/", len(outputs[k]))
    return {str(k): {"setting": list(k), "rows": outputs[k]} for k in ordered[:10]}


def serve(size, selected, split, max_ms, inject=None):
    import numpy as np
    mode, method, weight, expansion, time_guard = selected
    try:
        model = None if inject == "model" else init_model(size)
    except Exception as exc:
        print(f"local model unavailable: {type(exc).__name__}", flush=True)
        model = None
    rows, times, index_sizes, disk_extra, ingest_times = [], [], [], [], []
    for ci, units, now, qs in data():
        if not include(ci, split):
            continue
        if inject and ci != 0:
            continue
        with tempfile.TemporaryDirectory() as td, concurrent.futures.ThreadPoolExecutor(max_workers=1) as worker:
            db = Path(td) / "m.db"
            adapter = L.C.Teresis(Path(td))
            adapter.add_all(units)
            adapter.clock["t"] = now
            conn = adapter.s._conn
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            base_disk = db.stat().st_size
            mat = None
            path = ARTIFACTS / f"{size}-{ci}.npz"
            if model is not None and inject != "index" and path.exists():
                with np.load(path) as vs:
                    ids = vs["sid"].tolist()
                    staged = vs[mode] if mode != "mix" else .65 * vs["turn"] + .35 * vs["context"]
                    ingest_times.append(float(vs["ingest_ms"]))
                id_lookup = dict(zip(ids, staged, strict=True))
                active = active_turns(adapter)
                with adapter.s._write() as writer:
                    writer.executemany("INSERT INTO vectors(memory_id, model, vec) VALUES(?, ?, ?)",
                                       [(mid, size, id_lookup[sid].tobytes()) for mid, sid in active.items()])
                del staged, id_lookup
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                current = {active[r[0]]: np.frombuffer(r[1], dtype=np.float32) for r in conn.execute(
                    "SELECT memory_id, vec FROM vectors WHERE model=?", [size]
                )}
                ids = [sid for sid in ids if sid in current]
                if ids:
                    mat = np.stack([current[sid] for sid in ids])
                    idx = {sid: i for i, sid in enumerate(ids)}
                    group, positions = turn_layout(ids)
                del current
            index_sizes.append(0 if mat is None else mat.nbytes)
            disk_extra.append(db.stat().st_size-base_disk)
            pending = None
            for qi, query, category, gold in qs:
                start = time.perf_counter()
                deadline = start + max_ms / 1000
                engaged = mat is not None and (pending is None or pending.done())
                if engaged:
                    pending = worker.submit(lambda q: next(model.query_embed(PREFIX + q)), query)
                found = adapter.s.recall(query, scope="bench", k=L.C.TOPN, touch=False)
                lex = [(adapter.sid[m.id], m.score) for m in found]
                ranked = [sid for sid, _ in lex]
                if model is None:
                    fallback = "no-model"
                elif mat is None:
                    fallback = "no-index"
                else:
                    fallback = "deadline" if engaged else "busy"
                if engaged and time.perf_counter() < deadline:
                    try:
                        vector = pending.result(timeout=max(0, deadline-time.perf_counter()))
                        sim = mat @ vector
                        raw = np.clip((sim-np.median(sim))/max(sim.max()-np.median(sim), 1e-8), 0, 1)
                        sc = scores_for(row_scores(lex, idx), dense_scores(sim, method), raw, group, positions,
                                        method, guarded_weight(weight, time_guard, query), expansion)
                        order = np.argsort(-sc, kind="stable")
                        if time.perf_counter() <= deadline:
                            ranked = [ids[i] for i in order[:L.C.TOPN] if sc[i] > 0]
                            fallback = None
                    except TimeoutError:
                        pass
                    except Exception as exc:
                        fallback = f"dense-error:{type(exc).__name__}"
                if inject:
                    assert ranked == [sid for sid, _ in lex]
                elapsed = (time.perf_counter() - start) * 1000
                times.append(elapsed)
                rows.append(dict(conv=ci, qi=qi, cat=category, base=int(L.C.score([sid for sid, _ in lex], gold)[KEY]),
                                 hit=int(L.C.score(ranked, gold)[KEY]), ms=elapsed, fallback=fallback))
            adapter.close()
        print(f"hybrid c{ci}: {sum(r['hit'] for r in rows if r['conv'] == ci)}/{len(qs)}", flush=True)
    return dict(setting=selected, rows=rows, stats=stats(times), matrix_bytes=index_sizes,
                extra_sqlite_bytes=disk_extra, encode_combinations_ms=ingest_times)


def main():
    global ARTIFACTS, CACHE, DATA
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["encode", "lexical", "tune", "serve"])
    parser.add_argument("split", choices=["dev", "holdout", "all"])
    parser.add_argument("--size", choices=["small", "base", "arctic-m"], default="small")
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--cache", type=Path, default=CACHE)
    parser.add_argument("--selected", type=json.loads)
    parser.add_argument("--partial-dev", action="store_true")
    parser.add_argument("--max-ms", type=float, default=50)
    parser.add_argument("--inject-fallback", choices=["model", "index", "deadline"])
    args = parser.parse_args()
    devices = [line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]]
    if os.environ.get("HF_HUB_OFFLINE") != "1" or devices != ["lo"]:
        raise SystemExit("run in unshare -Urn with HF_HUB_OFFLINE=1")
    CACHE, DATA = args.cache, args.data
    ARTIFACTS = fixture_cache(CACHE, DATA)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    if args.mode == "encode":
        encode(args.size, args.split)
    elif args.mode == "lexical":
        lexical(args.split, ARTIFACTS / f"lex-{args.split}.json")
    elif args.mode == "tune":
        if args.split != "dev" and args.selected is None:
            parser.error("non-development runs require locked parameters")
        if args.partial_dev and args.split != "dev":
            parser.error("partial runs only on development data")
        out = tune(args.size, args.split, args.selected, args.partial_dev)
        stage = "partial" if args.partial_dev else "fixed" if args.selected else "tune"
        (ARTIFACTS / f"{args.size}-{args.split}-{stage}.json").write_text(json.dumps(out))
    else:
        if args.selected is None:
            parser.error("serving runs require locked parameters")
        out = serve(args.size, args.selected, args.split, 0 if args.inject_fallback == "deadline" else args.max_ms,
                    args.inject_fallback)
        if args.inject_fallback:
            assert out["rows"] and all(r["fallback"] and r["hit"] == r["base"] for r in out["rows"])
            print(f"{args.inject_fallback}: all {len(out['rows'])} queries took fallback with matching baseline hits")
        else:
            (ARTIFACTS / f"{args.size}-{args.split}-serve.json").write_text(json.dumps(out))


if __name__ == "__main__":
    main()
