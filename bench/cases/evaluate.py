"""One sealed book, all existing comparisons, then independent articles and dialogue."""
import argparse
from collections import defaultdict
import gzip
import hashlib
import json
from pathlib import Path
import zipfile

from bench.coverage_study import Question
from bench.reasoning.answers import mark, windows
from bench.reasoning.data import journal
from bench.relations import evaluate as prior, report as audit
from .experience import quote, reference

CHECKS = {name: digest for digest, name in
          (line.split() for line in Path(__file__).with_name("checksums.txt").read_text().splitlines())}
DOMAINS = ("cooking", "travel", "movies")
COUNTS = prior.COUNTS | dict(quoref=2418, cooking=1797, travel=1713, movies=1884)
UNKNOWN = prior.NEGATIVES | dict(quoref=0, cooking=534, travel=391, movies=554)
EMPTY = {"cooking": 2, "movies": 1}
REFUSAL = "Sorry. I cannot find the answer based on the context."


def articles(folder, name):
    filename = "quoref.zip" if name == "quoref" else name+".json"
    path = folder / filename
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != CHECKS[filename]:
            raise ValueError("unexpected test file")
    groups = defaultdict(list)
    if name == "quoref":
        with zipfile.ZipFile(path) as archive:
            data = json.loads(archive.read("quoref-train-dev-v0.1/quoref-dev-v0.1.json"))
        for article in data["data"]:
            for paragraph in article["paragraphs"]:
                for query in paragraph["qas"]:
                    answer = " ".join(a["text"] for a in query["answers"])
                    groups[paragraph["context"]].append((query["question"], [answer] if answer else [], False))
    else:
        for row in json.loads(path.read_bytes()):
            context, = row["ctxs"]
            message = row["messages"][-1]
            if message["role"] != "user":
                raise ValueError("missing user question")
            absent = bool(row["answers"]) and all(a == REFUSAL for a in row["answers"])
            refs = [s for s in row["answers"] if s.strip() and s != REFUSAL]
            groups[context["text"]].append((message["content"], refs, absent))
    i = empty = 0
    for text, tasks in groups.items():
        docs = [text.encode()]
        with journal([text], [0]) as db:
            for query, refs, absent in tasks:
                empty += not refs and not absent
                q = Question(str(i), "passage", query, {0}, {0}, absent=absent)
                i += 1
                hits = db.conversation(query, k=prior.K, budget=prior.BUDGET)
                saved = windows(hits, docs, prior.K, prior.BUDGET)
                yield q, "", refs, {"pair": (hits, saved, None, None)}
    if empty != EMPTY.get(name, 0):
        raise ValueError("unexpected number of empty annotations")


def grade(book, question, hits, refs):
    vote, elapsed = quote(book, question.query, hits)
    answer = vote["value"] or None
    proposal = mark(answer, refs, question.absent)
    reason = ("no quote" if not answer else "tie" if vote["tie"] else
              "" if vote["accepted"] else "unstable")
    evidence = [[vote["id"]-1, vote["offset"], vote["length"]]] if answer else []
    return dict(answer=proposal if vote["accepted"] else "abstain", proposal=proposal, reason=reason,
                evidence=evidence, stable=vote["stable"], terms=vote["terms"], anchors=vote["anchors"], ns=elapsed)


def run(root, name, book, grammar):
    if name in prior.COUNTS:
        directory = "relations" if name in ("molweni", "friends") else "reason"
        questions = prior.examples(root/directory, name)
    else:
        questions = articles(root/"cases", name)
    seen = set()
    for index, (q, day, refs, choices) in enumerate(questions):
        if q.qid in seen:
            raise ValueError("repeated question")
        seen.add(q.qid)
        results = {}
        for j, (mode, data) in enumerate(choices.items()):
            # Alternate before/after the rotating group of prior readers.
            if (index+j) % 2:
                record = grade(book, q, data[0], refs)
            peers = prior.compare(q, day, refs, data, (index+j) % 4, grammar)
            if not (index+j) % 2:
                record = grade(book, q, data[0], refs)
            results[mode] = dict(**peers, examples=record)
        yield dict(index=index, absent=q.absent, support=sorted(q.support), methods=results)


def checked(rows, name):
    audit.validate(rows, name, counts=COUNTS, negatives=UNKNOWN)
    if name in prior.COUNTS:
        # Compare every original grade, citation and input window before
        # saving the new result. Timings alone can differ from the first run.
        original = audit.load(audit.DEFAULTS, name)
        def peers(row):
            return dict(row, methods={m: {k: v for k, v in r.items() if k != "examples"}
                                      for m, r in row["methods"].items()})
        audit.compare(original, map(peers, rows))


def evaluate(root, dictionary, output):
    import _relations

    output.mkdir(parents=True, exist_ok=False)
    grammar = dict(plain=_relations.Grammar(""), dictionary=_relations.Grammar(str(dictionary)))
    book, info = reference(root/"relations")
    (output/"index.json").write_text(json.dumps(info, indent=2)+"\n")
    for name in COUNTS:
        rows = list(run(root, name, book, grammar))
        checked(rows, name)
        with gzip.open(output/(name+".jsonl.gz"), "xt", encoding="utf-8") as f:
            for row in rows:
                print(json.dumps(row, separators=(",", ":")), file=f)
        print(name, len(rows), flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("inputs", type=Path)
    cli.add_argument("dictionary", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    evaluate(args.inputs, args.dictionary, args.output)
