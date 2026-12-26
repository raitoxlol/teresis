"""Paired native answers. The input day, question and source text are the only reader inputs."""
import argparse
from collections import Counter
from datetime import datetime
import gzip
import json
import math
from pathlib import Path
import re
from time import perf_counter_ns
from types import SimpleNamespace
import unicodedata

from .data import EXPECTED, RECALL, batches, journal
from .retrieval import LIMITS, NAMES


def words(s):
    # Keep signs, units and currency in any script. Percent characters are
    # punctuation in Unicode, so preserve them separately from symbols.
    parts = re.findall(r"(\w+|[#%‰‱٪﹪％-]|(?<=\d)\.(?=\d))|(\S)", s.casefold())
    return tuple(token or ch for token, ch in parts if token or unicodedata.category(ch).startswith("S"))


def comparable(s):
    """Allow dates in another notation, and number words with identical units."""
    value = s.strip().casefold()
    parsed = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", value.replace(",", ""))
    for pattern in ("%Y-%m-%d", "%Y/%m/%d", "%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y"):
        try:
            return ("date", datetime.strptime(parsed, pattern).date().isoformat())
        except ValueError:
            pass
    for pattern in ("%Y-%m", "%B %Y", "%b %Y"):
        try:
            return ("month", datetime.strptime(parsed, pattern).strftime("%Y-%m"))
        except ValueError:
            pass
    names = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
             "fifteen sixteen seventeen eighteen nineteen twenty").split()
    parts = value.split()
    if len(parts) in {1, 2} and (parts[0].isdecimal() or parts[0] in names):
        n = int(parts[0]) if parts[0].isdecimal() else names.index(parts[0])
        unit = parts[1] if len(parts) == 2 else ""
        if unit in {"days", "weeks", "months", "years"}:
            unit = unit[:-1]
        return "number", n, unit
    return None


def mark(value, refs, absent):
    if value is None:
        return "abstain"
    if absent or not words(value):
        return "wrong"
    if any(words(value) == words(ref) for ref in refs):
        return "exact"
    equivalent = comparable(value)
    if equivalent and any(comparable(ref) == equivalent for ref in refs):
        return "equivalent"
    return "wrong"


def read_answer(passages, query, today, spans=False):
    from _readers import read

    windows = [(p.id, p.text, p.offset, p.source_bytes) for p in passages]
    result = read(query, today, windows, spans)
    evidence = [p for p in passages if p.id in result["citations"]]
    return SimpleNamespace(**result, evidence=evidence, passages=passages)


def grade(out, q, refs):
    # The copy control can return the reader's directly extracted field or
    # original calendar phrase. It never invents digits or computes a span.
    copy = None
    if out.operation in {"quantity", "value", "date", "month", "year"} and out.value:
        copy = out.operands[0]
    cited = [i-1 for i in out.citations]
    if out.value is None:
        if not out.reason or cited or out.operands:
            raise ValueError("invalid abstention")
    elif not cited or not out.operands or set(cited) - {p.id-1 for p in out.passages}:
        raise ValueError("answer without a returned source")
    if copy and not any(copy in hit.text for hit in out.evidence):
        raise ValueError("copy control requires a literal source span")
    return dict(answer=mark(out.value, refs, q.absent), copy=mark(copy, refs, q.absent),
                operation=out.operation, reason=out.reason, cited=cited, overlap=bool(set(cited) & q.support))


def windows(hits, docs, k, budget):
    wins = []
    for p in hits:
        i = p.id - 1
        raw = p.text.encode()
        if (not 0 <= i < len(docs) or p.source_bytes != len(docs[i]) or not raw or
                not docs[i].startswith(raw, p.offset)):
            raise ValueError("unfaithful excerpt")
        wins.append([i, p.offset, len(raw)])
    if len(wins) > k or len({i for i, _, _ in wins}) != len(wins) or sum(w[2] for w in wins) > budget:
        raise ValueError("invalid budget")
    return wins


