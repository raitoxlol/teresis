"""LoCoMo through the real Hermes provider: does the block prefetch injects contain the evidence?

    PYTHONPATH=src python bench/hermes_locomo.py --data .data/locomo10.json [--set key=value ...]

bench/locomo.py measures the search engine with 20 results. This measures what a Hermes user gets:
turns go in through ``sync_turn`` and come back through ``prefetch``, with that profile's settings.
No model is called. A question counts as found when every evidence message is in the block, and as
touched when at least one is. ``noise`` asks each store questions about another conversation, where
the right block is empty: the average estimated tokens injected anyway.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import locomo as L  # noqa: E402

from teresis.hermes import TeresisMemoryProvider  # noqa: E402
from teresis.text import estimate_tokens  # noqa: E402


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def load(conv: dict, config: dict, directory: str) -> tuple[TeresisMemoryProvider, dict[str, str], float]:
    """A provider that lived through the conversation, the text of every message, and 'now'."""
    os.environ["HERMES_HOME"] = directory  # an embedder only answers inside its own profile
    p = TeresisMemoryProvider({"db_path": str(Path(directory) / "m.db"), "scope": "hermes/locomo",
                               "capture_turns": True, **config})
    p.initialize("s", platform="cli", hermes_home=directory)
    clock = {"t": 0.0}
    p._store.clock = lambda: clock["t"]
    texts: dict[str, str] = {}
    for key in sorted((k for k in conv if re.fullmatch(r"session_\d+", k)), key=lambda k: int(k[8:])):
        start = L.parse_locomo_date(conv.get(f"{key}_date_time", ""))
        turns = []
        for turn in conv[key] or []:
            text = (turn.get("text") or "").strip()
            if turn.get("blip_caption"):
                text += f" [shared image: {turn['blip_caption']}]"
            if text.strip():
                texts[turn["dia_id"]] = _norm(text)
                turns.append(f"{turn['speaker']}: {text}")
        for i in range(0, len(turns), 2):
            clock["t"] = start + i * 10
            p.sync_turn(turns[i], turns[i + 1] if i + 1 < len(turns) else "", session_id=key)
    if p._store.embedder:  # the background indexer does this in a live session
        p._capture_indexer.stop()
        p._store.embed_missing()
    return p, texts, clock["t"] + 86400


def run(data: list[dict], config: dict) -> dict:
    found, touched, tokens, ms, noise = [], [], [], [], []
    for n, item in enumerate(data):
        with tempfile.TemporaryDirectory() as directory:
            p, texts, now = load(item["conversation"], config, directory)
            p._store.clock = lambda: now
            for q in item["qa"]:
                evidence = [texts[d] for d in L.parse_evidence(q.get("evidence")) if d in texts]
                if int(q.get("category", 0)) not in L.CAT_NAMES or not evidence:
                    continue
                t0 = time.perf_counter()
                block = _norm(p.prefetch(q["question"]))
                ms.append((time.perf_counter() - t0) * 1000)
                hits = [e[:60] in block for e in evidence]
                found.append(all(hits))
                touched.append(any(hits))
                tokens.append(estimate_tokens(block) if block else 0)
            for q in data[(n + 1) % len(data)]["qa"][:60]:
                block = p.prefetch(q["question"])
                noise.append(estimate_tokens(block) if block else 0)
            p.shutdown()
    return {"n": len(found), "found": round(100 * statistics.mean(found), 1),
            "touched": round(100 * statistics.mean(touched), 1),
            "tokens": round(statistics.mean(tokens)), "noise": round(statistics.mean(noise)), "p50_ms": round(statistics.median(ms), 1)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=".data/locomo10.json")
    ap.add_argument("--convs", type=int, default=0, help="only the first N conversations")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="plugin setting, JSON value")
    args = ap.parse_args()
    data = json.loads(Path(args.data).read_text())[: args.convs or None]
    config = {k: json.loads(v) for k, v in (s.split("=", 1) for s in args.set)}
    print(json.dumps({"config": config, **run(data, config)}))
