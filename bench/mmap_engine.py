"""Independent offline trials of current SQLite and the experimental mmap store."""

from __future__ import annotations

import argparse
import json
import os
import resource
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import teresis
from teresis import MemoryStore
from teresis.embed import FastEmbedEmbedder

import corrections
import corrections_downstream
import corrections_holdout
import corrections_holdout2
from fair_eval_offline import count_recall, isolated_network, percentiles, workload
from locomo_production_hybrid import PREFIX
from ruler_retrieval import documents, tokens

K = 5
NOW = 1_700_000_000.0
DIM = 384
INTERRUPTED = "interrupted transaction"


class NativeCorrections:
    def __init__(self, db, *, backend, encoder, include_stale, **_):
        self.store = open_store(backend, db.parent)
        self.backend = backend
        self.encoder = encoder
        self.include_stale = include_stale

    def remember(self, content, *, scope, key=None, meta=None, replaces=None):
        from teresis.mmap_store import Evidence, Relation

        sources = (meta or {}).get("derived_from", ())
        evidence = [Evidence(source, Relation.DERIVES) for source in sources]
        kwargs = dict(key=key or "", replaces=replaces or 0, evidence=evidence)
        if self.backend == "mmap-v2":
            id = self.store.add(content, **kwargs)
        else:
            id = self.store.add(content, self.encoder.embed([content]), infer=True, **kwargs)
        return SimpleNamespace(id=id)

    def recall(self, query, *, scope, k, touch, explain=False):
        hits = native_recall(self.backend, self.store, query, self.encoder, k=k, include_stale=self.include_stale)
        result = []
        for hit in hits:
            node = self.store.get(hit.id)
            why = {"revised": {"hops": node.stale_hops}} if explain and node.stale_hops else {}
            result.append(SimpleNamespace(id=node.id, content=node.content, why=why))
        return result

    def close(self):
        self.store.close()


def corrections_trials(backend, encoder, *, sqlite_bge=False):
    result = {}
    trials = [
        ("main", corrections, lambda: corrections.run()),
        ("downstream", corrections_downstream, lambda: corrections_downstream.run()),
        ("holdout1", corrections, lambda: corrections.run(corrections_holdout.HOLDOUT)),
        ("holdout2", corrections, lambda: corrections.run(corrections_holdout2.H2)),
    ]
    for name, module, run in trials:
        if backend in ("mmap", "mmap-v2"):
            with patch.object(module, "MemoryStore",
                              lambda db, **kw: NativeCorrections(db, backend=backend, encoder=encoder,
                                                                 include_stale=name == "downstream", **kw)):
                report = run()
        elif sqlite_bge:
            def sqlite_factory(db, **kwargs):
                return MemoryStore(db, **(kwargs | {"embedder": encoder}))

            with patch.object(module, "MemoryStore", sqlite_factory):
                report = run()
        else:
            report = run()
        result[name] = {k: v for k, v in report.items() if k != "results"}
    return result


def open_store(backend, root, encoder=None, *, clock=lambda: NOW):
    if backend == "mmap-v2":
        from teresis.mmap_store import EpisodicStore

        return EpisodicStore(root / "memory.teresis")
    if backend == "mmap":
        from teresis.mmap_store import MmapStore

        return MmapStore(root / "memory.teresis")
    store = MemoryStore(root / "memory.db", embedder=encoder, reranker=None, clock=clock)
    if backend == "sqlite-full":
        store._conn.execute("PRAGMA synchronous=FULL")
    return store


def native_recall(backend, store, text, encoder, *, k=K, include_stale=False):
    if backend == "mmap-v2":
        return store.search(text, k, include_stale=include_stale)
    vectors = encoder.embed_query([text]) if hasattr(encoder, "embed_query") else encoder.embed([text])
    return store.hybrid(text, vectors, k, include_stale=include_stale)


