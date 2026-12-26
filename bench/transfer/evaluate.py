"""Replay the fixed windows, then evaluate two independent sets on native journals."""
from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path
import resource
import sys
import tarfile

from bench.cases import evaluate as cases, report as observations
from bench.cases.experience import quote, reference
from bench.coverage_study import Question
from bench.reasoning.answers import mark, windows
from bench.reasoning.data import journal
from bench.relations import evaluate as old, report as audit
from .learn import checked, fit

COUNTS = cases.COUNTS | dict(quac=7354, qasper=1005)
UNKNOWN = cases.UNKNOWN | dict(quac=1486, qasper=60)


def quac(folder):
    marker = "CANNOTANSWER"
    data = json.loads(checked(folder, "quac.json").read_bytes())["data"]
    if len(data) != 1000:
        raise ValueError("incomplete sections")
    for article in data:
        section, = article["paragraphs"]
        context = section["context"].rstrip()
        if not context.endswith(marker):
            raise ValueError("missing annotation delimiter")
        tasks = []
        for r in section["qas"]:
            orig = r["orig_answer"]["text"]
            labels = [a["text"] for a in r["answers"]]
            absent = orig == marker
            if absent != (2*labels.count(marker) >= len(labels)):
                raise ValueError("ambiguous unknown")
            refs = [] if absent else [s for s in [orig, *labels] if s and s != marker]
            tasks.append((r["question"], absent, refs))
        yield [context.removesuffix(marker).rstrip()], tasks


def qasper(folder):
    with tarfile.open(checked(folder, "qasper.tgz")) as archive:
        with archive.extractfile("qasper-dev-v0.3.json") as f:
            papers = json.load(f)
    if len(papers) != 281:
        raise ValueError("incomplete papers")
    for paper in papers.values():
        texts = [paper["abstract"]]
        for block in paper["full_text"]:
            texts.extend(p for p in block["paragraphs"] if p.strip())
        tasks = []
        for q in paper["qas"]:
            refs = []
            for answer in q["answers"]:
                item = answer["answer"]
                if item["unanswerable"]:
                    continue
                if item["yes_no"] is not None:
                    refs.append("yes" if item["yes_no"] else "no")
                else:
                    refs.append(item["free_form_answer"] or " ".join(item["extractive_spans"]))
            if not q["answers"] or any(not r for r in refs):
                raise ValueError("empty paper reference")
            tasks.append((q["question"], not refs, refs))
        yield texts, tasks


def questions(root, name):
    if name in old.COUNTS:
        folder = "relations" if name in ("molweni", "friends") else "reason"
        yield from old.examples(root/folder, name)
    elif name in cases.COUNTS:
        yield from cases.articles(root/"cases", name)
    else:
        loader = {"quac": quac, "qasper": qasper}[name]
        i = 0
        for texts, tasks in loader(root/"transfer"):
            docs = [s.encode() for s in texts]
            with journal(texts, [0]*len(texts)) as db:
                for query, absent, refs in tasks:
                    q = Question(str(i), "passage", query, set(), set(), absent=absent)
                    i += 1
                    hits = db.conversation(query, k=old.K, budget=old.BUDGET)
                    saved = windows(hits, docs, old.K, old.BUDGET)
                    yield q, "", refs, {"pair": (hits, saved, None, None)}


def grade(model, q, hits, refs):
    vote, ns = quote(model, q.query, hits)
    proposal = mark(vote["value"] or None, refs, q.absent)
    reason = ("no quote" if not vote["value"] else "tie" if vote["tie"] else
              "" if vote["accepted"] else "low support")
    span = [[vote["id"]-1, vote["offset"], vote["length"]]] if vote["value"] else []
    return dict(ns=ns, answer=proposal if vote["accepted"] else "abstain", proposal=proposal, reason=reason,
                evidence=span, points=vote["points"], runner_up=vote["runner_up"], tie=vote["tie"])


def run(root, name, model, book, grammar):
    seen = set()
    previous = observations.read(observations.DEFAULTS, name) if name in cases.COUNTS else None
    missing = 0
    for i, (q, day, refs, choices) in enumerate(questions(root, name)):
        if q.qid in seen:
            raise ValueError("duplicate question")
        seen.add(q.qid)
        missing += int(q.absent)
        row = dict(index=i, absent=q.absent, support=sorted(q.support), methods={})
        for j, (mode, parts) in enumerate(choices.items()):
            if (i+j) % 2:
                result = grade(model, q, parts[0], refs)
            peers = old.compare(q, day, refs, parts, (i+j) % 4, grammar)
            peers["examples"] = cases.grade(book, q, parts[0], refs)
            if (i+j) % 2 == 0:
                result = grade(model, q, parts[0], refs)
            row["methods"][mode] = dict(**peers, ranked=result)
        if previous is not None:
            # Original records supply windows and old results. Never duplicate
            # them or silently align by length alone.
            extra = {m: v.pop("ranked") for m, v in row["methods"].items()}
            audit.compare([previous[i]], [row])
            yield dict(index=i, methods=extra)
        else:
            yield row
    if len(seen) != COUNTS[name] or missing != UNKNOWN[name]:
        raise ValueError("incomplete questions")


def evaluate(root, dictionary, output):
    import _relations

    output.mkdir(parents=True, exist_ok=False)
    model, info = fit(root, progress=True)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    info["build_peak_bytes"] = peak if sys.platform == "darwin" else peak*1024
    (output/"index.json").write_text(json.dumps(info, indent=2)+"\n")
    book, _ = reference(root/"relations")
    grammar = dict(plain=_relations.Grammar(""), dictionary=_relations.Grammar(str(dictionary)))
    for name in COUNTS:
        with gzip.open(output/(name+".jsonl.gz"), "xt", encoding="utf-8") as f:
            for row in run(root, name, model, book, grammar):
                print(json.dumps(row, separators=(",", ":")), file=f)
        print(name, COUNTS[name], flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("inputs", type=Path)
    cli.add_argument("dictionary", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    evaluate(args.inputs, args.dictionary, args.output)
