"""Stage chronological traces and identical offline embeddings for all arms."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from zipfile import ZipFile

import numpy as np


def histories(repos, heads):
    for line in Path(__file__).with_name(heads).read_text().splitlines():
        name, head = line.split()
        repo = Path.cwd() if name == "raitoxlol/teresis" else repos / name

        def git(*args):
            return subprocess.check_output(["git", "--no-lazy-fetch", "-C", repo, *args])

        commits = git("rev-list", "--first-parent", "-301", head).decode().splitlines()[::-1]
        live = set()
        if len(commits) == 301:
            base = commits.pop(0)
            live = set(git("ls-tree", "-rz", "--name-only", base).decode().split("\0")[:-1])
        else:
            base = None
        events = []
        for rev in commits:
            parents = [base, rev] if base else [rev]
            data = git("diff-tree", "--no-commit-id", "--root", "--name-status", "-z",
                       "-r", "--no-renames", *parents).decode().split("\0")[:-1]
            pairs = list(zip(data[::2], data[1::2], strict=True))
            events.append((rev, sorted(p for _, p in pairs), sorted(p for op, p in pairs if op == "D")))
            base = rev
        yield name, live, events


def text_sets(root):
    # Reuse the project's exact dialogue granularity.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from locomo import units_for_conv, parse_evidence
    import pyarrow.parquet as pq

    for i, row in enumerate(json.loads((root / "locomo10.json").read_text())):
        docs = [(key, text) for key, text, _ in units_for_conv(row["conversation"])[0]]
        tasks = [(q["question"], sorted(parse_evidence(q["evidence"]))) for q in row["qa"]
                 if int(q["category"]) in range(1, 5) and parse_evidence(q["evidence"])]
        yield f"locomo-{i}", docs, tasks
    for row in pq.read_table(root / "mab.parquet").to_pylist():
        name = row["metadata"]["source"]
        if name not in {"ruler_qa1_197K", "ruler_qa2_421K"}:
            continue
        texts = [s.strip() for s in re.split(r"(?m)^Document \d+:\n", row["context"])[1:] if s.strip()]
        docs = [(str(i), t) for i, t in enumerate(texts)]
        def normalized(text):
            return " " + " ".join(re.findall(r"\w+", text.casefold())) + " "
        corpus = [normalized(t) for t in texts]
        tasks = []
        for q, answers in zip(row["questions"], row["answers"], strict=True):
            aliases = [normalized(a) for a in answers if normalized(a).strip()]
            tasks.append((q, [str(i) for i, d in enumerate(corpus) if any(a in d for a in aliases)]))
        yield name, docs, tasks
    with ZipFile(root / "scifact.zip") as z:
        docs = [(r["_id"], r["title"] + "\n" + r["text"]) for r in map(json.loads, z.open("scifact/corpus.jsonl"))]
        queries = {r["_id"]: r["text"] for r in map(json.loads, z.open("scifact/queries.jsonl"))}
        labels = {}
        for line in z.read("scifact/qrels/test.tsv").decode().splitlines()[1:]:
            key, doc, score = line.split()
            if int(score) > 0:
                labels.setdefault(key, []).append(doc)
        yield "scifact", docs, [(queries[k], gold) for k, gold in labels.items()]


class Encoder:
    def __init__(self, root):
        from tokenizers import Tokenizer
        import onnxruntime as ort
        self.tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=256)
        self.tokenizer.enable_padding()
        opt = ort.SessionOptions()
        opt.intra_op_num_threads = 3
        self.model = ort.InferenceSession(str(root / "encoder.onnx"), opt, providers=["CPUExecutionProvider"])

    def save(self, path, texts):
        digest = hashlib.sha256(json.dumps(texts).encode()).hexdigest()
        if path.exists():
            with np.load(path) as cache:
                if str(cache["digest"]) == digest:
                    return
        out = np.empty((len(texts), 384), dtype=np.float32)
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        for i in range(0, len(order), 32):
            ids = order[i:i+32]
            batch = self.tokenizer.encode_batch([texts[j] for j in ids])
            mask = np.array([b.attention_mask for b in batch], dtype=np.int64)
            hidden = self.model.run(None, dict(input_ids=np.array([b.ids for b in batch], dtype=np.int64),
                                               attention_mask=mask, token_type_ids=np.zeros_like(mask)))[0]
            pooled = (hidden * mask[:, :, None]).sum(axis=1) / mask.sum(axis=1, keepdims=True)
            out[ids] = pooled / np.linalg.norm(pooled, axis=1, keepdims=True)
        np.savez(path, vectors=out, digest=digest)


def trace_texts(events):
    return ["\n".join(paths) for _, paths, _ in events] + [anchor(rev, paths) for rev, paths, _ in events]


def anchor(rev, paths):
    return min(paths, key=lambda p: hashlib.sha256((rev+p).encode()).digest(), default="")


if __name__ == "__main__":
    root, repos = map(Path, sys.argv[1:3])
    heads = sys.argv[3] if len(sys.argv) > 3 else "heads.txt"
    root.mkdir(parents=True, exist_ok=True)
    enc = Encoder(root)
    for name, live, events in histories(repos, heads):
        target = root / name.split("/")[-1]
        target.with_suffix(".trace").write_text(json.dumps([sorted(live), events]))
        enc.save(target.with_suffix(".npz"), trace_texts(events))
        print(name, len(events), flush=True)
    if heads != "heads.txt":
        sys.exit(0)
    for name, docs, tasks in text_sets(root):
        enc.save(root / (name+".npz"), [t for _, t in docs] + [t for t, _ in tasks])
        print(name, len(docs), len(tasks), flush=True)