def run(root, name, prior):
    seen = set()
    limits = ((8, 4096),) if name in RECALL else (LIMITS[:1] if name in {"drop", "coqa"} else LIMITS)
    for batch, (texts, _, groups, tasks) in enumerate(batches(root, name)):
        docs = [s.encode() for s in texts]
        with journal(texts, groups) as db:
            for pos, (q, today, refs) in enumerate(tasks):
                if q.qid in seen:
                    raise ValueError("duplicate query")
                seen.add(q.qid)
                for j, (k, budget) in enumerate(limits):
                    key = (q.qid, k, budget)
                    methods = {}
                    variants = ("original", "both", "pair")
                    offset = (batch+pos+j) % len(variants)
                    for mode in variants[offset:] + variants[:offset]:
                        preview = db.passages if mode == "original" else db.conversation
                        options = {} if mode == "original" else {"speaker_first": mode == "both"}
                        started = perf_counter_ns()
                        passages = preview(q.query, k=k, budget=budget, **options)
                        us = (perf_counter_ns()-started)//1000
                        wins = windows(passages, docs, k, budget)
                        if prior is not None and prior[key][mode]["windows"] != wins:
                            raise ValueError(f"native conversation mismatch at {name}, {batch}, {pos}, {k}, {mode}")
                        row = dict(us=us, size=sum(w[2] for w in wins))
                        if name not in RECALL:
                            row.update(grade(read_answer(passages, q.query, today), q, refs))
                            if j == 0:
                                row["spans"] = grade(read_answer(passages, q.query, today, spans=True), q, refs)
                        methods[mode] = row
                    yield dict(id=q.qid, absent=q.absent, k=k, budget=budget, methods=methods)
    if len(seen) != EXPECTED[name]:
        raise ValueError("incomplete comparison")


def read(path):
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt") as f:
        return list(map(json.loads, f))


def report(data):
    for k, budget in sorted({(r["k"], r["budget"]) for r in data}):
        rows = [r for r in data if (r["k"], r["budget"]) == (k, budget)]
        print(f"Up to {k} excerpts in {budget} bytes, {len(rows)} questions")
        for mode in ("original", "pair", "both", "complete", "speaker"):
            if mode not in rows[0]["methods"]:
                continue
            if "us" in rows[0]["methods"][mode]:
                times = sorted(r["methods"][mode]["us"] for r in rows)
                elapsed = [times[math.ceil(p*len(times))-1] for p in (.5, .95, .99)]
                print(NAMES[mode], "retrieval p50/p95/p99 in us", elapsed, "mean bytes",
                      round(sum(r["methods"][mode]["size"] for r in rows)/len(rows)))
            else:
                print(NAMES[mode], "using stored excerpts")
            if "answer" not in rows[0]["methods"][mode]:
                continue
            for reader in ("statement", "spans"):
                if reader == "spans" and "spans" not in rows[0]["methods"][mode]:
                    continue

                def result(row):
                    method = row["methods"][mode]
                    return method if reader == "statement" else method["spans"]

                pos = [result(r) for r in rows if not r["absent"]]
                neg = [result(r) for r in rows if r["absent"]]
                for metric in ("copy", "answer"):
                    hits = [r for r in pos if r[metric] in ("exact", "equivalent")]
                    counts = Counter(r[metric] for r in pos)
                    print("Statement reader" if reader == "statement" else "Value reader",
                          "copy only" if metric == "copy" else "with calculations",
                          "correct", len(hits), "including", counts["equivalent"], "equivalents",
                          "wrong", counts["wrong"], "declined", counts["abstain"],
                          "correct with a labeled source", sum(r["overlap"] for r in hits),
                          "false answers on unknowns", sum(r[metric] == "wrong" for r in neg), "/", len(neg))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("name", choices=["report", *EXPECTED])
    cli.add_argument("path", type=Path)
    cli.add_argument("--retrieval", type=Path)
    args = cli.parse_args()
    if args.name == "report":
        report(read(args.path))
    else:
        if args.name not in {"drop", "coqa"} and not args.retrieval:
            cli.error("pass the corresponding retrieval file for the prototype check")
        prior = {(r["id"], r["k"], r["budget"]): r["methods"] for r in read(args.retrieval)} if args.retrieval else None
        for row in run(args.path, args.name, prior):
            print(json.dumps(row, separators=(",", ":")), flush=True)
