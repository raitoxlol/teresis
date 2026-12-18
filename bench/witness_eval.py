"""Paired offline retrieval evaluation. See witness.md for data and protocol."""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import tarfile
import tempfile
from collections import Counter
from pathlib import Path
from time import perf_counter

from locomo import CAT_NAMES, ROOT, parse_evidence, units_for_conv
from locomo_production_hybrid import MODELS, PREFIX

from teresis import MemoryStore, Weights
from teresis.embed import FastEmbedEmbedder
from teresis.witness import _WitnessIndex

DATA = ROOT / ".data"
NOW = 1_700_000_000.0
K = 5


def evaluate(store, labels, questions):
    start = perf_counter()
    index = _WitnessIndex(store, "bench")
    build_ms = (perf_counter() - start) * 1000
    recent = sorted(index.rows, key=lambda i: index.rows[i].created_at, reverse=True)
    for group, question, gold in questions:
        start = perf_counter()
        base = store.recall(question, scope="bench", inherit=False, k=K, touch=False, explain=True)
        recalled = perf_counter()
        plan = index.plan(question, base, k=K)
        end = perf_counter()
        ids = [m.id for m in base]
        filled = list(dict.fromkeys(ids + recent[:K]))[:K]
        result = dict(group=group, operator=plan.operator, changed=set(ids) != set(plan.ranked),
                      hybrid=any("hybrid" in (m.why or {}) for m in base),
                      base_ms=(recalled - start) * 1000, join_ms=(end - recalled) * 1000,
                      build_ms=build_ms, documents=len(index.rows))
        for name, ranked in (("base", ids), ("fill", filled), ("join", plan.ranked)):
            assert len(ranked) == len(set(ranked)) <= K
            found = gold.intersection(labels[i] for i in ranked)
            result[name] = dict(any=bool(found), all=found == gold, fraction=len(found) / len(gold))
        yield result


def hotpot(root, model):
    from pyarrow.parquet import ParquetFile

    # Pool unrelated contexts; don't tell retrieval which ten belong to a question.
    data = ParquetFile(DATA / "hotpot.parquet")
    for b, batch in enumerate(data.iter_batches(batch_size=50)):
        if b == 20:
            break
        questions = []
        docs = {}
        for row in batch.to_pylist():
            context = row["context"]
            for title, sentences in zip(context["title"], context["sentences"], strict=True):
                docs.setdefault(title, "".join(sentences))
            questions.append((row["type"], row["question"], set(row["supporting_facts"]["title"])))
        with MemoryStore(root / f"{b}.db", embedder=None, reranker=None,
                         weights=Weights(), clock=lambda: NOW) as store:
            labels = {}
            for i, (title, body) in enumerate(sorted(docs.items())):
                m = store.remember(f"{title}\n{body}", key=f"doc/{i}", scope="bench")
                labels[m.id] = title
            if model:
                store.embedder = model
                if store.embed_missing() != len(docs):
                    raise RuntimeError("incomplete document index")
            yield from evaluate(store, labels, questions)


def musique(root, model):
    with (DATA / "musique.jsonl").open() as data:
        for line in data:
            row = json.loads(line)
            labels = {}
            gold = {p["idx"] for p in row["paragraphs"] if p["is_supporting"]}
            with tempfile.TemporaryDirectory(dir=root) as tmp, MemoryStore(
                Path(tmp) / "memory.db", embedder=model, reranker=None, weights=Weights(), clock=lambda: NOW
            ) as store:
                for i, p in enumerate(sorted(row["paragraphs"], key=lambda p: (p["title"], p["paragraph_text"]))):
                    m = store.remember(f'{p["title"]}\n{p["paragraph_text"]}', key=f"doc/{i}", scope="bench")
                    labels[m.id] = p["idx"]
                yield from evaluate(store, labels, [(f"{len(gold)} supports", row["question"], gold)])


