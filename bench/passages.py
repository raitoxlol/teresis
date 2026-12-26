"""Evaluate source span survival under a fixed text budget with no models."""
import argparse
from collections import Counter
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import tempfile
from time import perf_counter_ns

K, BUDGET = 3, 960


def read(path, expected):
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise ValueError("unexpected corpus revision")
    with path.open() as f:
        return json.load(f)


def squad(path):
    data = read(path, "95aa6a52d5d6a735563366753ca50492a658031da74f301ac5238b03966972c9")
    for article in data["data"]:
        docs, tasks = [], []
        for i, p in enumerate(article["paragraphs"]):
            doc = p["context"]
            docs.append(doc)
            for q in p["qas"]:
                spans = []
                for a in q["answers"]:
                    start = a["answer_start"]
                    if not doc.startswith(a["text"], start):
                        raise ValueError("invalid annotation")
                    pos = len(doc[:start].encode())
                    spans.append((pos, pos+len(a["text"].encode())))
                tasks.append((q["id"], q["question"], {i}, spans, False))
        yield docs, tasks


def normalize(s):
    return " " + " ".join(re.findall(r"\w+", str(s).casefold())) + " "


def lme(path):
    data = read(path, "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442")
    for row in data:
        docs, relevant = [], set()
        for date, name, session in zip(row["haystack_dates"], row["haystack_session_ids"],
                                       row["haystack_sessions"], strict=True):
            for t in session:
                if name in row["answer_session_ids"]:
                    relevant.add(len(docs))
                docs.append(f'{date} {t["role"]}: {t["content"]}')
        qid = row["question_id"]
        yield docs, [(qid, row["question"], relevant, normalize(row["answer"]), qid.endswith("_abs"))]


def prefix(hits, share):
    limits = [BUDGET//K]*len(hits)
    if share:
        remaining = BUDGET
        for n, (size, i) in enumerate(sorted((len(h.text.encode()), i) for i, h in enumerate(hits))):
            limits[i] = min(size, remaining//(len(hits)-n))
            remaining -= limits[i]
    return [(int(h.key), 0, h.text.encode()[:limit].decode(errors="ignore"))
            for h, limit in zip(hits, limits)]


def run(source):
    from teresis.agent_store import AgentStore, Entry

    for docs, tasks in source:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"source.agent"
            with AgentStore(path) as db:
                db.write("seed", [Entry(str(i), text) for i, text in enumerate(docs)])
                db.checkpoint()
            with AgentStore(path) as db:
                for n, (qid, query, gold, target, absent) in enumerate(tasks):
                    row = {}
                    def measure(name, fetch):
                        start = perf_counter_ns()
                        hits = fetch()
                        us = (perf_counter_ns()-start)//1000
                        size = sum(len(t.encode()) for _, _, t in hits)
                        if name != "full" and size > BUDGET:
                            raise ValueError("budget exceeded")
                        evidence = False
                        for i, offset, text in hits:
                            if not docs[i].encode().startswith(text.encode(), offset):
                                raise ValueError("unfaithful excerpt")
                            if i not in gold:
                                continue
                            if isinstance(target, str):
                                evidence |= bool(target.strip()) and target in normalize(text)
                            else:
                                evidence |= any(offset <= a and b <= offset+len(text.encode()) for a, b in target)
                        row[name] = [int(evidence and not absent), us, size, [i for i, _, _ in hits]]
                    def focus():
                        return [(int(h.key), h.offset, h.text) for h in db.passages(query, budget=BUDGET, k=K)]
                    if (n+len(docs))%2:
                        measure("passages", focus)
                    measure("bm25", lambda: prefix(db.search(query, k=K), False))
                    measure("prefix", lambda: prefix(db.recall(query, k=K), False))
                    measure("shared", lambda: prefix(db.recall(query, k=K), True))
                    if "passages" not in row:
                        measure("passages", focus)
                    measure("full", lambda: [(int(h.key), 0, h.text) for h in db.recall(query, k=K)])
                    if any(row[m][3] != row["full"][3] for m in ("prefix", "shared", "passages")):
                        raise ValueError("ranking changed")
                    yield [qid, absent, bool(gold.intersection(row["full"][3])), row]


def report(path):
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt") as stream:
        data = list(map(json.loads, stream))
    if len(set(x[0] for x in data)) != len(data):
        raise ValueError("duplicate IDs")
    rows = [r for _, absent, _, r in data if not absent]
    print("answerable", len(rows), "unanswerable", len(data)-len(rows),
          "any source", sum(gold and not absent for _, absent, gold, _ in data))
    for name in ("bm25", "prefix", "shared", "passages", "full"):
        times = sorted(r[name][1] for r in rows)
        pairs = Counter((r["passages"][0], r[name][0]) for r in rows)
        print(name, sum(r[name][0] for r in rows), "gained", pairs[1,0], "lost", pairs[0,1],
              "us", *(times[math.ceil(len(times)*p)-1] for p in (.5,.95)),
              "mean bytes", round(sum(r[name][2] for r in rows)/len(rows)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["squad", "lme", "report"])
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.action == "report":
        report(args.path)
    else:
        for row in run({"squad": squad, "lme": lme}[args.action](args.path)):
            print(json.dumps(row, separators=(",", ":")), flush=True)
