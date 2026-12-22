"""Evidence retrieval on LoCoMo through the shipped AgentStore path.

    teresis agent-models                      # once; this script never downloads
    python bench/agent_recall.py PATH_TO_locomo10.json [--models DIR] [--conversations 0 1 ...]

Conversations 0-4 were used for tuning and 5-9 were held out, so they are reported apart.
Method and recorded numbers: bench/agent_recall.md
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import tempfile
import time
from pathlib import Path

import locomo as L  # also puts src/ on the path

GROUPS = (("conversations 0-4 (used for tuning)", range(0, 5)), ("conversations 5-9 (held out)", range(5, 10)))
ARMS = ("search k=5", "recall", "recall + reader")
BATCH = 128


def score(ranked: list[str], gold: set[str]) -> tuple[float, ...]:
    """any@5, all@5, all@10, nDCG@10 for one question."""
    top5, top10 = set(ranked[:5]), ranked[:10]
    dcg = sum(1 / math.log2(i + 2) for i, key in enumerate(top10) if key in gold)
    ideal = sum(1 / math.log2(i + 2) for i in range(min(10, len(gold))))
    return float(bool(top5 & gold)), float(gold <= top5), float(gold <= set(top10)), dcg / ideal


def run_conversation(item: dict, encoder, reader, results: dict, times: dict) -> None:
    from teresis.agent_store import AgentStore, Entry

    units, _ = L.units_for_conv(item["conversation"])
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "conversation.agent"
        with AgentStore(path, embedder=encoder, reader=reader) as read:
            for start in range(0, len(units), BATCH):
                read.write(f"w{start}", [Entry(key, text) for key, text, _ in units[start:start + BATCH]])
            with AgentStore(path, embedder=encoder) as plain:
                # AgentStore.search(vector=...) names no model, so a file written with an
                # embedder rejects it. This is the same engine search, with the name given.
                def search(q):
                    vector = encoder.embed_query([q])[0]
                    return plain._open().search(plain.branch, q, vector, 5, 0, True, encoder.name)

                arms = {
                    "search k=5": search,
                    "recall": lambda q: plain.recall(q, k=10),
                    "recall + reader": lambda q: read.recall(q, k=10),
                }
                for qa in item["qa"]:
                    gold = L.parse_evidence(qa.get("evidence") or [])
                    if int(qa["category"]) not in L.CAT_NAMES or not gold:
                        continue
                    for name, ask in arms.items():
                        start = time.perf_counter()
                        found = ask(qa["question"])
                        times[name].append((time.perf_counter() - start) * 1000)
                        results[name].append(score([record.key for record in found], gold))


def report(title: str, results: dict, times: dict) -> None:
    print(f"\n{title}: {len(results[ARMS[0]])} questions")
    print(f" {'':16}  any@5  all@5 all@10 nDCG@10   p50 ms   p95 ms")
    for name in ARMS:
        values = [100 * statistics.fmean(column) for column in zip(*results[name])]
        p95 = statistics.quantiles(times[name], n=20, method="inclusive")[-1]
        print(f" {name:16}", *(f"{value:6.2f}" for value in values),
              f" {statistics.median(times[name]):8.2f} {p95:8.2f}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("data", type=Path, help="locomo10.json")
    ap.add_argument("--models", help="folder with embed/ and reader/ (default: where 'teresis agent-models' saves)")
    ap.add_argument("--conversations", type=int, nargs="+", help="0-based indexes in the file (default: all)")
    args = ap.parse_args()

    try:
        from teresis import agent_models
    except ImportError as error:
        ap.error(f"the native extension is missing ({error}). Run: "
                 "TERESIS_BUILD_MMAP=1 python setup.py build_ext --inplace")
    try:
        encoder, reader = agent_models.load(args.models)
    except ValueError as error:
        ap.error(str(error))

    data = json.loads(args.data.read_text(encoding="utf-8"))
    chosen = sorted(set(args.conversations if args.conversations is not None else range(len(data))))
    known = [i for _, group in GROUPS for i in group if i < len(data)]
    if unknown := [i for i in chosen if i not in known]:
        ap.error(f"no such conversation: {unknown}. Choose from {known}")

    for title, group in GROUPS:
        picked = [i for i in chosen if i in group]
        if not picked:
            continue
        results, times = {name: [] for name in ARMS}, {name: [] for name in ARMS}
        for i in picked:
            run_conversation(data[i], encoder, reader, results, times)
            print(f"conversation {i} done", flush=True)
        report(f"{title}, ran {' '.join(map(str, picked))}", results, times)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
