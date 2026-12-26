"""Download only the pinned public files and the commit history for each project."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import tempfile

from .data import CHECKSUMS, checked
from .projects import REVISIONS


HF = "https://huggingface.co/datasets"
LME = HF + "/xiaowu0162/longmemeval-cleaned/resolve/98d7416c24c778c2fee6e6f3006e7a073259d48f/"
TRACES = HF + "/huggingface/recall-eval/resolve/d2ae06c020a1e5b2ee07534b4ddc4b15ca4838aa/"
URLS = {
    "lme": LME + "longmemeval_s_cleaned.json",
    "lme-m": LME + "longmemeval_m_cleaned.json",
    "coqa.json": "https://downloads.cs.stanford.edu/nlp/data/coqa/coqa-dev-v1.0.json",
    "drop.zip": "https://s3-us-west-2.amazonaws.com/allennlp/datasets/drop/drop_dataset.zip",
    "swe-chat/pi-web.parquet": HF + "/woxQAQ/pi-web/resolve/a7d4d8638ce0270809e4e2420afd1f59ec1a9204/"
                                   "default/train/0000.parquet",
}


def datasets(root):
    for name, expected in CHECKSUMS.items():
        target = root / name
        if target.exists():
            checked(root, name)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
            temp = Path(f.name)
        try:
            subprocess.run(["curl", "--fail", "--location", "--retry", "3", "--proto", "=https",
                            "--output", temp, URLS.get(name, TRACES + name)], check=True)
            with temp.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != expected:
                    raise ValueError(f"unexpected download for {name}")
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)


def projects(root):
    for repo, revision in REVISIONS.items():
        dest = root / repo
        # Never let repo discovery walk up into a surrounding checkout.
        git = ["git", "--no-replace-objects", "--git-dir", dest]
        if not dest.exists():
            subprocess.run(["git", "init", "--bare", "--quiet", dest], check=True)
        if subprocess.run(git + ["cat-file", "-e", revision + "^{commit}"], stderr=subprocess.DEVNULL).returncode:
            subprocess.run(git + ["fetch", "--no-tags", "--filter=tree:0",
                                  f"https://github.com/{repo}.git", revision], check=True)
        subprocess.run(git + ["cat-file", "-e", revision + "^{commit}"], check=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--only", choices=["projects", "datasets"])
    args = cli.parse_args()
    if args.only != "projects":
        datasets(args.root)
    if args.only != "datasets":
        projects(args.root / "repos")
