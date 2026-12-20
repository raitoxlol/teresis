"""Post hoc only. What fraction of questions even had a passing candidate?"""
import argparse
from collections import Counter
import json
from pathlib import Path

from bench.reasoning.answers import comparable, mark, words
from bench.relations.evaluate import examples
from bench.relations import report as prior
from .report import DEFAULTS, index, read


def possible(values, refs):
    # Same predicates as mark(). Avoid trying all date formats on every
    # phrase when no reference can be compared as a number or a date.
    exact = {tokens for ref in refs if (tokens := words(ref))}
    alternate = {key for ref in refs if (key := comparable(ref))}
    for value in values:
        if words(value) in exact or alternate and comparable(value) in alternate:
            if mark(value, refs, False) not in prior.RIGHT:
                raise ValueError("grade mismatch")
            return True
    return False


def inspect(q, hits, refs, saved):
    from _eligible import spans

    coordinates = spans(q.query, [(p.id, p.text, p.offset, p.source_bytes) for p in hits])
    by_id = {p.id: (p.offset, p.text.encode()) for p in hits}

    def text(i, offset, n):
        base, raw = by_id[i]
        if n <= 0 or offset < base or offset-base+n > len(raw):
            raise ValueError("ineligible coordinates")
        return raw[offset-base:offset-base+n].decode()

    choice = None
    if saved["evidence"]:
        (i, a, n), = saved["evidence"]
        if (i+1, a, n) not in coordinates:
            raise ValueError("impossible proposal")
        choice = text(i+1, a, n)
    if mark(choice, refs, q.absent) != saved["proposal"]:
        raise ValueError("cannot reproduce proposal grade")
    if q.absent:
        return "unknown"
    if saved["answer"] in prior.RIGHT:
        return "answered"
    if saved["proposal"] in prior.RIGHT:
        return "declined"
    values = {text(*loc) for loc in coordinates}
    return "missed" if possible(values, refs) else "unavailable"


def evaluate(root, saved):
    _, table = index(saved)
    for name in ("lme", "lme-m"):
        rows = read(saved, name, table)
        totals, full = Counter(), Counter()
        for row, (q, _, refs, modes) in zip(rows, examples(root/"reason", name), strict=True):
            original = row["methods"]["pair"]
            hits, windows, _, intact = modes["pair"]
            if q.absent != row["absent"] or windows != original["windows"] or intact != original["intact"]:
                raise ValueError("different excerpts")
            result = inspect(q, hits, refs, original["ranked"])
            totals[result] += 1
            if intact:
                full[result] += 1
        yield name, dict(all=totals, complete=full)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("inputs", type=Path)
    cli.add_argument("results", type=Path, nargs="?", default=DEFAULTS)
    args = cli.parse_args()
    print(json.dumps(dict(evaluate(args.inputs, args.results)), indent=2, sort_keys=True))
