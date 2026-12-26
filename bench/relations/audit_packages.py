"""Read package timings, verify counts and compare proof digests without a native build."""
import argparse
import json
from pathlib import Path
from statistics import median

DEFAULTS = Path(__file__).resolve().parents[1]/"results"/"relations"


def results(folder):
    single = json.loads((folder/"packages.json").read_text())
    week = json.loads((folder/"refresh.json").read_text())
    if list(single) != ["20250201", "20250208"] or list(week["days"]) != [f"2025020{i}" for i in range(1, 9)]:
        raise ValueError("missing or reordered archive")
    for item in single.values():
        cases = sum(item["outcomes"].values())
        if (len(item["passes"]) != 3 or any(p["queries"] != cases for p in item["passes"]) or
                item["reread"]["queries"] != cases or item["reread"]["sha256"] != item["passes"][0]["sha256"]):
            raise ValueError("incomplete proof replay")
    n = week["subjects"]
    days = list(week["days"].values())
    if (n != sum(single["20250201"]["outcomes"].values()) or
            any(sum(item["outcomes"].values()) != n for item in days) or
            not 0 <= week["jump_after_compaction"] <= n or week["rewrite"]["different_answers"]):
        raise ValueError("invalid history")
    for item in [*days[1:], week["rewrite"]]:
        if not 0 <= item["different_answers"] <= item["changed"] <= n or len(item["passes"]) != 3:
            raise ValueError("invalid change count")
        for trial in item["passes"]:
            for method in ("refresh", "rebuild"):
                t = trial[method]
                if not (0 < t["call_ns"] <= t["with_answers_ns"] and t["copy_changes_ns"] > 0):
                    raise ValueError("invalid timing")
    return single, week


def signatures(single, week):
    for day, run in single.items():
        yield day, run["outcomes"], run["edited"], run["added"], run["deleted"], run["live"]
        yield [r["sha256"] for r in [*run["passes"], run["reread"]]]
    yield week["subjects"], week["jump_after_compaction"]
    for day, run in (week["days"] | {"rewrite": week["rewrite"]}).items():
        yield day, run["sha256"], run["keys_written"], run.get("outcomes"), run.get("changed"), run.get("different_answers")


def report(root, replay=None):
    single, week = results(root)
    if replay and list(signatures(single, week)) != list(signatures(*results(replay))):
        raise ValueError("proofs or changes did not reproduce")
    for day, item in single.items():
        print(day, item["outcomes"])
        for key in ("separate", "native"):
            ns = list(zip(*(x[key]["ns"] for x in item["passes"]), strict=True))
            print(key, "µs p50 p95 p99", *[round(median(t)/1000, 2) for t in ns],
                  "per second", median(x[key]["per_second"] for x in item["passes"]))
    print("initial build ms", week["days"]["20250201"]["build"]["with_answers_ns"]/1e6,
          "whole process peak MiB", round(week["peak_bytes"]/2**20, 1))
    print("day, evidence changed, answer changed, rebuild ms, refresh ms (both with full Python result)")
    daily = list(week["days"].items())[1:]
    for name, item in [*daily, ("rewrite", week["rewrite"])]:
        times = [median(p[k]["with_answers_ns"] for p in item["passes"]) for k in ("rebuild", "refresh")]
        print(name, item["changed"], item["different_answers"], *[round(t/1e6, 2) for t in times])
    print("total checks", len(daily)*week["subjects"], "changed", sum(x["changed"] for _, x in daily),
          "different answers", sum(x["different_answers"] for _, x in daily))
    print("21 daily trials, median ms, call alone, call with full Python result, copying changes alone")
    for method in ("rebuild", "refresh"):
        runs = [p[method] for _, x in daily for p in x["passes"]]
        print(method, *[round(median(t[k] for t in runs)/1e6, 3)
                        for k in ("call_ns", "with_answers_ns", "copy_changes_ns")])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", nargs="?", type=Path, default=DEFAULTS)
    cli.add_argument("--replay", type=Path)
    args = cli.parse_args()
    report(args.root, args.replay)
