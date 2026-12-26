"""One blind answer per question. Only excerpts, the question and its day reach C++."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
from time import perf_counter_ns
from types import SimpleNamespace

from bench.coverage_study import Question
from bench.reasoning.answers import grade, mark, windows
from bench.reasoning.audit import load, validate_evidence, validate_questions
from bench.reasoning.controls import restore
from bench.reasoning.data import EXPECTED, batches, journal
from bench.reasoning.retrieval import LIMITS

HERE = Path(__file__).resolve().parent
PRIOR = HERE.parent / "results" / "reasoning"
COUNTS = {name: EXPECTED[name] for name in ("lme", "lme-m", "coqa", "drop")} | dict(molweni=2871, friends=1201)
NEGATIVES = {"lme": 30, "lme-m": 30, "coqa": 13, "drop": 0, "molweni": 311, "friends": 0}
CHECKS = {name: checksum for checksum, name in
          (line.split() for line in (HERE/"checksums.txt").read_text().splitlines())}
K, BUDGET = LIMITS[0]


def dialogues(root, dataset):
    file = dataset + ".json"
    data = (root/file).read_bytes()
    if hashlib.sha256(data).hexdigest() != CHECKS[file]:
        raise ValueError("unexpected test file")
    contents = json.loads(data)["data"]
    if dataset == "molweni":
        stories = contents["dialogues"]
    else:
        stories = [paragraph for episode in contents for paragraph in episode["paragraphs"]]
    for story in stories:
        if dataset == "molweni":
            turns = [turn["speaker"] + ": " + turn["text"] for turn in story["edus"]]
        else:
            turns = [", ".join(turn["speakers"]) + ": " + turn["utterance"] for turn in story["utterances:"]]
        questions = []
        for row in story["qas"]:
            absent = row.get("is_impossible", False)
            field = "text" if dataset == "molweni" else "answer_text"
            refs = [answer[field] for answer in row["answers"]]
            if bool(refs) == absent:
                raise ValueError("inconsistent answer labels")
            q = Question(row["id"], "dialogue", row["question"], set(), set(), absent=absent)
            questions.append((q, "", refs))
        yield turns, [], [0] * len(turns), questions


def read_prior(dataset, folder):
    name = f"{folder}/{dataset}"
    data = load(PRIOR, name)
    validate_questions(name, data)
    return data


def primary(rows):
    return {r["id"]: r for r in rows if (r["k"], r["budget"]) == (K, BUDGET)}


def examples(root, dataset):
    """Restore the byte windows from the earlier experiment, or search a reopened journal."""
    if dataset in ("lme", "lme-m"):
        old, selection, extra = (read_prior(dataset, f) for f in ("answers", "retrieval", "controls"))
        validate_evidence(dataset, old, selection)
        validate_evidence(dataset, extra, selection)
        old, selection, extra = map(primary, (old, selection, extra))
        for texts, _, groups, tasks in batches(root, dataset):
            docs = [s.encode() for s in texts]
            (q, day, refs), = tasks
            earlier = old[q.qid]["methods"] | extra[q.qid]["methods"]
            choices = {}
            for mode, row in selection[q.qid]["methods"].items():
                hits = restore(row["windows"], docs, K, BUDGET)
                for p in hits:
                    p.key = f"{groups[p.id-1]}/{p.id-1}"
                complete = {i for i, _, n in row["windows"] if n == len(docs[i])}
                if not q.absent and (q.support <= complete) != row["intact"]:
                    raise ValueError("changed coverage")
                choices[mode] = hits, row["windows"], earlier[mode], not q.absent and row["intact"]
            yield q, day, refs, choices
    else:
        if dataset in ("coqa", "drop"):
            old = primary(read_prior(dataset, "answers"))
            stories = batches(root, dataset)
        else:
            old = None
            stories = dialogues(root, dataset)
        for texts, _, groups, tasks in stories:
            docs = [s.encode() for s in texts]
            with journal(texts, groups) as db:
                for q, day, refs in tasks:
                    hits = db.conversation(q.query, k=K, budget=BUDGET)
                    saved = windows(hits, docs, K, BUDGET)
                    earlier = None if old is None else old[q.qid]["methods"]["pair"]
                    yield q, day, refs, {"pair": (hits, saved, earlier, None)}


def old_grade(info, hits, q, refs, earlier, spans):
    evidence = [p for p in hits if p.id in info["citations"]]
    graded = grade(SimpleNamespace(**info, passages=hits, evidence=evidence), q, refs)
    if earlier is not None:
        frozen = earlier["spans"] if spans else earlier
        if graded != {k: v for k, v in frozen.items() if k not in ("us", "size", "spans")}:
            raise ValueError("previous reader did not reproduce")
    return dict(answer=graded["answer"], cited=graded["cited"])


def checked_grade(info, hits, q, refs):
    by_id = {h.id: h for h in hits}
    coords = []
    for i, offset, length, quote in info["evidence"]:
        p = by_id[i]
        start = offset - p.offset
        if (start < 0 or length < 1 or length != len(quote.encode()) or
                p.text.encode()[start:start+length] != quote.encode()):
            raise ValueError("citation outside visible bytes")
        coords.append([i-1, offset, length])
    proposal = info["proposal"]
    value = info["value"]
    if bool(info["reason"]) != (value is None) or value is not None and value != proposal:
        raise ValueError("inconsistent refusal")
    if bool(proposal) != bool(coords) or bool(coords) != bool(info["operation"]):
        raise ValueError("missing evidence or operation")
    if info["operation"] == "quote" and proposal != info["evidence"][0][3]:
        raise ValueError("output differs from cited bytes")
    return dict(answer=mark(value, refs, q.absent), proposal=mark(proposal, refs, q.absent),
                reason=info["reason"], kind=info["kind"], op=info["operation"], evidence=coords)


def compare(q, day, refs, parts, offset, grammar):
    import _readers
    import _relations

    hits, saved, earlier, intact = parts
    if earlier is not None and sum(n for _, _, n in saved) != earlier["size"]:
        raise ValueError("different number of bytes")
    old = [(h.id, h.text, h.offset, h.source_bytes) for h in hits]
    new = [(h.id, h.key, h.text, h.offset, h.source_bytes) for h in hits]
    methods = ("statement", "value", "plain", "dictionary")
    results = {}
    for name in methods[offset:] + methods[:offset]:
        if name in ("statement", "value"):
            spans = name == "value"
            start = perf_counter_ns()
            info = _readers.read(q.query, day, old, spans)
            elapsed = perf_counter_ns()-start
            grade_result = old_grade(info, hits, q, refs, earlier, spans)
        else:
            reader = grammar[name]
            start = perf_counter_ns()
            info = _relations.read(q.query, day, new, reader)
            elapsed = perf_counter_ns()-start
            grade_result = checked_grade(info, hits, q, refs)
        results[name] = dict(ns=elapsed, **grade_result)
    return dict(windows=saved, intact=intact, **results)


def run(root, dataset, dictionary):
    import _relations

    grammar = dict(plain=_relations.Grammar(""), dictionary=_relations.Grammar(str(dictionary)))
    seen = set()
    missing = 0
    for index, (q, day, refs, choices) in enumerate(examples(root, dataset)):
        if q.qid in seen:
            raise ValueError("repeated question")
        seen.add(q.qid)
        missing += int(q.absent)
        outputs = {key: compare(q, day, refs, data, (index+i) % 4, grammar)
                   for i, (key, data) in enumerate(choices.items())}
        # Publish position and byte coordinates only. No source, prompt or answer text.
        yield dict(index=index, absent=q.absent, support=sorted(q.support), methods=outputs)
    if len(seen) != COUNTS[dataset] or missing != NEGATIVES[dataset]:
        raise ValueError("incomplete question set")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("dataset", choices=COUNTS)
    cli.add_argument("inputs", type=Path)
    cli.add_argument("dictionary", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    with gzip.open(args.output, "xt", encoding="utf-8") as f:
        for item in run(args.inputs, args.dataset, args.dictionary):
            print(json.dumps(item, separators=(",", ":")), file=f)
