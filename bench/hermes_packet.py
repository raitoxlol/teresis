"""Offline diagnostic of the evidence Hermes would receive, not answer accuracy.

    PYTHONPATH=src python bench/hermes_packet.py

Both arms use the native provider and identical synthetic stores. The labels below
are the exact rows useful for a question. A missing row AND an unnecessary row are
both errors. Red rows are research targets, not a CI gate or a leaderboard.

Each row reads the structured packet (evidence.build_packet with the explain pass), so it
shows the reason code for every labelled row that was included (in=) or left out (out=).
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass

from teresis.hermes import TeresisMemoryProvider
from teresis.store import Weights
from teresis.text import estimate_tokens


SCOPE = "hermes/replay"


@dataclass(frozen=True)
class Row:
    label: str
    content: str
    scope: str = SCOPE
    kind: str = "fact"
    source: str = "hermes:memory-tool"
    key: str | None = None


@dataclass(frozen=True)
class Case:
    name: str
    question: str
    rows: tuple[Row, ...]
    required: tuple[str, ...]
    budget: int = 700
    k: int = 6


OWNER = Row("owner", "Priya owns the billing service.")
LEAVE = Row("leave", "Priya is on leave through October.")
HOBBY = Row("hobby", "Priya collects vintage fountain pens.")
ASK = "Is the billing service owner available?"
ENDPOINT = Row("current", "The Kestrel worker now listens on port 6600.", key="kestrel.port")
EPISODE = Row("obsolete_turn", "User: The Kestrel worker listens on port 4400.\nAssistant: Noted.",
              kind="episode", source="hermes:cli")
CASES = (
    Case("two facts needed", ASK, (OWNER, LEAVE), ("owner", "leave")),
    Case("same person, irrelevant property", ASK, (OWNER, HOBBY), ("owner",)),
    Case("sibling must not supply the bridge", ASK,
         (OWNER, Row("other_user", LEAVE.content, scope="hermes/other")), ("owner",)),
    Case("unreviewed evidence", ASK,
         (OWNER, Row("unreviewed", LEAVE.content, source="hermes:auto-extract")), ("owner",)),
    Case("abstain without an anchor", "Who designed the aquarium?", (OWNER, LEAVE), ()),
    Case("current value after correction", "Which port does the Kestrel worker use now?",
         (Row("former", "The Kestrel worker listens on port 4400.", key="kestrel.port"), ENDPOINT),
         ("current",)),
    Case("current fact versus stale conversation", "Which port does the Kestrel worker use now?",
         (EPISODE, ENDPOINT), ("current",)),
    Case("budget includes conversation and headers", "Which port does the Kestrel worker use now?",
         (ENDPOINT, EPISODE), ("current",), budget=40),
)


def run(case: Case, linked: bool) -> dict:
    provider = TeresisMemoryProvider({"db_path": ":memory:", "scope": SCOPE, "extra_scopes": "",
                                     "embed": "", "rerank": "", "prefetch_linked": linked, "capture_turns": True,
                                     "prefetch_k": case.k, "prefetch_budget_tokens": case.budget})
    provider.initialize("synthetic", platform="cli")
    try:
        store = provider._store
        assert store is not None
        store.w = Weights()  # Do not tune this replay via the caller's TERESIS_WEIGHTS.
        now = [1_700_000_000.0]
        store.clock = lambda: now[0]
        labels = {}
        for row in case.rows:
            now[0] += 60  # rows are written in fixture order, a minute apart
            mid = store.remember(row.content, scope=row.scope, kind=row.kind,
                                 key=row.key, source=row.source).id
            if mid in labels:
                raise ValueError(f"{case.name}: fixture rows unexpectedly reconciled")
            labels[mid] = row.label
        context = provider.prefetch(case.question)
        # The structured packet behind that text, with the explain pass for rows recall skipped.
        packet = provider.build_packet(case.question, explain=True)
        if packet.text != context or packet.render() != context or provider._last_ids != packet.ids:
            raise ValueError(f"{case.name}: packet does not match what prefetch injected")
        returned = [labels[it.id] for it in packet.memories]
        included = {labels[it.id]: it.reason for it in packet.memories}
        left_out = {labels[d.id]: d.reason for d in packet.dropped if d.id in labels and d.id not in packet.ids}
        missing = sorted(set(case.required) - set(returned))
        extra = sorted(set(returned) - set(case.required))
        cost = estimate_tokens(context) if context else 0
        within_limits = cost <= case.budget and len(returned) <= case.k
        return {"case": case.name, "arm": "linked" if linked else "direct", "returned": returned,
                "included": included, "left_out": left_out, "empty_reason": packet.empty_reason,
                "missing": missing, "extra": extra, "estimated_tokens": cost, "budget": case.budget,
                "within_limits": within_limits, "pass": not missing and not extra and within_limits}
    finally:
        provider.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=["both", "direct", "linked"], default="both")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    arms = [False, True] if args.arm == "both" else [args.arm == "linked"]
    rows = [run(case, arm) for case in CASES for arm in arms]
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    for r in rows:
        state = "pass" if r["pass"] else "miss"
        why = lambda d: "[" + ", ".join(f"{k}:{v}" for k, v in d.items()) + "]"
        empty = f" empty={r['empty_reason']}" if r["empty_reason"] else ""
        print(f"{r['arm']:6} {state:4} {r['case']:<41} missing={r['missing']} extra={r['extra']} "
              f"budget={r['estimated_tokens']}/{r['budget']} in={why(r['included'])} "
              f"out={why(r['left_out'])}{empty}")
    passed = {arm: sum(r["pass"] for r in rows if r["arm"] == arm) for arm in dict.fromkeys(r["arm"] for r in rows)}
    print("passed: " + ", ".join(f"{arm} {n} of {len(CASES)}" for arm, n in passed.items()))


if __name__ == "__main__":
    main()
