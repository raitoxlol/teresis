#!/usr/bin/env python3
"""Stage local Homebrew and Hermes drafts from reviewed public entries. See docs/release.md."""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import tempfile
from pathlib import Path

from build_release import ROOT, check_archives, release_files, release_version

FORMULA = Path("Formula/teresis.rb")
CATALOG = Path("plugin-catalog/teresis.yaml")
# Review changes to the public entries before updating these file digests.
SNAPSHOTS = {
    FORMULA: "5798c82e0b89581d2779433e48910ac8667d93855894965dd367991f074b663c",
    CATALOG: "b7fb7b1778c25503e47532c4a0e9a6bf2b87a47f13beb77fa2667c22d7169590",
}


def check_pin(root: Path, pin: str) -> None:
    if not re.fullmatch("[0-9a-f]{40}", pin):
        raise SystemExit("--commit must be a full lowercase Git commit SHA")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    if pin != head:
        raise SystemExit(f"--commit must be the checked out commit {head}")
    changes = subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=all", "--",
         "src/teresis", "pyproject.toml", "server.json", "README.md", "LICENSE"], cwd=root, text=True)
    if changes:
        raise SystemExit(f"release sources differ from {pin}:\n{changes}")


def snapshot(entries: Path, name: Path) -> str:
    data = (entries / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != SNAPSHOTS[name]:
        raise SystemExit(f"unexpected public entry {name}, compare with the snapshot in docs/release.md")
    return data.decode("utf-8")


def replace_field(text: str, field: str, value: str) -> str:
    updated, count = re.subn(f"^{field} .+$", f"{field} {value}", text, flags=re.M)
    if count != 1:
        raise SystemExit(f"expected one field {field!r} in public entry")
    return updated


def stage(root: Path, release: Path, entries: Path, out: Path, pin: str) -> None:
    check_pin(root, pin)
    version = release_version(root)
    check_archives(root, release, version)
    if out.exists() or release in out.parents:
        raise SystemExit("--out must be a new directory outside the release files")

    _, sdist, _ = release_files(release, version)
    digest = hashlib.sha256(sdist.read_bytes()).hexdigest()
    formula = snapshot(entries, FORMULA)
    formula = replace_field(formula, "  url", f'"{sdist.as_uri()}"')
    formula = replace_field(formula, "  sha256", f'"{digest}"')
    catalog = snapshot(entries, CATALOG)
    catalog = replace_field(catalog, "sha:", pin)
    catalog = replace_field(catalog, "version:", f'"{version}"')
    readme = root / "src/teresis/README.md"
    catalog = replace_field(catalog, "docs_url:", readme.as_uri())

    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as td:
        for path, text in ((FORMULA, formula), (CATALOG, catalog)):
            dest = Path(td) / path
            dest.parent.mkdir()
            dest.write_text(text, encoding="utf-8")
        Path(td).rename(out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path, help="verified four-file release directory")
    parser.add_argument("--entries", required=True, type=Path, help="directory with the two public input files")
    parser.add_argument("--out", required=True, type=Path, help="new directory for local drafts")
    parser.add_argument("--commit", required=True, help="full Teresis commit SHA to pin in Hermes")
    args = parser.parse_args()
    stage(ROOT, args.release.resolve(), args.entries.resolve(), args.out.resolve(), args.commit)
    print(f"staged local drafts for {args.commit} in {args.out}")


if __name__ == "__main__":
    main()
