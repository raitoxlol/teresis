"""Measure past-session evidence on LoCoMo and search latency on busy projects.

Use PYTHONPATH=src (or point it at an older checkout). All messages go through
sessions.record and all scored hits are refs delivered by the MCP tool.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics
import tempfile
import time
from pathlib import Path

from teresis import MemoryStore, sessions
from teresis.mcp import Server

CORPUS = "79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4"


def populate(store, conversation):
    ids, bodies = {}, {}
    for key, turns in conversation.items():
        if not re.fullmatch(r"session_\d+", key):
            continue
        messages = []
        for turn in turns:
            body = turn.get("text", "").strip()
            caption = (turn.get("blip_caption") or "").strip()
            if caption:
                body += f" [shared image: {caption}]"
            speaker = turn["speaker"]
            role = "user" if speaker == conversation["speaker_a"] else "assistant"
            ids[f"session://codex/{key}#{len(messages)}"] = turn["dia_id"]
            message = f"{speaker}: {body}"
            messages.append({"role": role, "text": message})
            bodies[turn["dia_id"]] = " ".join(message.split())
        sessions.record(store, harness="codex", session_id=key, path="", messages=messages)
    return ids, bodies


def measure(srv, op, query, limit=10, **kw):
    start = time.perf_counter()
    text, data = srv.call_tool("memory_sessions", {"op": op, "limit": limit, "query": query, **kw})
    elapsed = (time.perf_counter() - start) * 1000
    hits = data["sessions"]
    assert len(hits) <= limit and all(hit["ref"] in text for hit in hits)
    return hits, elapsed, text


def evidence(data, ops, split):
    raw = data.read_bytes()
    if hashlib.sha256(raw).hexdigest() != CORPUS:
        raise ValueError("unexpected LoCoMo input digest")
    rows = []
    for index, item in enumerate(json.loads(raw)):
        if split != "all" and (index < 2) != (split == "dev"):
            continue
        with tempfile.TemporaryDirectory() as d, MemoryStore(Path(d) / "memory.db", embedder=None,
                                                             reranker=None) as store:
            ids, bodies = populate(store, item["conversation"])
            srv = Server(store, default_scope=["global"])
            for qi, qa in enumerate(item["qa"]):
                gold = {p.strip() for label in qa.get("evidence", []) for p in re.split("[;,]", label) if p.strip()}
                if qa["category"] not in (1, 2, 3, 4) or not gold:
                    continue
                row = {"history": index, "q": qi, "category": qa["category"], "gold": sorted(gold)}
                for op in arms(ops):
                    if op == "matched":
                        budget = row["search"]["chars"] // 4
                        hits, elapsed, text = measure(srv, "recall", qa["question"], budget_tokens=budget)
                        assert len(text) <= row["search"]["chars"]
                    else:
                        hits, elapsed, text = measure(srv, op, qa["question"])
                    ranked = [ids[h["ref"]] for h in hits]
                    complete = [tid for tid, h in zip(ranked, hits) if bodies[tid] == h["snippet"]]
                    assert len(set(ranked)) == len(ranked)
                    row[op] = dict(ids=ranked, complete=complete, ms=round(elapsed, 4), chars=len(text))
                rows.append(row)
    return rows


def arms(ops):
    return ["search", "recall", "matched"] if set(ops) == {"search", "recall"} else ops


def summarize(rows, op):
    return dict(questions=len(rows),
                all10=sum(set(r["gold"]) <= set(r[op]["ids"]) for r in rows),
                full_quotes=sum(set(r["gold"]) <= set(r[op]["complete"]) for r in rows),
                any5=sum(bool(set(r["gold"]) & set(r[op]["ids"][:5])) for r in rows),
                median_chars=statistics.median(r[op]["chars"] for r in rows),
                median_ms=statistics.median(r[op]["ms"] for r in rows))


def scale(ops):
    with tempfile.TemporaryDirectory() as d, MemoryStore(Path(d) / "memory.db", embedder=None,
                                                         reranker=None) as store:
        for i in range(200):
            messages = [{"role": "user", "at": 100*i+j,
                         "text": f"Project launch {i} test {j} memory import workflow. " + "System output" * 40}
                        for j in range(100)]
            sessions.record(store, harness="codex", session_id=str(i), project="/work/b",
                            path="", messages=messages)
        srv = Server(store, default_scope=["global"])
        result = {}
        for op in ops:
            times, digest = [], hashlib.sha256()
            for i in range(11):
                for query in ("launch", "test workflow project", "launch memory missing"):
                    _, ms, text = measure(srv, op, query, 8)
                    if i:
                        times.append(ms)
                        digest.update(text.encode())
            result[op] = dict(median_ms=round(statistics.median(times), 2), p95_ms=round(sorted(times)[28], 2),
                              sha256=digest.hexdigest())
        return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, help="locomo10.json")
    p.add_argument("--split", choices=("dev", "confirm", "all"), default="all")
    p.add_argument("--op", nargs="+", choices=("search", "recall"), default=["search", "recall"])
    p.add_argument("--scale", action="store_true")
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    if not args.scale and not args.data:
        p.error("pass --data or --scale")
    result = {}
    if args.data:
        rows = evidence(args.data, args.op, args.split)
        result["evidence"] = {op: summarize(rows, op) for op in arms(args.op)}
        result["multi_hop"] = {op: summarize([r for r in rows if r["category"] == 1], op) for op in arms(args.op)}
    if args.scale:
        result["scale"] = scale(args.op)
    print(json.dumps(result, indent=2))
    if args.out:
        if args.data:
            result["rows"] = rows
        with args.out.open("x") as f:
            json.dump(result, f)


if __name__ == "__main__":
    main()