def locomo_trials(backend, encoder, fixture, *, dev_only=False, checkpoint_every=0):
    results = {"all": {}, "dev_0_4": {}, "heldout_5_9": {}}
    methods = ("maxsim", "graph_maxsim") if backend == "mmap-v2" else ("lexical", "maxsim", "hybrid")
    ablation = {method: {} for method in methods}
    times = []
    for ci, (units, now, qa) in enumerate(workload(json.loads(fixture.read_bytes()))):
        if dev_only and ci >= 5:
            break
        instant = 0.0
        with tempfile.TemporaryDirectory() as root, open_store(backend, Path(root), encoder,
                                                               clock=lambda: instant) as store:
            ids = {}
            for n, (turn, content, instant) in enumerate(units, 1):
                if backend == "mmap-v2":
                    id = store.add(content, session=turn.split(":", 1)[0])
                elif backend == "mmap":
                    session = turn.split(":", 1)[0]
                    context = store.context(content, session)
                    id = store.add(content, encoder.embed([context]), session=session)
                else:
                    id = store.remember(content, scope="bench", kind="episode",
                                        meta={"session_id": turn.split(":", 1)[0]}).id
                ids.setdefault(id, turn)
                if checkpoint_every and n % checkpoint_every == 0:
                    store.checkpoint()
            instant = now
            for _, category, query, gold in qa:
                start = time.perf_counter()
                if backend == "mmap-v2":
                    found = store.search(query, K)
                elif backend == "mmap":
                    vectors = encoder.embed_query([query])
                    found = store.hybrid(query, vectors, K)
                else:
                    found = store.recall(query, scope="bench", k=K, touch=False)
                times.append((time.perf_counter() - start) * 1000)
                ranked = [ids[m.id] for m in found]
                count_recall(results["all"], category, ranked, gold)
                split = "dev_0_4" if ci < 5 else "heldout_5_9"
                count_recall(results[split], category, ranked, gold)
                if ci < 5 and backend == "mmap-v2":
                    count_recall(ablation["graph_maxsim"], category, ranked, gold)
                    hits = store.search(query, K, graph=False)
                    count_recall(ablation["maxsim"], category, [ids[m.id] for m in hits], gold)
                elif ci < 5 and backend == "mmap":
                    count_recall(ablation["hybrid"], category, ranked, gold)
                    for method, hits in (("lexical", store.hybrid(query, k=K)),
                                         ("maxsim", store.search(vectors, K))):
                        count_recall(ablation[method], category, [ids[m.id] for m in hits], gold)
        print(f"LoCoMo c{ci}: {len(qa)} queries", flush=True)
    result = {"scores": results, "recall_ms": percentiles(times)}
    if backend in ("mmap", "mmap-v2"):
        result["ablation_0_4"] = ablation
    return result


def ruler_trials(backend, encoder, fixture, *, checkpoint_every=0):
    from pyarrow.parquet import ParquetFile

    results = {}
    sources = {"ruler_qa1_197K", "ruler_qa2_421K"}
    for row in ParquetFile(fixture).read().to_pylist():
        source = row["metadata"]["source"]
        if source not in sources:
            continue
        docs = documents(row["context"])
        if not docs or source in results:
            raise ValueError(f"unexpected context: {source}")
        with tempfile.TemporaryDirectory() as root, open_store(backend, Path(root)) as store:
            if backend == "mmap-v2":
                for content in docs:
                    store.add(content)
            elif backend == "mmap":
                for start in range(0, len(docs), 32):
                    batch = docs[start:start + 32]
                    for n, (content, vector) in enumerate(zip(batch, encoder.embed(batch), strict=True), start + 1):
                        store.add(content, [vector])
                        if checkpoint_every and n % checkpoint_every == 0:
                            store.checkpoint()
            else:
                for i, content in enumerate(docs):
                    store.remember(content, scope="bench", key=f"document/{i}")
                store.embedder = encoder
                store.embed_missing()
            hits = count = covered = 0
            times = []
            normalized = [f" {tokens(doc)} " for doc in docs]
            for question, answers in zip(row["questions"], row["answers"], strict=True):
                aliases = {f" {s} " for answer in answers if (s := tokens(answer))}
                count += 1
                covered += any(alias in doc for doc in normalized for alias in aliases)
                start = time.perf_counter()
                if backend in ("mmap", "mmap-v2"):
                    ranked = [store.get(hit.id) for hit in native_recall(backend, store, question, encoder)]
                else:
                    ranked = store.recall(question, scope="bench", k=K, touch=False, explain=True)
                times.append((time.perf_counter() - start) * 1000)
                hits += any(alias in f" {tokens(item.content)} " for item in ranked for alias in aliases)
        results[source] = dict(hits=hits, count=count, corpus_covered=covered, recall_ms=percentiles(times))
        print(f"{source}: {hits}/{count}", flush=True)
    if results.keys() != sources:
        raise ValueError("expected both MemoryAgentBench RULER-QA contexts")
    return results