def babi(root, model, dev):
    split = "train" if dev else "test"
    with tarfile.open(DATA / "babi.tar.gz") as archive:
        for name in ("qa2_two", "qa3_three"):
            member = f"tasks_1-20_v1-2/en/{name}-supporting-facts_{split}.txt"
            stories = archive.extractfile(member).read().decode().strip().split("\n1 ")
            for s, story in enumerate(stories):
                now = NOW
                labels = {}
                with MemoryStore(root / f"{name}-{s}.db", embedder=model, reranker=None,
                                 weights=Weights(), clock=lambda: now) as store:
                    # Each question sees only its own story's preceding assertions.
                    for line in (("1 " if s else "") + story).splitlines():
                        number, value = line.split(" ", 1)
                        now += 1
                        if "\t" in value:
                            question, _, supports = value.split("\t")
                            yield from evaluate(store, labels, [(name, question.strip(), set(supports.split()))])
                        else:
                            m = store.remember(value, kind="episode", key=f"event/{number}", scope="bench")
                            labels[m.id] = number


def locomo(root, model, dev):
    data = json.loads((DATA / "locomo10.json").read_text())
    for ci in (range(5) if dev else range(5, 10)):
        item = data[ci]
        units, end = units_for_conv(item["conversation"])
        labels = {}
        now = NOW
        with MemoryStore(root / f"{ci}.db", embedder=model, reranker=None,
                         weights=Weights(), clock=lambda: now) as store:
            for turn, content, now in sorted(units, key=lambda u: u[2]):
                m = store.remember(content, kind="episode", scope="bench",
                                   meta={"session_id": turn.split(":")[0]})
                labels.setdefault(m.id, turn)
            now = end
            questions = []
            for qa in item["qa"]:
                category = CAT_NAMES.get(int(qa["category"]))
                gold = parse_evidence(qa.get("evidence") or [])
                if category and gold:
                    questions.append((category, qa["question"], gold))
            yield from evaluate(store, labels, questions)


def summarize(rows):
    summary = dict(n=len(rows), hybrid=sum(r["hybrid"] for r in rows),
                   changed=sum(r["changed"] for r in rows), operators=Counter(r["operator"] for r in rows))
    for field in ("any", "all"):
        counts = {key: sum(r[key][field] for r in rows) for key in ("base", "fill", "join")}
        counts["wins"] = sum(r["join"][field] and not r["base"][field] for r in rows)
        counts["losses"] = sum(r["base"][field] and not r["join"][field] for r in rows)
        summary[field] = counts
    summary["fraction"] = {key: round(statistics.mean(r[key]["fraction"] for r in rows), 4)
                           for key in ("base", "fill", "join")}
    for field in ("base_ms", "join_ms", "build_ms", "documents"):
        values = sorted(r[field] for r in rows)
        summary[field] = dict(p50=round(statistics.median(values), 3),
                              p95=round(values[math.ceil(len(values) * .95) - 1], 3))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=("hotpot", "musique", "babi", "locomo"))
    parser.add_argument("--hybrid", action="store_true")
    parser.add_argument("--dev", action="store_true")
    args = parser.parse_args()
    devices = [line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]]
    if devices != ["lo"] or os.getenv("HF_HUB_OFFLINE") != "1" or os.getenv("OPENBLAS_NUM_THREADS") != "1":
        parser.error("run in unshare -Urn env HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1")
    if args.dev and args.dataset in {"hotpot", "musique"}:
        parser.error("document datasets are reserved for evaluation")
    model = None
    if args.hybrid:
        model = FastEmbedEmbedder(specific_model_path=str(MODELS / "bge-small"), query_prefix=PREFIX)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        if args.dataset == "hotpot":
            rows = list(hotpot(root, model))
        elif args.dataset == "musique":
            rows = list(musique(root, model))
        elif args.dataset == "babi":
            rows = list(babi(root, model, args.dev))
        else:
            rows = list(locomo(root, model, args.dev))
    if model and not any(r["hybrid"] for r in rows):
        raise RuntimeError("no hybrid queries")
    results = {g: summarize([r for r in rows if r["group"] == g]) for g in sorted({r["group"] for r in rows})}
    results["total"] = summarize(rows)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
