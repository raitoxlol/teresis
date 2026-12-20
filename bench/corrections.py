"""Correction and look-alike retrieval benchmark."""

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


def _case(id: str, group: str, writes: list[str], query: str,
          must_contain: list[str] | None = None, must_not_contain: list[str] | None = None,
          **extra) -> dict:
    return {
        "id": id,
        "writes": writes,
        "query": query,
        "must_contain": must_contain or [],
        "must_not_contain": must_not_contain or [],
        "group": group,
        **extra,
    }


CASES = [
    _case("value-port", "value", ["Kestrel listens on port 4400", "Kestrel listens on port 6600"], "what port does kestrel listen on", ["6600"], ["4400"]),
    _case("value-editor", "value", ["My editor is vim", "My editor is now helix"], "what is my editor", ["helix"], ["vim"]),
    _case("value-city", "value", ["I live in Paris", "I moved to Lisbon, I live in Lisbon now"], "where do i live", ["lisbon"], ["paris"]),
    _case("value-db", "value", ["Atlas uses Postgres", "Atlas uses SQLite"], "what database does atlas use", ["sqlite"], ["postgres"]),
    _case("value-python", "value", ["The CI uses Python 3.11", "The CI uses Python 3.12"], "what python version does ci use", ["3.12"], ["3.11"]),
    _case("value-deploy-day", "value", ["We deploy on Mondays", "We deploy on Thursdays"], "what day do we deploy", ["thursday"], ["monday"]),

    _case("negation-fridays-pos-neg", "negation", ["We deploy on Fridays", "We do not deploy on Fridays"], "do we deploy on fridays", ["not"], [], top1_is_last=True),
    _case("negation-fridays-neg-pos", "negation", ["We do not deploy on Fridays", "We deploy on Fridays"], "do we deploy on fridays", ["deploy"], [], top1_is_last=True),
    _case("negation-coffee-pos-neg", "negation", ["I drink coffee", "I don't drink coffee"], "do i drink coffee", ["don't"], [], top1_is_last=True),
    _case("negation-coffee-neg-pos", "negation", ["I don't drink coffee", "I drink coffee"], "do i drink coffee", ["coffee"], [], top1_is_last=True),
    _case("negation-redis-pos-neg", "negation", ["The staging cluster has a Redis cache", "The staging cluster has no Redis cache"], "does the staging cluster have a redis cache", ["no"], [], top1_is_last=True),
    _case("negation-redis-neg-pos", "negation", ["The staging cluster has no Redis cache", "The staging cluster has a Redis cache"], "does the staging cluster have a redis cache", ["redis"], [], top1_is_last=True),
    _case("negation-meetings-pos-neg", "negation", ["I take meetings before 10am", "I never take meetings before 10am"], "do i take meetings before 10am", ["never"], [], top1_is_last=True),
    _case("negation-meetings-neg-pos", "negation", ["I never take meetings before 10am", "I take meetings before 10am"], "do i take meetings before 10am", ["meetings"], [], top1_is_last=True),

    _case("interjection-api-key", "interjection", ["The API key rotates every 30 days", "No, it rotates every 90 days"], "how often does the api key rotate", ["90"], [], top1_is_last=True),
    _case("interjection-floor", "interjection", ["The office is on floor 3", "No, floor 5"], "what floor is the office on", ["5"], [], top1_is_last=True),
    _case("interjection-lunch", "interjection", ["Lunch is at noon", "Actually lunch is at 1pm"], "when is lunch", ["1pm"], [], top1_is_last=True),
    _case("interjection-repo", "interjection", ["The repo is on GitHub", "No, the repo is on GitLab"], "where is the repo hosted", ["gitlab"], [], top1_is_last=True),

    _case("keyed-editor", "keyed", ["My editor is vim", "My editor is now helix"], "what is my editor", ["helix"], ["vim"], key="user.editor"),
    _case("keyed-port", "keyed", ["Kestrel listens on port 4400", "Kestrel listens on port 6600"], "what port does kestrel listen on", ["6600"], ["4400"], key="app.port"),
    _case("keyed-city", "keyed", ["I live in Paris", "I moved to Lisbon, I live in Lisbon now"], "where do i live", ["lisbon"], ["paris"], key="user.city"),
    _case("keyed-standup", "keyed", ["Team standup is at 9am", "Team standup is at 10am"], "when is team standup", ["10am"], ["9am"], key="team.standup"),

    _case("lookalike-dark-mode", "lookalike", ["Alice prefers dark mode", "Bob prefers dark mode"], "what theme does alice prefer", ["alice"], [], second_query="what theme does bob prefer"),
    _case("lookalike-port", "lookalike", ["Kestrel listens on port 6600", "Falcon listens on port 6600"], "what port does kestrel listen on", ["kestrel"], [], second_query="what port does falcon listen on"),
    _case("lookalike-friday-deploys", "lookalike", ["We deploy web on Fridays", "We deploy mobile on Fridays"], "when do we deploy web", ["web"], [], second_query="when do we deploy mobile"),
    _case("lookalike-drinks", "lookalike", ["I drink coffee in the morning", "I drink tea in the evening"], "what do i drink in the morning", ["coffee"], [], second_query="what do i drink in the evening"),
    _case("lookalike-databases", "lookalike", ["The staging cluster uses Postgres", "The production cluster uses Postgres"], "what database does the staging cluster use", ["staging"], [], second_query="what database does the production cluster use"),
    _case("lookalike-python-builds", "lookalike", ["Python 3.12 runs CI", "Python 3.12 runs docs builds"], "what runs ci", ["ci"], [], second_query="what runs docs builds"),
    _case("lookalike-sam-meetings", "lookalike", ["Meeting with Sam on Monday", "Meeting with Sam on Tuesday"], "meeting with sam monday", ["monday"], [], second_query="meeting with sam tuesday"),
    _case("lookalike-office-desks", "lookalike", ["Lisbon office has 12 desks", "Paris office has 12 desks"], "how many desks does the lisbon office have", ["lisbon"], [], second_query="how many desks does the paris office have"),
]


