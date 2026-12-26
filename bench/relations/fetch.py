"""Fetch pinned public evaluation files only. Keep datasets outside Git."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import tempfile

from bench.cases.evaluate import CHECKS as ARTICLES, DOMAINS
from bench.reasoning.fetch import CHECKSUMS, URLS
from bench.transfer.learn import HASHES
from .dictionary import SHA
from .evaluate import CHECKS

RAW = "https://raw.githubusercontent.com"
SQUAD = "https://rajpurkar.github.io/SQuAD-explorer/dataset"
DOQA = ("https://huggingface.co/datasets/nvidia/ChatRAG-Bench/resolve/"
        "22ece8bb870ddcf3f7aacfd5b6b0446d112a1e92/data/doqa")


def sources():
    for key in ("lme", "lme-m", "coqa.json", "drop.zip"):
        yield "reason/"+key, URLS[key], CHECKSUMS[key]
    extra = {
        "molweni.json": RAW+"/HIT-SCIR/Molweni/2eb681d7e610ee3fda4ab3b4cc364554bd17ee67/MRC(withDiscourse)/test.json",
        "friends.json": RAW+"/emorynlp/FriendsQA/9ce6c98a6acf13c87d96b6811e4409b5de43bdfe/dat/friendsqa_tst.json",
        "locomo10.json": RAW+"/snap-research/locomo/3eb6f2c585f5e1699204e3c3bdf7adc5c28cb376/data/locomo10.json",
        "train-v1.1.json": SQUAD+"/train-v1.1.json",
    }
    for name, digest in CHECKS.items():
        if name in extra:
            yield "relations/"+name, extra[name], digest
        else:
            day, file = name.split("/", 1)
            url = f"https://snapshot.debian.org/archive/debian/{day}T000000Z/dists/sid/main/{file}"
            yield "relations/debian/"+name, url, digest
    yield "relations/words.tar.gz", "https://wordnetcode.princeton.edu/3.0/WNdb-3.0.tar.gz", SHA
    for name in DOMAINS:
        yield f"cases/{name}.json", f"{DOQA}/test_{name}.json", ARTICLES[name+".json"]
    archive = "https://quoref-dataset.s3-us-west-2.amazonaws.com/train_and_dev/quoref-train-dev-v0.1.zip"
    yield "cases/quoref.zip", archive, ARTICLES["quoref.zip"]
    for name, url in {
        "train-v2.0.json": SQUAD+"/train-v2.0.json",
        "quac.json": "https://s3.amazonaws.com/my89public/quac/val_v0.2.json",
        "qasper.tgz": "https://qasper-dataset.s3.us-west-2.amazonaws.com/qasper-train-dev-v0.3.tgz",
    }.items():
        yield "transfer/"+name, url, HASHES[name]


def fetch(root, group):
    for name, url, expected in sources():
        if group and ("/debian/" in name) != (group == "packages"):
            continue
        path = root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as temp:
            payload = path if path.exists() else Path(temp)/"input"
            if not payload.exists():
                subprocess.run(["curl", "--fail", "--location", "--retry", "3", "--proto", "=https",
                                "--output", payload, url], check=True)
            with payload.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != expected:
                    raise ValueError(f"unexpected file revision in {name}")
            if payload != path:
                payload.replace(path)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("inputs", type=Path)
    cli.add_argument("--only", choices=("packages", "answers"))
    args = cli.parse_args()
    fetch(args.inputs, args.only)