def sample(i):
    return f"Operation asset{i:07d} audit register inventory reference."


class FixtureEncoder:
    """Same deterministic random 384-d single vector for each text and query."""

    name = "fixture-384"

    def embed(self, texts):
        import numpy as np

        return [np.random.default_rng(int(text.split()[1][5:])).standard_normal(DIM).tolist() for text in texts]


def crash_worker(backend, root):
    with open_store(backend, root) as store:
        if backend in ("mmap", "mmap-v2"):
            path = root / "memory.teresis"
            if backend == "mmap-v2":
                with tempfile.TemporaryDirectory(dir=root) as probe_root, open_store(
                    backend, Path(probe_root)
                ) as probe:
                    probe_path = Path(probe_root) / path.name
                    start = probe_path.stat().st_size
                    probe.add(INTERRUPTED)
                    # A fully flushed frame followed by no commit marker.
                    increment = probe_path.stat().st_size - start - len(b"EPICMIT2")
            else:
                increment = 12 + 28 + len(INTERRUPTED)
            end = path.stat().st_size + increment
            resource.setrlimit(resource.RLIMIT_FSIZE, (end, resource.RLIM_INFINITY))
            signal.signal(signal.SIGXFSZ, lambda *_: os.kill(os.getpid(), signal.SIGSTOP))
            store.add(INTERRUPTED)
        else:
            with store._write():
                store.remember(INTERRUPTED, scope="bench")
                os.kill(os.getpid(), signal.SIGSTOP)