def _contains(text: str, needle: str) -> bool:
    return needle.casefold() in text.casefold()


def run_case(case: dict) -> dict:
    with tempfile.TemporaryDirectory() as td:
        now = [1_700_000_000.0]
        store = MemoryStore(Path(td) / "corrections.db", embedder=None, reranker=None, clock=lambda: now[0])
        try:
            for i, write in enumerate(case["writes"]):
                if i:
                    now[0] += 60.0
                kwargs = {"scope": "bench"}
                if case.get("key"):
                    kwargs["key"] = case["key"]
                store.remember(write, **kwargs)
            recalled = store.recall(case["query"], scope="bench", k=5, touch=False)
            top_contents = [m.content for m in recalled]
            top1 = top_contents[0] if top_contents else ""

            if case["group"] == "lookalike":
                second_recalled = store.recall(case["second_query"], scope="bench", k=5, touch=False)
                second_contents = [m.content for m in second_recalled]
                passed = case["writes"][0] in top_contents and case["writes"][1] in second_contents
                detail = {
                    "first_in_top5": case["writes"][0] in top_contents,
                    "second_in_second_query_top5": case["writes"][1] in second_contents,
                }
            else:
                must_ok = bool(top1) and all(_contains(top1, s) for s in case["must_contain"])
                forbidden = [s for s in case["must_not_contain"] if any(_contains(c, s) for c in top_contents)]
                passed = must_ok and not forbidden
                detail = {"must_ok": must_ok, "forbidden_found": forbidden}
                if case.get("top1_is_last"):
                    detail["top1_is_last"] = top1 == case["writes"][-1]
                    passed = passed and detail["top1_is_last"]

            return {
                "id": case["id"],
                "group": case["group"],
                "passed": passed,
                "top1": top1,
                "top5": top_contents,
                **detail,
            }
        finally:
            store.close()


def run(cases: list[dict] | None = None) -> dict:
    cases = CASES if cases is None else cases
    results = [run_case(case) for case in cases]
    by_group: dict[str, dict[str, int]] = {}
    for case, result in zip(cases, results):
        group = by_group.setdefault(case["group"], {"n": 0, "passed": 0})
        group["n"] += 1
        group["passed"] += int(result["passed"])
    return {
        "n": len(results),
        "passed": sum(1 for r in results if r["passed"]),
        "by_group": by_group,
        "failures": [r["id"] for r in results if not r["passed"]],
        "results": results,
    }


def print_table(summary: dict) -> None:
    print(f"{'case':34} {'group':13} pass  top1", file=sys.stderr)
    for result in summary["results"]:
        print(f"{result['id']:34} {result['group']:13} {str(result['passed']):5} {result['top1']}", file=sys.stderr)
    print(f"passed {summary['passed']}/{summary['n']}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="write JSON summary here instead of stdout")
    args = parser.parse_args(argv)
    summary = run()
    print_table(summary)
    public = {k: summary[k] for k in ("n", "passed", "by_group", "failures")}
    text = json.dumps(public, indent=2, sort_keys=True) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text)
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
