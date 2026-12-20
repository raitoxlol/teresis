"""Post hoc text overlap with fitting and calibration. Never score or subset these rows."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path

from .evaluate import quac, qasper
from .learn import checked


def normalize(text):
    return " ".join(text.casefold().split())


def audit(root):
    articles = json.loads(checked(root/"transfer", "train-v2.0.json").read_bytes())["data"]
    questions = defaultdict(set)
    paragraphs = set()
    for article in articles:
        if int(hashlib.sha256(article["title"].encode()).hexdigest(), 16) % 10 == 0:
            continue
        for item in article["paragraphs"]:
            passage = normalize(item["context"])
            paragraphs.add(passage)
            for q in item["qas"]:
                questions[normalize(q["question"])].add(passage)
    # The prefix narrows lookups only. Always require the entire training
    # paragraph bounded on both sides by whitespace or a document edge.
    index = defaultdict(set)
    width = min(map(len, paragraphs))
    for passage in paragraphs:
        index[passage[:width]].add(passage)
    result = {}
    for name, loader in (("quac", quac), ("qasper", qasper)):
        groups = Counter()
        for texts, tasks in loader(root/"transfer"):
            groups["articles"] += 1
            joined = normalize(" ".join(texts))
            found = set()
            for i in range(len(joined)):
                if i and joined[i-1] != " ":
                    continue
                for p in index.get(joined[i:i+width], ()):
                    if joined.startswith(p, i) and (i+len(p) == len(joined) or joined[i+len(p)] == " "):
                        found.add(p)
            groups["with_paragraph"] += bool(found)
            groups["questions_on_matching_articles"] += len(tasks)*bool(found)
            for q, _, _ in tasks:
                groups["questions"] += 1
                places = questions.get(normalize(q), set())
                groups["with_question"] += bool(places)
                groups["with_pair"] += bool(places & found)
        result[name] = groups
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    print(json.dumps(audit(cli.parse_args().root), indent=2))
