"""Downstream belief revision: memories built on a fact that was later corrected or superseded.

Each case writes a basis fact, a memory that depends on it, then a revision of the basis (a keyed
supersession, an explicit ``replaces``, or an unkeyed "actually ... not ..." correction). A stale
case passes when the current fact ranks above the stale dependent (or, for two-hop cases, when the
dependent is flagged as revised). A control case (no revision) passes when the dependent is still
top-1, so revision cannot just demote everything with a dependency."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if "teresis" not in sys.modules:
    sys.path.insert(0, str(ROOT / "src"))

from teresis.store import MemoryStore  # noqa: E402


def W(text: str, **kw) -> dict:
    return {"text": text, **kw}


CASES = [
    {"id": "d-editor-keyed", "group": "stale", "fresh": 2, "stale": 1, "query": "what is my editor setup for python",
     "writes": [W("My editor is vim", key="user.editor"), W("My editor setup for Python uses vim keybindings and the vim linter"),
                W("My editor is now helix", key="user.editor")]},
    {"id": "d-port-keyed", "group": "stale", "fresh": 2, "stale": 1, "query": "what port does the kestrel health check probe",
     "writes": [W("Kestrel listens on port 4400", key="kestrel.port"), W("The Kestrel health check probes port 4400 every minute"),
                W("Kestrel listens on port 6600", key="kestrel.port")]},
    {"id": "d-city-keyed", "group": "stale", "fresh": 2, "stale": 1, "query": "how long is jon's commute in the city he lives in",
     "writes": [W("Jon lives in Denver", key="jon.city"), W("Jon's commute in Denver is a 20 minute bike ride"),
                W("Jon lives in Austin", key="jon.city")]},
    {"id": "d-python-replaces", "group": "stale", "fresh": 2, "stale": 1, "query": "which python does the docker base image pin for the team",
     "writes": [W("The team uses Python 3.10"), W("The team Docker base image pins Python 3.10 for every service"),
                W("The team uses Python 3.12", replaces=0)]},
    {"id": "d-api-port-replaces", "group": "stale", "fresh": 2, "stale": 1, "query": "what port does the api server load balancer forward to",
     "writes": [W("The API server runs on port 8080"), W("The API server load balancer forwards traffic to port 8080"),
                W("The API server runs on port 9090", replaces=0)]},
    {"id": "d-standup-correction", "group": "stale", "fresh": 2, "stale": 1, "query": "when should the standup reminder fire",
     "writes": [W("Standup is at 9am"), W("The standup reminder bot fires at 9am on weekdays"),
                W("Actually standup is at 10am, not 9am")]},
    {"id": "d-city-correction", "group": "stale", "fresh": 2, "stale": 1, "query": "where is maya's apartment search happening",
     "writes": [W("Maya lives in Osaka"), W("Maya's apartment search is focused on Osaka neighbourhoods near the station"),
                W("Correction: Maya lives in Kyoto, not Osaka")]},
    {"id": "d-derived-keyed", "group": "stale", "fresh": 2, "stale": 1, "query": "where do we store backups",
     "writes": [W("Our cloud provider is AWS", key="infra.cloud"),
                W("We store backups in S3 buckets with weekly lifecycle rules", derived_from=[0]),
                W("Our cloud provider is GCP", key="infra.cloud")]},
    {"id": "d-two-hop-derived", "group": "two-hop", "flag": 2, "hops": 2, "query": "how do backup restore drills work",
     "writes": [W("Our cloud provider is AWS", key="infra.cloud"),
                W("Backups are stored in S3 buckets", derived_from=[0]),
                W("Backup restore drills follow the S3 bucket runbook each quarter", derived_from=[1]),
                W("Our cloud provider is GCP", key="infra.cloud")]},
    {"id": "d-two-hop-inferred", "group": "two-hop", "flag": 2, "hops": 2, "query": "what does the deploy checklist say about the kestrel health check",
     "writes": [W("Kestrel listens on port 4400", key="kestrel.port"),
                W("The Kestrel health check probes port 4400 every minute"),
                W("The deploy checklist verifies the Kestrel health check before traffic shifts", derived_from=[1]),
                W("Kestrel listens on port 6600", key="kestrel.port")]},

    {"id": "c-editor", "group": "control", "keep": 1, "query": "what is my editor setup for python",
     "writes": [W("My editor is vim", key="user.editor"), W("My editor setup for Python uses vim keybindings and the vim linter")]},
    {"id": "c-port-other-fact", "group": "control", "keep": 1, "query": "what port does the kestrel health check probe",
     "writes": [W("Kestrel listens on port 4400", key="kestrel.port"), W("The Kestrel health check probes port 4400 every minute"),
                W("Kestrel logs go to journald", key="kestrel.logs"), W("Kestrel logs go to a file", key="kestrel.logs")]},
    {"id": "c-city-unrelated-correction", "group": "control", "keep": 1, "query": "how long is jon's commute",
     "writes": [W("Jon lives in Denver"), W("Jon's commute in Denver is a 20 minute bike ride"),
                W("Standup is at 9am"), W("Actually standup is at 10am, not 9am")]},
    {"id": "c-derived-live", "group": "control", "keep": 1, "query": "where do we store backups",
     "writes": [W("Our cloud provider is AWS", key="infra.cloud"),
                W("We store backups in S3 buckets with weekly lifecycle rules", derived_from=[0])]},
    {"id": "c-later-dependent", "group": "control", "keep": 3, "query": "what port does the kestrel health check probe",
     "writes": [W("Kestrel listens on port 4400", key="kestrel.port"), W("Kestrel listens on port 6600", key="kestrel.port"),
                W("Kestrel exposes metrics too"), W("The Kestrel health check probes port 6600 every minute")]},
]


def run_case(case: dict, store_kwargs: dict | None = None) -> dict:
    with tempfile.TemporaryDirectory() as td:
        now = [1_700_000_000.0]
        store = MemoryStore(Path(td) / "downstream.db", embedder=None, reranker=None, clock=lambda: now[0],
                            **(store_kwargs or {}))
        try:
            ids = []
            for i, write in enumerate(case["writes"]):
                now[0] += 60.0
                kwargs = {"scope": "bench"}
                if write.get("key"):
                    kwargs["key"] = write["key"]
                if "replaces" in write:
                    kwargs["replaces"] = ids[write["replaces"]]
                if "derived_from" in write:
                    kwargs["meta"] = {"derived_from": [ids[j] for j in write["derived_from"]]}
                ids.append(store.remember(write["text"], **kwargs).id)
            now[0] += 60.0
            got = store.recall(case["query"], scope="bench", k=5, touch=False, explain=True)
            order = [m.id for m in got]
            top5 = [m.content for m in got]
            rank = {mid: i for i, mid in enumerate(order)}
            if case["group"] == "stale":
                fresh, stale = ids[case["fresh"]], ids[case["stale"]]
                passed = fresh in rank and rank[fresh] < rank.get(stale, 99)
            elif case["group"] == "two-hop":
                hit = next((m for m in got if m.id == ids[case["flag"]]), None)
                rev = (hit.why or {}).get("revised") if hit is not None else None
                passed = bool(rev) and rev["hops"] == case["hops"]
            else:
                passed = bool(order) and order[0] == ids[case["keep"]]
            return {"id": case["id"], "group": case["group"], "passed": passed, "top5": top5}
        finally:
            store.close()


def run(store_kwargs: dict | None = None) -> dict:
    results = [run_case(c, store_kwargs) for c in CASES]
    by_group: dict[str, dict[str, int]] = {}
    for r in results:
        g = by_group.setdefault(r["group"], {"n": 0, "passed": 0})
        g["n"] += 1
        g["passed"] += int(r["passed"])
    return {"n": len(results), "passed": sum(r["passed"] for r in results), "by_group": by_group,
            "failures": [r["id"] for r in results if not r["passed"]], "results": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", type=float, help="override Weights.revision (0 = before)")
    args = parser.parse_args(argv)
    kwargs = {}
    if args.revision is not None:
        from teresis.ranking import Weights
        kwargs["weights"] = Weights(revision=args.revision)
    summary = run(kwargs)
    for r in summary["results"]:
        if not r["passed"]:
            print(f"FAIL {r['id']} | {r['top5'][:3]}", file=sys.stderr)
    print(json.dumps({k: summary[k] for k in ("n", "passed", "by_group", "failures")}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
