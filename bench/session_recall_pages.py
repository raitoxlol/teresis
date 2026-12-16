"""Measure additional evidence a caller can reach by following recall cursors.

Run python -m bench.session_recall_pages --data locomo10.json with PYTHONPATH=src.
Keep the one-call benchmark in session_recall.py independent of this experiment.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics
import tempfile
from pathlib import Path

from teresis import MemoryStore
from teresis.mcp import Server

from .session_recall import CORPUS, populate


def evidence(path):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != CORPUS:
        raise ValueError("unexpected LoCoMo input digest")
    for history, item in enumerate(json.loads(raw)):
        with tempfile.TemporaryDirectory() as d, MemoryStore(Path(d) / "memory.db", embedder=None,
                                                             reranker=None) as store:
            ids, bodies = populate(store, item["conversation"])
            server = Server(store, default_scope=["global"])
            for index, qa in enumerate(item["qa"]):
                gold = {p.strip() for label in qa.get("evidence", []) for p in re.split("[;,]", label) if p.strip()}
                if qa["category"] != 1 or not gold:
                    continue
                args = dict(op="recall", query=qa["question"], limit=10, budget_tokens=1200)
                pages, seen = [], set()
                for _ in range(8):
                    text, data = server.call_tool("memory_sessions", args)
                    assert data["status"] != "changed" and len(text) <= 4800 and len(data["sessions"]) <= 10
                    page = dict(ids=[], full=[], chars=len(text))
                    for hit in data["sessions"]:
                        assert hit["ref"] in text and hit["snippet"] in text
                        turn = ids[hit["ref"]]
                        assert turn not in seen
                        seen.add(turn)
                        page["ids"].append(turn)
                        if hit["snippet"] == bodies[turn]:
                            page["full"].append(turn)
                    pages.append(page)
                    if not data.get("next_cursor"):
                        break
                    args["cursor"] = data["next_cursor"]
                yield dict(history=history, q=index, gold=sorted(gold), pages=pages)


def summarize(rows, count):
    def complete(row, field):
        return set(row["gold"]) <= {turn for page in row["pages"][:count] for turn in page[field]}

    return dict(questions=len(rows), all_sources=sum(complete(r, "ids") for r in rows),
                full_quotes=sum(complete(r, "full") for r in rows),
                median_chars=statistics.median(sum(p["chars"] for p in r["pages"][:count]) for r in rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--out", type=Path, help="optional per-question source IDs and quote lengths")
    options = parser.parse_args()
    rows = list(evidence(options.data))
    print(json.dumps({n: summarize(rows, n) for n in (1, 2, 4, 8)}, indent=2))
    if options.out:
        with options.out.open("x") as f:
            json.dump(rows, f)
