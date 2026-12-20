"""Compare all answers and every changed proof on eight consecutive Debian snapshots."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import resource
import sys
import tempfile
from time import perf_counter_ns

from teresis.agent_store import AgentStore, Entry
from .packages import RELATIONS, SCOPE, native, snapshot

DAYS = tuple(f"2025020{i}" for i in range(1, 9))


def apply(db, day, before, after):
    keys = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    start = perf_counter_ns()
    for i in range(0, len(keys), 4096):
        block = [Entry(k, after.get(k, ""), erase=k not in after) for k in keys[i:i+4096]]
        revision = db.write(f"{day}/{i}", block).revision
    db.checkpoint()
    return revision, dict(keys_written=len(keys), import_checkpoint_ns=perf_counter_ns()-start)


def materialize(db, names, at, prior):
    start = perf_counter_ns()
    if prior is None:
        state = db.resolve_many(SCOPE, names, RELATIONS, at=at)
    else:
        state = db.refresh(prior, at=at)
    done = perf_counter_ns()
    answers = state.answers
    copied = perf_counter_ns()
    changes = state.changes
    end = perf_counter_ns()
    if state.revision != at or state.since != (prior.revision if prior is not None else None):
        raise ValueError("wrong snapshot")
    times = dict(call_ns=done-start, with_answers_ns=copied-start, copy_changes_ns=end-copied)
    return state, answers, changes, times


def proofs(db, names, at, answers):
    # Keep the fully serialized proof for an exact comparison of both
    # endpoints. The hash is only for publishing the replay check.
    result = {}
    digest = hashlib.sha256()
    for i, name in enumerate(names):
        value = native(db, name, at)
        if value[:2] != answers[name]:
            raise ValueError(f"single proof disagrees with SQL at position {i}")
        proof = json.dumps((name, value), separators=(",", ":")).encode()
        digest.update(proof)
        result[name] = proof
    return result, digest.hexdigest()


def check(db, names, at, answers, old, previous, index):
    current, digest = proofs(db, names, at, answers)
    changed = {k: answers[k] for k in names if current[k] != previous[k]}
    different = sum(answer != answers[k] for k, answer in old.answers.items())
    passes = []
    for i in range(3):
        times = {}
        toggles = (True, False) if (i+index) % 2 else (False, True)
        for incremental in toggles:
            base = old if incremental else None
            state, all_rows, delta, cost = materialize(db, names, at, base)
            if all_rows != answers or delta != (changed if incremental else answers):
                raise ValueError("incorrect answer or evidence change")
            if incremental:
                updated = state
            times["refresh" if incremental else "rebuild"] = cost
            del state, all_rows, delta
        passes.append(times)
    stats = dict(changed=len(changed), different_answers=different, sha256=digest, passes=passes)
    return updated, current, stats


def run(root, path):
    days = {}
    oracles = []
    records = {}
    with AgentStore(path) as db:
        for day in DAYS:
            new, oracle, _ = snapshot(root, day)
            if not oracles:
                names = sorted(oracle)
            at, cost = apply(db, day, records, new)
            records = new
            expected = {s: oracle.get(s, ("missing", None)) for s in names}
            days[day] = dict(at=at, outcomes=Counter(a[0] for a in expected.values()), **cost)
            oracles.append(expected)
    initial, final = days[DAYS[0]]["at"], days[DAYS[-1]]["at"]
    with AgentStore(path) as db:
        state, answers, changes, cost = materialize(db, names, initial, None)
        if changes != answers or answers != oracles[0]:
            raise ValueError("wrong initial answers")
        before, fingerprint = proofs(db, names, initial, answers)
        days[DAYS[0]].update(build=cost, sha256=fingerprint)
        first = before
        for i, day in enumerate(DAYS[1:], 1):
            state, before, stats = check(db, names, days[day]["at"], oracles[i], state, before, i)
            days[day].update(stats)
        last = db.resolve(SCOPE, names[0], RELATIONS).revision
        if db.compact(keep_revisions=last-initial+1) != initial:
            raise ValueError("unexpected compaction boundary")
    with AgentStore(path) as db:
        start = db.resolve_many(SCOPE, names, RELATIONS, at=initial)
        end = db.refresh(start, at=final)
        jump = {s: oracles[-1][s] for s in names if before[s] != first[s]}
        if (start.answers != oracles[0] or end.answers != oracles[-1] or end.changes != jump or
                proofs(db, names, initial, oracles[0])[0] != first or proofs(db, names, final, oracles[-1])[0] != before):
            raise ValueError("skipping revisions changed the result")
        del first, start
        # Worst case, kept outside the daily results. Every live record
        # is written again, even though the source data hasn't changed.
        at, cost = apply(db, "rewrite", {}, records)
    with AgentStore(path) as db:
        base = db.resolve_many(SCOPE, names, RELATIONS, at=final)
        _, _, control = check(db, names, at, oracles[-1], base, before, len(DAYS))
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return dict(subjects=len(names), days=days, jump_after_compaction=len(jump),
                rewrite=cost | control, peak_bytes=peak if sys.platform == "darwin" else 1024*peak)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("inputs", type=Path)
    cli.add_argument("scratch", type=Path)
    args = cli.parse_args()
    with tempfile.TemporaryDirectory(dir=args.scratch) as tmp:
        print(json.dumps(run(args.inputs, Path(tmp)/"builds.agent"), indent=2))
