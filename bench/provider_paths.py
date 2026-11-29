"""Latency of the Hermes provider's hot paths and the CLI's cold-start imports.

    PYTHONPATH=src python bench/provider_paths.py [--reps 200] [--json]

Runs against whatever ``teresis`` is on PYTHONPATH, so the same script measures two checkouts.
Every number is a median. ``digest`` hashes what the paths returned (packet ids, stored rows),
so two runs with equal digests did the same work.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from teresis.hermes import TeresisMemoryProvider

FACTS = [
    "Atlas stores data in PostgreSQL 16 with pgvector",
    "Atlas dev server listens on port 4321",
    "Deploys go through GitHub Actions to Fly.io on merge to main",
    "Priya owns the billing service and approves schema changes",
    "Session cache uses Redis with a 15 minute TTL",
    "The checkout e2e test is flaky because of a race in the payment webhook mock",
    "Run tests with make test; integration tests need docker compose up",
    "Commit messages use conventional commits",
]
PREFS = ["Prefers Neovim as editor", "Wants terse, direct answers", "Always use pnpm, never npm"]
QUERIES = ["which database does atlas use", "what port is the dev server", "who approves schema changes",
           "how do deploys work", "what editor do I like", "is the checkout test flaky"]
TURNS = [
    "I prefer tabs over spaces for Go code.",
    "Remember that the staging database is called atlas_stage.",
    "We decided to move the cron jobs to Temporal next quarter.",
    "Can you summarize what we did yesterday?",
    "Never deploy on Fridays.",
]


def _median_ms(fn, reps: int) -> float:
    samples = []
    for i in range(reps):
        t = time.perf_counter()
        fn(i)
        samples.append((time.perf_counter() - t) * 1000)
    return round(statistics.median(samples), 4)


def _provider(home: Path, **config) -> TeresisMemoryProvider:
    p = TeresisMemoryProvider(config={"db_path": str(home / "memory.db"), **config})
    p.initialize("bench-session", hermes_home=str(home), agent_identity="bench", platform="cli")
    return p


def hot_paths(reps: int, distractors: int) -> dict:
    out: dict = {}
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory() as d:
        home = Path(d)
        p = _provider(home, capture_turns=True, auto_extract=True, extract_on_pre_compress=True)
        try:
            for f in FACTS:
                p.on_memory_write("add", "memory", f)
            for f in PREFS:
                p.on_memory_write("add", "user", f)
            for i in range(distractors):
                p._store.remember(f"Unrelated note {i} about topic {i % 97} and widget {i % 13}",
                                  scope="hermes/bench", kind="fact")

            out["prefetch_ms"] = _median_ms(lambda i: p.prefetch(QUERIES[i % len(QUERIES)]), reps)
            for q in QUERIES:
                digest.update(json.dumps(p.build_packet(q).ids).encode())
            out["system_prompt_block_ms"] = _median_ms(lambda i: p.system_prompt_block(), reps)
            out["get_config_schema_ms"] = _median_ms(lambda i: p.get_config_schema(), reps)
            out["tool_recall_ms"] = _median_ms(
                lambda i: p.handle_tool_call("memory_recall", {"query": QUERIES[i % len(QUERIES)]}), reps)
            out["sync_turn_ms"] = _median_ms(
                lambda i: p.sync_turn(f"{TURNS[i % len(TURNS)]} (run {i})", "Noted.",
                                      turn_author={"name": "Ryan", "role": "user", "is_bot": False}), reps)
            msgs = [{"role": "user", "content": t} for t in TURNS] + [{"role": "assistant", "content": "ok"}]
            out["on_pre_compress_ms"] = _median_ms(lambda i: p.on_pre_compress(msgs), max(1, reps // 4))
            rows = sorted((r["scope"], r["kind"], r["content"]) for r in p._store.export()
                          if r["kind"] != "episode")
            digest.update(json.dumps(rows).encode())
        finally:
            p.shutdown()
    out["digest"] = digest.hexdigest()[:16]
    return out


def cold_imports(reps: int) -> dict:
    """Wall time of a fresh interpreter importing each entry module (CLI start-up cost)."""
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    targets = {
        "import_cli_ms": "import teresis.cli",
        "packet_path_ms": "import teresis.cli; from teresis.cli import _packet",
        "hermes_install_ms": "import teresis.hermes_install",
        "hermes_provider_ms": "import teresis.hermes",
        "baseline_python_ms": "pass",
    }
    out = {}
    for name, code in targets.items():
        samples = []
        for _ in range(reps):
            t = time.perf_counter()
            subprocess.run([sys.executable, "-c", code], env=env, check=True)
            samples.append((time.perf_counter() - t) * 1000)
        out[name] = round(statistics.median(samples), 2)
    return out


def packet_import_set() -> list[str]:
    """teresis modules loaded by running the `teresis packet` code path's imports."""
    code = ("import sys, teresis.cli as c, inspect\n"
            "src = inspect.getsource(c._packet)\n"
            "for line in src.splitlines():\n"
            "    s = line.strip()\n"
            "    if s.startswith('from .'):\n"
            "        mod, _, names = s[len('from .'):].partition(' import ')\n"
            "        __import__('teresis' + ('.' + mod if mod else ''), fromlist=['x'])\n"
            "print(' '.join(sorted(m for m in sys.modules if m.startswith('teresis'))))\n")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    return r.stdout.split()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=200)
    ap.add_argument("--import-reps", type=int, default=25)
    ap.add_argument("--distractors", type=int, default=2000)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    res = {**hot_paths(a.reps, a.distractors), **cold_imports(a.import_reps),
           "packet_path_modules": packet_import_set()}
    if a.json:
        print(json.dumps(res, indent=2))
    else:
        for k, v in res.items():
            print(f"{k:24} {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
