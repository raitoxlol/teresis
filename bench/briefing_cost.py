"""What a briefing costs, against the two ways to get the same guarantee today. See briefing_protocol.md."""
from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path

import numpy as np
from agentic_suite import DEFAULT_SEED, DIM, _copy_and_sync, ensure_fixture, generic_hardware_info, pcts

from teresis.briefing import quote, render
from teresis.mmap_store import Evidence, MmapStore, Relation


def load(fixture):
    meta = json.loads((fixture / "meta.json").read_text())
    vectors = np.memmap(fixture / "vectors.f32", dtype=np.float32, mode="r", shape=(meta["total_vecs"], DIM))
    return meta, vectors, json.loads((fixture / "workload.json").read_text())


def build(path, fixture, vectors):
    with MmapStore(path) as store:
        with (fixture / "records.jsonl").open(encoding="utf-8") as rows:
            for i, row in enumerate(rows):
                content, key, session, source = json.loads(row)
                store.add(content, vectors[i:i + 1], key=key, session=session,
                          evidence=[Evidence(source, Relation.DERIVES)] if source else [])
        store.checkpoint()


def timed(samples, call):
    start = time.perf_counter()
    result = call()
    samples.append((time.perf_counter() - start) * 1000)
    return result


def latency(store, writer, n, vectors, queries, rng, rounds=100):
    out = {}
    for size in (20, 200, 2000):
        live = [i for i in rng.sample(range(1, n), size * 3) if not store.get(i).superseded_by]
        told = live[:size]
        agent = store.briefing(json.dumps(dict(
            format=1, synced=0, watched=0, fingerprint=0, told=[], absent=[], watches=[])))
        # Load the account directly; asking thousands of questions would measure search instead.
        state = json.loads(agent.save())
        agent.look("no.such.key")
        state = json.loads(agent.save())
        state["told"] = sorted([i, bool(store.get(i).stale_hops), state["synced"]] for i in told)
        state["absent"] = []
        agent = store.briefing(json.dumps(state))
        agent.sync()
        quiet, unrelated, changed, refetch, requery = [], [], [], [], []
        for r in range(rounds):
            timed(quiet, agent.sync)
            writer.add(f"unrelated status note {r}")
            if timed(unrelated, agent.sync).corrections:
                raise RuntimeError("unexpected correction")
            target = rng.choice([i for i, stands in agent.told().items() if stands])
            writer.add(f"replacement text {r}", replaces=target)
            update = timed(changed, agent.sync)
            if not any(c.told.id == target for c in update.corrections):
                raise RuntimeError("missing correction")
            ids = list(agent.told())
            timed(refetch, lambda: store.get_many(ids))
            q = queries[r % len(queries)]
            timed(requery, lambda: store.hybrid(q["text"], vectors[q["vec_idx"]:q["vec_idx"] + 1], 5))
        out[size] = {name: pcts(values) for name, values in dict(
            sync_quiet=quiet, sync_unrelated_commit=unrelated, sync_told_record_changed=changed,
            refetch_all_told=refetch, ask_again_hybrid=requery).items()}
    return out


def session(store, writer, vectors, workload, turns=40):
    """One question per turn; the workload's own writes land between turns."""
    agent = store.briefing()
    writes = [op for op in workload["interleaved"] if op["op"].startswith("write_")]
    order = random.Random(7).sample(range(len(workload["queries"])), turns)
    held, briefing, resend, append, corrections, stale_turns = {}, 0, 0, 0, 0, 0
    for turn, index in enumerate(order):
        for op in writes[turn * len(writes) // turns:(turn + 1) * len(writes) // turns]:
            source = op["derive_src"]
            writer.add(op["content"], vectors[op["vec_idx"]:op["vec_idx"] + 1], key=op["key"], session=op["session"],
                       evidence=[Evidence(source, Relation.DERIVES)] if source else [])
        q = workload["queries"][index]
        update = agent.ask(q["text"], vectors[q["vec_idx"]:q["vec_idx"] + 1], 5)
        corrections += len(update.corrections)
        briefing += len(render(update))
        append += sum(len(quote(node.content)) for node in update.fresh)
        held.update((node.id, node) for node in update.fresh)
        now = {c.now.id: c.now for c in update.corrections}
        stale_turns += bool([i for i in held if store.get(i).superseded_by or store.get(i).stale_hops])
        # To give the same guarantee without a briefing, every current record is sent again each turn.
        current = {i for i in {*held, *now} if not store.get(i).superseded_by and not store.get(i).stale_hops}
        resend += sum(len(quote(store.get(i).content)) for i in current)
    return dict(turns=turns, commits=len(writes), records_held=len(held), corrections=corrections,
                chars_briefing=briefing, chars_resend_current_each_turn=resend, chars_append_only_no_corrections=append,
                turns_with_outdated_records_if_append_only=stale_turns)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--scale", type=int, nargs="+", default=[50000, 250000])
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--fixture-dir", type=Path, required=True)
    ap.add_argument("--work-dir", type=Path, required=True)
    ap.add_argument("--seed-dir", type=Path, help="fast scratch directory for the untimed bulk load")
    ap.add_argument("--build-only", action="store_true")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    args.work_dir.mkdir(parents=True, exist_ok=True)
    report = dict(hardware=generic_hardware_info(args.work_dir), seed=args.seed, scales={})
    for n in args.scale:
        fixture = ensure_fixture(args.fixture_dir, n, args.seed)
        meta, vectors, workload = load(fixture)
        base, path = args.work_dir / f"briefing_base_{n}.teresis", args.work_dir / f"briefing_{n}.teresis"
        if not base.exists():
            partial = (args.seed_dir or args.work_dir) / f"partial_{n}.teresis"
            partial.unlink(missing_ok=True)
            build(partial, fixture, vectors)
            _copy_and_sync(partial, base)
            partial.unlink()
        if args.build_only:
            continue
        row = {}
        for name in ("latency", "session"):
            path.write_bytes(base.read_bytes())
            with MmapStore(path) as store, MmapStore(path) as writer:
                store.hybrid(workload["queries"][0]["text"])
                if name == "latency":
                    row[name] = latency(store, writer, n, vectors, workload["queries"], random.Random(args.seed))
                    opens = []
                    for commit in (n // 4, n // 2, n - 1, n):
                        timed(opens, lambda: store.rewind(commit))
                    row["rewind_open_ms"] = {f"{part}": round(ms, 1) for part, ms in
                                             zip(("25%", "50%", "newest-1", "newest"), opens)}
                else:
                    row[name] = session(store, writer, vectors, workload)
        path.unlink()
        report["scales"][n] = row
        print(json.dumps(row, indent=1), flush=True)
    if args.out:
        args.out.write_text(json.dumps(report, indent=1) + "\n")


if __name__ == "__main__":
    main()
