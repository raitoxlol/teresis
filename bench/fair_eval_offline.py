"""Fresh end-to-end turn retrieval measurements for fair_eval's offline mode."""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import resource
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import closing
from importlib.metadata import distributions
from pathlib import Path

import compare as adapters
from locomo import CAT_NAMES, ROOT, parse_evidence, units_for_conv
from locomo_production_hybrid import PREFIX, MeasuredStore
from teresis import Weights
from teresis.embed import FastEmbedEmbedder

K = 5
WARMUP = "What did the speakers talk about?"
SYSTEMS = ("teresis", "teresis-offline-hybrid", "fts5", "holographic", "chroma", "lancedb")
NOT_RUN = {
    "teresis-emb": "Ollama mode; the offline FastEmbed hybrid is measured instead.",
    "mem0-llm": "Harness mode requires Ollama generation on writes; not a zero-LLM mode.",
    "mem0-hybrid": "Harness mode requires Ollama and its hybrid Qdrant setup.",
    "basicmemory": "Harness mode requires Ollama for hybrid embeddings.",
    "engram": "Harness mode requires Ollama for hybrid embeddings.",
    "tam": "Fair behavior harness mode requires Ollama embeddings; its separate LoCoMo adapter has no staged model.",
    "honcho": "Harness mode requires a running Honcho service.",
    "supermemory": "Hosted API; not a local provider.",
}


def isolated_network():
    interfaces = json.loads(subprocess.check_output(["ip", "-json", "link"], text=True))
    if len(interfaces) != 1 or interfaces[0]["ifname"] != "lo" or "UP" in interfaces[0]["flags"]:
        raise ValueError("offline comparison requires only loopback, administratively down (run with unshare -Urn)")
    return {"interfaces": ["lo"], "loopback_up": False}


def workload(data):
    for ci, item in enumerate(data):
        units, now = units_for_conv(item["conversation"])
        qa = []
        for qi, question in enumerate(item["qa"]):
            category = CAT_NAMES.get(int(question["category"]))
            gold = parse_evidence(question.get("evidence") or [])
            if category and gold:
                qa.append((f"c{ci}_q{qi}", category, question["question"], sorted(gold)))
        yield sorted(units, key=lambda row: row[2]), now, qa


def count_recall(groups, category, ranked, gold):
    hits = len(set(gold).intersection(ranked))
    for key in ("overall", category):
        group = groups.setdefault(key, Counter())
        group.update(queries=1, any_hits=int(hits > 0), all_hits=int(hits == len(gold)),
                     evidence_hits=hits, evidence_total=len(gold))


def percentiles(times):
    ordered = sorted(times)
    return {
        "n": len(times),
        "p50": statistics.median(times),
        "p95": ordered[math.ceil(0.95 * len(times)) - 1],
    }


class TeresisOffline:
    def __init__(self, root, embedder):
        self.now = 0.0
        self.store = MeasuredStore(root / "memory.db", embedder=embedder, reranker=None,
                                   weights=Weights(), clock=lambda: self.now)
        self.ids = {}
        self.vectors = 0

    def add_all(self, units):
        for turn, text, self.now in units:
            result = self.store.remember(text, scope="bench", kind="episode",
                                         meta={"session_id": turn.split(":", 1)[0]})
            self.ids.setdefault(result.id, turn)

    def check_index(self):
        self.vectors = self.store.stats()["vectors"]
        if self.store.embedder and not self.vectors:
            raise ValueError("hybrid write produced no vectors")

    def search(self, query, now, *, k):
        self.now = now
        self.store.pool_status = None
        return [self.ids[m.id] for m in self.store.recall(query, scope="bench", k=k, touch=False)]

    def close(self):
        self.store.close()


def make_adapter(system, root, embedder, hermes, holographic_plugin):
    if system in ("teresis", "teresis-offline-hybrid"):
        return TeresisOffline(root, embedder)
    if system == "fts5":
        return adapters.SQLiteFTS5(root)
    if system == "holographic":
        if hermes is None or not hermes.is_dir():
            raise ValueError("stage the Hermes checkout and pass --hermes")
        plugin = holographic_plugin if holographic_plugin is not None else hermes / "plugins/memory/holographic"
        if not plugin.is_dir():
            raise ValueError("stage --hermes and (for out-of-tree releases) --holographic-plugin")
        return adapters.Holographic(root, hermes, plugin_dir=holographic_plugin)
    if system == "chroma":
        return adapters.Chroma(root, embedder=embedder)
    if system == "lancedb":
        return adapters.LanceDBHybrid(root, embedder=embedder)
    raise ValueError(f"unknown offline system: {system}")


