"""Reproduce the two development checks. Never include these in the blind totals."""
import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
from types import SimpleNamespace

from bench.reasoning.answers import mark
from bench.reasoning.data import journal
from .evaluate import CHECKS


def load(path):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != CHECKS[path.name]:
        raise ValueError("unexpected development file")
    return json.loads(data)


def conversations(root):
    for item in load(root / "locomo10.json"):
        conversation = item["conversation"]
        texts, groups = [], []
        for i in sorted(int(k[8:]) for k in conversation if re.fullmatch(r"session_\d+", k)):
            key = f"session_{i}"
            day = ""
            for fmt in ("%I:%M %p on %d %B, %Y", "%I:%M %p on %d %b, %Y"):
                try:
                    day = datetime.strptime(conversation.get(key+"_date_time", ""), fmt).date().isoformat()+" "
                    break
                except ValueError:
                    continue
            for turn in conversation[key]:
                texts.append(f"{day}{turn['speaker']}: {turn.get('text', '')}")
                groups.append(i)
        with journal(texts, groups) as db:
            for q in item["qa"]:
                yield q["question"], [str(q.get("answer", ""))], q["category"] == 5, db.conversation(q["question"])


def training(root):
    for article in load(root / "train-v1.1.json")["data"]:
        if int(hashlib.sha256(article["title"].encode()).hexdigest(), 16) % 10:
            continue
        for p in article["paragraphs"]:
            text = p["context"]
            tasks = [(q["question"], [answer["text"] for answer in q["answers"]], False) for q in p["qas"]]
            size = len(text.encode())
            if size <= 4096:
                for task in tasks:
                    yield (*task, [SimpleNamespace(id=1, key="0/0", text=text, offset=0, source_bytes=size)])
            else:
                with journal([text], [0]) as db:
                    for task in tasks:
                        yield (*task, db.conversation(task[0]))


def check(stream, dictionary):
    import _readers
    import _relations

    grammar = _relations.Grammar(str(dictionary))
    stats = {k: Counter() for k in ("previous", "plain", "dictionary")}
    for q, refs, absent, hits in stream:
        old = [(h.id, h.text, h.offset, h.source_bytes) for h in hits]
        new = [(h.id, h.key, h.text, h.offset, h.source_bytes) for h in hits]
        outputs = dict(previous=_readers.read(q, "", old, True), plain=_relations.read(q, "", new),
                       dictionary=_relations.read(q, "", new, grammar))
        for key, result in outputs.items():
            stats[key]["unknown" if absent else "positive"] += 1
            grade = mark(result["value"], refs, absent)
            stats[key]["false" if absent and grade == "wrong" else grade] += 1
    return stats


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("dictionary", type=Path)
    args = cli.parse_args()
    for study in conversations, training:
        print(study.__name__, json.dumps(check(study(args.root), args.dictionary)))
