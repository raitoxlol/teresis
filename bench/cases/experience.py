"""The only source of worked examples. No evaluation rows enter the case book."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from time import perf_counter_ns

from bench.reasoning.answers import mark
from bench.relations import development


def reference(root):
    from _cases import Book

    start = perf_counter_ns()
    book = Book()
    count = 0
    for article in development.load(root / "train-v1.1.json")["data"]:
        if int(hashlib.sha256(article["title"].encode()).hexdigest(), 16) % 10 == 0:
            continue
        for para in article["paragraphs"]:
            text = para["context"]
            for q in para["qas"]:
                answer, = q["answers"]
                pos, value = answer["answer_start"], answer["text"]
                if not value or not text.startswith(value, pos):
                    raise ValueError("wrong answer span")
                offset = len(text[:pos].encode())
                book.note(q["question"], text, offset, offset+len(value.encode()))
                count += 1
    if count != 78116:
        raise ValueError("incomplete worked examples")
    return book, dict(available=count, indexed=book.seal(), bytes=book.bytes(), ns=perf_counter_ns()-start)


def quote(book, q, hits):
    excerpts = [(h.id, h.text, h.offset, h.source_bytes) for h in hits]
    begin = perf_counter_ns()
    out = book.quote(q, excerpts)
    elapsed = perf_counter_ns()-begin
    if out["value"]:
        h, = [h for h in hits if h.id == out["id"]]
        start = out["offset"]-h.offset
        n = out["length"]
        if start < 0 or n != len(out["value"].encode()) or h.text.encode()[start:start+n].decode() != out["value"]:
            raise ValueError("fabricated quote")
    elif out["id"] or out["length"] or out["offset"]:
        raise ValueError("citation without a quote")
    return out, elapsed


def check(stream, book):
    counts = {k: Counter() for k in ("top", "stable", "stable_majority", "all")}
    for q, refs, absent, hits in stream:
        x, _ = quote(book, q, hits)
        grade = mark(x["value"] or None, refs, absent)
        if grade == "abstain":
            continue
        stable = x["accepted"]
        for method, selected in dict(top=True, stable=stable, stable_majority=stable and 2*x["anchors"] > x["terms"],
                                     all=stable and x["anchors"] == x["terms"]).items():
            if selected:
                counts[method]["unknown" if absent else "right" if grade != "wrong" else "wrong"] += 1
    return counts


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("inputs", type=Path)
    args = cli.parse_args()
    cases, info = reference(args.inputs)
    print(json.dumps(info), flush=True)
    for data in development.conversations, development.training:
        print(data.__name__, json.dumps(check(data(args.inputs), cases)), flush=True)