def crash_trial(backend, root, n, expected, encoder):
    with subprocess.Popen([sys.executable, __file__, backend, "crash", "--root", str(root)]) as child:
        try:
            _, status = os.waitpid(child.pid, os.WUNTRACED)
            if not os.WIFSTOPPED(status):
                raise RuntimeError("crash worker did not reach its uncommitted write")
        finally:
            child.kill()
            child.wait(timeout=5)
        if child.returncode != -signal.SIGKILL:
            raise RuntimeError("expected SIGKILL")
    start = time.perf_counter()
    with open_store(backend, root, encoder) as store:
        if backend in ("mmap", "mmap-v2"):
            count = len(store)
            last = store.get(expected).content
        else:
            count, = store._conn.execute("SELECT count(*) FROM memories").fetchone()
            last, = store._conn.execute("SELECT content FROM memories WHERE id=?", (expected,)).fetchone()
        elapsed = (time.perf_counter() - start) * 1000
        if count != n or last != sample(n - 1):
            raise RuntimeError("committed prefix not recovered")
        query = sample(n // 2)
        if backend in ("mmap", "mmap-v2"):
            matches = [store.get(hit.id) for hit in native_recall(backend, store, query, encoder)]
        else:
            matches = store.recall(query, scope="bench", k=K, touch=False)
        first_recall = (time.perf_counter() - start) * 1000
        if not any(m.content == query for m in matches):
            raise RuntimeError("first recall missed the exact target")
        if backend in ("mmap", "mmap-v2"):
            if store.add("post-crash write") != n + 1:
                raise RuntimeError("uncommitted record consumed an id")
        else:
            store.remember("post-crash write", scope="bench")
    return {"open_count_get_ms": elapsed, "open_count_get_first_recall_ms": first_recall,
            "confirmed_records": count, "post_crash_write": True}


def scale_trial(backend, n, parent):
    encoder = FixtureEncoder()
    write, recall = [], []
    checkpoint_ms = None
    with tempfile.TemporaryDirectory(dir=parent) as path:
        root = Path(path)
        with open_store(backend, root, encoder) as store:
            for i in range(n):
                text = sample(i)
                key = f"asset/{i}"
                start = time.perf_counter()
                if backend == "mmap-v2":
                    expected = store.add(text, key=key)
                elif backend == "mmap":
                    expected = store.add(text, encoder.embed([text]), key=key)
                else:
                    expected = store.remember(text, scope="bench", kind="episode", key=key).id
                write.append((time.perf_counter() - start) * 1000)

            def query(text):
                if backend in ("mmap", "mmap-v2"):
                    return [store.get(hit.id) for hit in native_recall(backend, store, text, encoder)]
                return store.recall(text, scope="bench", k=K, touch=False)

            query(sample(0))
            hits = 0
            for i in range(100):
                text = sample(i * (n // 100))
                start = time.perf_counter()
                matches = query(text)
                recall.append((time.perf_counter() - start) * 1000)
                hits += any(m.content == text for m in matches)
            if backend == "mmap" and hasattr(store, "checkpoint"):
                start = time.perf_counter()
                store.checkpoint()
                checkpoint_ms = (time.perf_counter() - start) * 1000
        disk = sum(f.stat().st_size for f in root.iterdir())
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        crash = crash_trial(backend, root, n, expected, encoder)
    return {"n": n, "write_ms": percentiles(write), "recall_ms": percentiles(recall), "checkpoint_ms": checkpoint_ms,
            "recall_hits_at_5": hits, "peak_rss_mib_before_recovery": peak, "disk_bytes_after_close": disk,
            "crash": crash}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backend", choices=["sqlite", "sqlite-full", "mmap", "mmap-v2"])
    parser.add_argument("trial", choices=["locomo", "ruler", "corrections", "scale", "crash"])
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--n", type=int, choices=[1000, 10000, 50000])
    parser.add_argument("--sqlite-bge", action="store_true", help="also use BGE in SQLite Corrections")
    parser.add_argument("--locomo-dev-only", action="store_true", help="evaluate only conversations 0–4")
    parser.add_argument("--checkpoint-every", type=int, default=0, metavar="N",
                        help="checkpoint every N inputs during native v1 LoCoMo/RULER ingest")
    args = parser.parse_args()
    if args.sqlite_bge and (args.backend, args.trial) != ("sqlite", "corrections"):
        parser.error("--sqlite-bge requires sqlite corrections")
    if args.locomo_dev_only and args.trial != "locomo":
        parser.error("--locomo-dev-only requires locomo")
    if args.checkpoint_every < 0 or (args.checkpoint_every and
                                     (args.backend != "mmap" or args.trial not in {"locomo", "ruler"})):
        parser.error("--checkpoint-every requires a positive interval and native v1 LoCoMo or RULER")
    if args.trial == "crash":
        crash_worker(args.backend, args.root)
        return

    isolated_network()
    if os.environ.get("HF_HUB_OFFLINE") != "1" or os.environ.get("OPENBLAS_NUM_THREADS") != "1":
        parser.error("require HF_HUB_OFFLINE=1 and OPENBLAS_NUM_THREADS=1")
    encoder = FastEmbedEmbedder(specific_model_path=str(args.root / "bge-small"), query_prefix=PREFIX)
    if args.trial == "locomo":
        result = locomo_trials(args.backend, encoder, args.root / "locomo10.json", dev_only=args.locomo_dev_only,
                               checkpoint_every=args.checkpoint_every)
    elif args.trial == "ruler":
        result = ruler_trials(args.backend, encoder, args.root / "mab.parquet", checkpoint_every=args.checkpoint_every)
    elif args.trial == "corrections":
        result = corrections_trials(args.backend, encoder, sqlite_bge=args.sqlite_bge)
    else:
        if args.n is None:
            parser.error("scale requires --n")
        result = scale_trial(args.backend, args.n, args.root)
    report = {"backend": args.backend, "trial": args.trial, "package": teresis.__file__,
              "peak_rss_mib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024,
              "result": result}
    if args.sqlite_bge:
        report["sqlite_bge"] = True
    if args.checkpoint_every:
        report["checkpoint_every"] = args.checkpoint_every
    output = json.dumps(report, indent=2, sort_keys=True)
    print(output, flush=True)
    if args.out:
        args.out.write_text(output + "\n")


if __name__ == "__main__":
    main()
