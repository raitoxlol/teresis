"""Check the three native answer runs and grade the two other frozen search choices."""
import argparse
import json
from pathlib import Path
from types import SimpleNamespace

from .answers import grade, read_answer, windows
from .audit import load, validate_evidence, validate_questions
from .data import histories
from .retrieval import LIMITS


def restore(saved, docs, k, budget):
    # The journal assigned IDs in import order, starting at one. Keep the
    # original offset and full size so a clipped sentence stays clipped.
    hits = []
    for i, offset, size in saved:
        if not 0 <= i < len(docs) or offset < 0 or size < 1 or offset + size > len(docs[i]):
            raise ValueError("invalid stored excerpt")
        text = docs[i][offset:offset + size].decode("utf-8")
        hits.append(SimpleNamespace(id=i+1, text=text, offset=offset, source_bytes=len(docs[i])))
    if windows(hits, docs, k, budget) != saved:
        raise ValueError("excerpt changed during replay")
    return hits


def run(name, inputs, results):
    answers = load(results, "answers/" + name)
    retrieval = load(results, "retrieval/" + name)
    validate_questions("answers/" + name, answers)
    validate_questions("retrieval/" + name, retrieval)
    validate_evidence(name, answers, retrieval)
    rows = iter(zip(answers, retrieval, strict=True))
    for texts, _, _, tasks in histories(inputs, name):
        docs = [text.encode() for text in texts]
        (q, today, refs), = tasks
        for k, budget in LIMITS:
            a, r = next(rows)
            if (a["id"], a["absent"], a["k"], a["budget"]) != (q.qid, q.absent, k, budget):
                raise ValueError("replay question mismatch")
            extra = {}
            for mode, selected in r["methods"].items():
                saved = selected["windows"]
                hits = restore(saved, docs, k, budget)
                result = grade(read_answer(hits, q.query, today), q, refs)
                result["size"] = sum(length for _, _, length in saved)
                if (k, budget) == LIMITS[0]:
                    result["spans"] = grade(read_answer(hits, q.query, today, spans=True), q, refs)
                if mode in a["methods"]:
                    if result != {key: v for key, v in a["methods"][mode].items() if key != "us"}:
                        raise ValueError(f"{name} reader mismatch at {q.qid}, {mode}, {k}")
                else:
                    extra[mode] = result
            yield dict(id=q.qid, absent=q.absent, k=k, budget=budget, methods=extra)
    if next(rows, None) is not None:
        raise ValueError("missing histories")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("name", choices=("lme", "lme-m"))
    cli.add_argument("inputs", type=Path)
    cli.add_argument("results", type=Path)
    args = cli.parse_args()
    for row in run(args.name, args.inputs, args.results):
        print(json.dumps(row, separators=(",", ":")))
