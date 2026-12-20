"""Compare conversation policies on identical, byte-bounded windows."""
import argparse
from collections import Counter
import gzip
import json
from pathlib import Path
import re

from bench.coverage_study import grade, excerpts
from .data import EXPECTED, RECALL, batches, journal

LIMITS = ((10, 4096), (5, 4096), (3, 960))
NAMES = {"original": "Usual search", "complete": "Swap clipped notes for whole notes",
         "speaker": "Speaker first", "pair": "Follow replies", "both": "Follow replies with speaker first"}


def speaker(query):
    for word in re.findall("[A-Za-z0-9_]+", query):
        if word.lower() in {"i", "me", "mine", "my", "we", "our", "ours", "us"}:
            return "user"
        if word.lower() in {"you", "your", "yours"}:
            return "assistant"
    return ""


def compare(pool, roles, groups, query):
    # Keep insertion order as the tiebreaker. A neighbor is never allowed
    # to propagate its own borrowed score to another turn.
    joined = dict(pool)
    for i, score in pool:
        if roles[i] not in {"user", "assistant"}:
            continue
        j = i + (1 if roles[i] == "user" else -1)
        if 0 <= j < len(roles) and groups[i] == groups[j] and roles[j] == (
                "assistant" if roles[i] == "user" else "user"):
            joined[j] = joined.get(j, 0) + score / 2
    target = speaker(query)
    for name, scores in (("original", dict(pool)), ("pair", joined)):
        order = sorted(scores, key=scores.get, reverse=True)
        yield name, order
        yield ("speaker" if name == "original" else "both"), sorted(order, key=lambda i: bool(target) and roles[i] != target)


def run(root, name):
    from _coverage_focus import Selector

    for texts, roles, groups, tasks in batches(root, name):
        docs = [s.encode() for s in texts]
        selector = Selector(texts)
        with journal(texts, groups) as db:
            for q, _, _ in tasks:
                if not q.support and not q.absent:
                    raise ValueError("missing support")
                pool = [(h.id-1, h.score) for h in db.recall(q.query, k=50)]
                orders = dict(compare(pool, roles, groups, q.query))
                for k, budget in (((8, 4096),) if name in RECALL else LIMITS):
                    methods = {}
                    for method, order in orders.items():
                        wins = excerpts(selector, docs, q.query, order[:k], budget=budget)
                        methods[method] = grade(q, docs, groups, wins, k, budget)
                    for option in (False, True):
                        native = db.passages(q.query, k=k, budget=budget, prefer_complete=option)
                        wins = [(h.id-1, h.offset, len(h.text.encode())) for h in native]
                        if not option and methods["original"]["windows"] != wins:
                            raise ValueError("reference mismatch")
                        if option:
                            methods["complete"] = grade(q, docs, groups, wins, k, budget)
                    for result in methods.values():
                        if not q.absent:
                            result["whole_hit"] = any(i in q.support and size == len(docs[i])
                                                      for i, _, size in result["windows"])
                    yield dict(id=q.qid, kind=q.kind, absent=q.absent, k=k, budget=budget,
                               support=sorted(q.support), methods=methods)


def report(path):
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt") as f:
        data = list(map(json.loads, f))
    for k, budget in sorted({(r["k"], r["budget"]) for r in data}):
        rows = [r for r in data if not r["absent"] and (r["k"], r["budget"]) == (k, budget)]
        if len({r["id"] for r in rows}) != len(rows):
            raise ValueError("duplicate ID")
        print(f"Up to {k} excerpts in {budget} bytes, {len(rows)} answerable questions")
        for method in rows[0]["methods"]:
            def metric(key):
                pairs = Counter((r["methods"]["original"][key], r["methods"][method][key]) for r in rows)
                label = {"any": "any source", "all": "all sources", "intact": "all in full",
                         "hit": "answer words in session", "strict": "answer words in source",
                         "whole_hit": "any source in full"}[key]
                return f"{label} {pairs[1,1]+pairs[0,1]} (+{pairs[0,1]}/-{pairs[1,0]})"
            stats = [metric(key) for key in ("any", "all", "intact", "hit", "strict", "whole_hit")
                     if key in rows[0]["methods"][method]]
            ranks = [next((i for i, (doc, _, _) in enumerate(r["methods"][method]["windows"], 1)
                           if doc in r["support"]), 0) for r in rows]
            print(NAMES[method], *stats, "rank one", ranks.count(1), "mean reciprocal rank", round(sum(1/i for i in ranks if i)/len(ranks), 4))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("name", choices=["report", *RECALL, "lme", "lme-m"])
    cli.add_argument("path", type=Path)
    args = cli.parse_args()
    if args.name == "report":
        report(args.path)
    else:
        seen = set()
        for row in run(args.path, args.name):
            key = row["id"], row["k"], row["budget"]
            if key in seen:
                raise ValueError("duplicate question")
            seen.add(key)
            print(json.dumps(row, separators=(",", ":")), flush=True)
        if len(seen) != EXPECTED[args.name] * (1 if args.name in RECALL else len(LIMITS)):
            raise ValueError("incomplete evaluation")
