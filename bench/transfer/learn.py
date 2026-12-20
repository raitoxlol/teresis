"""Fit only on unrelated SQuAD training articles. Use a disjoint group to estimate reliability."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from time import perf_counter_ns
from types import SimpleNamespace

from bench.cases.experience import quote
from bench.reasoning.answers import mark
from bench.relations import development
from bench.relations.report import RIGHT

HASHES = {name: digest for digest, name in
          (line.split() for line in Path(__file__).with_name("checksums.txt").read_text().splitlines())}


def checked(root, name):
    path = root/name
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != HASHES[name]:
            raise ValueError("input file revision changed")
    return path


def bucket(out):
    # Tabulate the strength of a leading proposal and how close
    # another answer came. Use eight equal intervals for each.
    top = out["points"]
    return min(7, top*8//(32*65536)), min(7, out["runner_up"]*8//max(1, top))


class Reader:
    def __init__(self, ranker):
        self.ranker = ranker
        self.counts = Counter()
        self.hits = Counter()

    def quote(self, q, excerpts):
        x = self.ranker.quote(q, excerpts)
        cell = bucket(x)
        x["seen"], x["hits"] = self.counts[cell], self.hits[cell]
        x["accepted"] = bool(x["value"] and not x["tie"] and 2*x["hits"] > x["seen"])
        return x


def fit(root, *, progress=False):
    from _transfer import Ranker

    started = perf_counter_ns()
    counters = Counter()
    ranker = Ranker()
    partitions = [[], [], []]
    for article in json.loads(checked(root/"transfer", "train-v2.0.json").read_bytes())["data"]:
        split = int(hashlib.sha256(article["title"].encode()).hexdigest(), 16) % 10
        if not split:
            continue
        for p in article["paragraphs"]:
            text = p["context"]
            n = len(text.encode())
            for q in p["qas"]:
                question = q["question"]
                offset = length = 0
                value = ""
                if not q["is_impossible"]:
                    a, = q["answers"]
                    value, pos = a["text"], a["answer_start"]
                    if not value or not text.startswith(value, pos):
                        raise ValueError("invalid answer position")
                    offset = len(text[:pos].encode())
                    length = len(value.encode())
                if n > 4096 or len(question.encode()) > 4096:
                    counters["oversize"] += 1
                    continue
                group = 2 if split == 1 else int(split >= 6)
                partitions[group].append((question, text, n, value, offset, length))
    for label, items in zip(("search", "compare"), partitions[:2], strict=True):
        begin = perf_counter_ns()
        for q, text, _, value, offset, length in items:
            counters[label+"_questions"] += 1
            counters[label+"_unknown"] += not value
            counters[label+"_selected"] += ranker.note(q, text, offset, length)
        counters[label+"_rows"] = ranker.rows()
        counters[label+"_features_ns"] = perf_counter_ns()-begin
        start = perf_counter_ns()
        ranker.fit()
        counters[label+"_fit_ns"] = perf_counter_ns()-start
        if progress:
            print(dict(counters), flush=True)
    counters["node_bytes"] = ranker.bytes()
    reader = Reader(ranker)
    for q, text, n, value, _, _ in partitions[-1]:
        counters["calibration"] += 1
        refs = [value] if value else []
        source = SimpleNamespace(id=1, text=text, offset=0, source_bytes=n)
        proposal, _ = quote(ranker, q, [source])
        if not proposal["value"] or proposal["tie"]:
            continue
        group = bucket(proposal)
        reader.counts[group] += 1
        reader.hits[group] += mark(proposal["value"], refs, not refs) in RIGHT
    counters["total_ns"] = perf_counter_ns()-started
    bins = [[*k, reader.hits[k], reader.counts[k]] for k in sorted(reader.counts)]
    return reader, dict(**counters, bins=bins)


def check(stream, reader):
    counts = [Counter(), Counter()]
    for question, refs, absent, hits in stream:
        result, _ = quote(reader, question, hits)
        grade = mark(result["value"] or None, refs, absent)
        label = "none" if grade == "abstain" else "right" if grade in RIGHT else "false" if absent else "wrong"
        counts[0][label] += 1
        counts[1][label if result["accepted"] else "none"] += 1
    return counts


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    args = cli.parse_args()
    model, stats = fit(args.root, progress=True)
    print(json.dumps(stats), flush=True)
    for data in development.conversations, development.training:
        print(data.__name__, json.dumps(check(data(args.root/"relations"), model)), flush=True)