def measure(system, fixture, model, hermes, holographic_plugin, sanity_facts):
    tasks = list(workload(json.loads(fixture.read_bytes())))
    embedder = None
    if system in ("teresis-offline-hybrid", "chroma", "lancedb"):
        if model is None or not model.is_dir():
            raise ValueError("stage the FastEmbed ONNX files and pass --model-dir")
        embedder = FastEmbedEmbedder(specific_model_path=str(model), query_prefix=PREFIX)

    # Compare with no precomputed vectors, no telemetry, and the same staged encoder.
    os.environ.pop("BENCH_EMBED_CACHE", None)
    os.environ["ANONYMIZED_TELEMETRY"] = "False"
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"

    def open_store(root):
        return closing(make_adapter(system, Path(root), embedder, hermes, holographic_plugin))

    with tempfile.TemporaryDirectory() as root, open_store(root) as store:
        units = [(f"S:{i}", fact, 1_700_000_000.0 + i) for i, (fact, _, _) in enumerate(sanity_facts)]
        store.add_all(units)
        for i, (_, ask, _) in enumerate(sanity_facts):
            if store.search(ask, 1_700_086_400.0, k=K)[:1] != [units[i][0]]:
                raise ValueError(f"positive recall sanity gate failed on fact {i + 1}")

    query_ms, batch_ms = [], []
    groups, modes = {}, Counter()
    indexed_vectors = 0
    input_turns = 0
    unavailable_gold_ids = 0
    query_ids = []
    for units, now, questions in tasks:
        unit_ids = {unit[0] for unit in units}
        with tempfile.TemporaryDirectory() as root, open_store(root) as store:
            start = time.perf_counter_ns()
            store.add_all(units)
            batch_ms.append((time.perf_counter_ns() - start) / 1e6)
            input_turns += len(units)
            if isinstance(store, TeresisOffline):
                store.check_index()
                indexed_vectors += store.vectors
            store.search(WARMUP, now, k=K)
            for qid, category, query, gold in questions:
                old_fallbacks = getattr(store, "vector_fallbacks", 0)
                start = time.perf_counter_ns()
                ranked = store.search(query, now, k=K)
                query_ms.append((time.perf_counter_ns() - start) / 1e6)
                if len(ranked) > K:
                    raise ValueError(f"{system} returned more than {K} turns")
                if system == "teresis-offline-hybrid":
                    modes[store.store.pool_status or "no-dense-pool"] += 1
                elif system == "lancedb":
                    modes["dense-fallback" if old_fallbacks != store.vector_fallbacks else "hybrid"] += 1
                count_recall(groups, category, ranked, gold)
                unavailable_gold_ids += len(set(gold) - unit_ids)
                query_ids.append(qid)
    if system == "teresis-offline-hybrid" and not modes["available"]:
        raise ValueError("no timed queries received a Teresis dense pool")
    if system == "lancedb" and not modes["hybrid"]:
        raise ValueError("all timed LanceDB queries fell back to dense-only search")
    return {
        "system": system,
        "status": "ok",
        "positive_sanity": len(sanity_facts),
        "input_turns": input_turns,
        "unavailable_gold_ids": unavailable_gold_ids,
        "query_ids_sha256": hashlib.sha256("\n".join(query_ids).encode()).hexdigest(),
        "recall": {
            label: {**counts,
                    "any_at_5": counts["any_hits"] / counts["queries"],
                    "all_at_5": counts["all_hits"] / counts["queries"],
                    "micro_evidence_at_5": counts["evidence_hits"] / counts["evidence_total"]}
            for label, counts in groups.items()
        },
        "query_ms": percentiles(query_ms),
        "write_batch_ms": percentiles(batch_ms),
        "peak_rss_mib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024,
        "write_path": {"generative_llm_calls": 0, "ip_network_available": False,
                       "local_encoder": embedder.name if embedder else None},
        "teresis_vectors_indexed": indexed_vectors if isinstance(store, TeresisOffline) else None,
        "timed_query_modes": dict(modes),
    }


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def revision(path):
    return subprocess.check_output(["git", "-C", str(path), "rev-parse", "HEAD"], text=True).strip()


def run(fixture, model, hermes, holographic_plugin, output):
    network = isolated_network()
    results = []
    for system in SYSTEMS:
        cmd = [sys.executable, "-I", str(Path(__file__).with_name("fair_eval.py")),
               "--offline-locomo", str(fixture), "--offline-worker", system]
        for option, value in (("--model-dir", model), ("--hermes", hermes), ("--holographic-plugin", holographic_plugin)):
            if value is not None:
                cmd.extend((option, str(value.resolve())))
        worker = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, env={
            **os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
        })
        if worker.returncode:
            raise RuntimeError(f"{system}: offline worker exited {worker.returncode}")
        result = json.loads(worker.stdout)
        results.append(result)
        print(f"{system}: {result['status']}" +
              (f" ({result['reason']})" if "reason" in result else ""), flush=True)

    completed = [r for r in results if r["status"] == "ok"]
    if len({(r["input_turns"], r["query_ids_sha256"]) for r in completed}) > 1:
        raise RuntimeError("providers did not consume the same fixture")
    cpu = dict(line.strip().split("\t: ", 1) for line in Path("/proc/cpuinfo").read_text().splitlines()
               if "\t: " in line)
    report = {
        "benchmark": "fair-eval-offline-locomo-v1",
        "source_revision": revision(ROOT),
        "source_sha256": {str(p.relative_to(ROOT)): sha256(p) for p in
                          (Path(__file__), Path(__file__).with_name("fair_eval.py"), Path(adapters.__file__))},
        "fixture_sha256": sha256(fixture),
        "machine": {"platform": platform.platform(), "cpu": cpu.get("model name"),
                    "logical_cpus_available": len(os.sched_getaffinity(0)),
                    "memory": Path("/proc/meminfo").read_text().splitlines()[0].split(":", 1)[1].strip(),
                    "python": platform.python_version(), "sqlite": sqlite3.sqlite_version},
        "packages": {d.metadata["Name"]: d.version for d in sorted(distributions(), key=lambda d: d.metadata["Name"])},
        "hermes_revision": revision(hermes) if hermes and hermes.is_dir() else None,
        "holographic_revision": revision(holographic_plugin)
        if holographic_plugin and holographic_plugin.is_dir() else None,
        "encoder_files_sha256": {p.name: sha256(p) for p in sorted(model.iterdir()) if p.is_file()}
        if model and model.is_dir() else None,
        "network": network,
        "worker_env": {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
        "k": K,
        "warmup_query_per_conversation": WARMUP,
        "systems": results + [{"system": system, "status": "not-run", "reason": reason}
                              for system, reason in NOT_RUN.items()],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n")
    return int(any(r["status"] != "ok" for r in results[:2]) or not any(
        r["status"] == "ok" and r["system"] != "fts5" for r in results[2:]))
