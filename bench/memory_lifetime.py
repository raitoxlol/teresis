"""Freeze synthetic histories, then replay them against native v1 without an LLM."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import statistics
import tempfile
from collections import defaultdict
from pathlib import Path

VERSION = 1
DAYS = (1, 30, 180, 365)
PROJECTS = ('Birch', 'Larch', 'Juniper', 'Cedar', 'Maple', 'Aspen', 'Elm', 'Pine')
# Domain, stored label, alternate phrasing, values. Values overlap across projects.
FIELDS = (
    ('coding', 'release branch', 'where should patches land', ('stable', 'main', 'next', 'preview')),
    ('coding', 'build runner', 'machine for continuous integration', ('Linux', 'Darwin', 'Windows', 'FreeBSD')),
    ('research', 'study cohort', 'who participated in the experiment', ('students', 'teachers', 'artists', 'nurses')),
    ('research', 'analysis method', 'which statistical approach', ('bootstrap', 'regression', 'ANOVA', 'permutation')),
    ('assistant', 'meeting venue', 'where are we gathering', ('library', 'cafe', 'studio', 'office')),
    ('assistant', 'travel preference', 'how should I get there', ('train', 'bus', 'ferry', 'flight')),
)


def history(seed: int, per_day: int):
    """Generate all judgments from the event stream, never from search results."""
    rng = random.Random(seed)
    current, first, values = {}, {}, {}
    number = 0
    for day in range(1, DAYS[-1] + 1):
        # Give every project a starting state. Later edits favor a few busy projects.
        initial = [(p, f) for p in PROJECTS for f in range(len(FIELDS))] if day == 1 else []
        for i in range(len(initial) + per_day):
            number += 1
            if i < len(initial):
                project, field = initial[i]
            else:
                project = rng.choices(PROJECTS, weights=[1 / j for j in range(1, len(PROJECTS) + 1)])[0]
                field = rng.randrange(len(FIELDS))
            domain, label, _, options = FIELDS[field]
            key = f'{project}.{field}'
            session = f'{domain}-{day}-{i % 3}'
            if i >= len(initial) and rng.random() < 0.75:
                # Confusable plans, not authoritative updates or random filler.
                text = f'{project} discussed a possible {label} change to {rng.choice(options)}. No decision yet.'
                yield dict(day=day, id=number, text=text, key='', session=session)
                continue
            value = rng.choice([x for x in options if x != values.get(key)])
            values[key] = value
            current[key] = number
            first.setdefault(key, number)
            yield dict(day=day, id=number, text=f'{project} confirmed {label}: {value}.', key=key, session=session)
        if day not in DAYS:
            continue
        for project in PROJECTS:
            for f, (domain, label, paraphrase, _) in enumerate(FIELDS):
                key = f'{project}.{f}'
                for kind, phrase in [('literal', label), ('paraphrase', paraphrase)]:
                    yield dict(day=day, kind=kind, domain=domain, query=f'{project} {phrase}',
                               gold=[current[key]], key=key, original=first[key])
                if f % 2 == 0:
                    yield dict(day=day, kind='two_sources', domain=domain,
                               query=f'{project} {label} and {FIELDS[f + 1][1]}',
                               gold=[current[key], current[f'{project}.{f + 1}']])
            yield dict(day=day, kind='absent', domain='unknown',
                       query=f'{project} approved catering budget', gold=[])


def freeze(path: Path, seeds: list[int], per_day: int, opaque_keys: bool = False) -> str:
    if not seeds or len(set(seeds)) != len(seeds) or per_day < 1:
        raise ValueError('need unique seeds and positive events per day')
    digest = hashlib.sha256()
    with path.open('xb') as stream:
        for seed in seeds:
            for event in history(seed, per_day):
                if opaque_keys and event.get('key'):
                    event['key'] = hashlib.sha256(f"{seed}:{event['key']}".encode()).hexdigest()
                line = (json.dumps(dict(version=VERSION, seed=seed, **event), sort_keys=True) + '\n').encode()
                stream.write(line)
                digest.update(line)
    return digest.hexdigest()


def score(gold, ranking, sizes):
    if len(set(ranking)) != len(ranking) or len(set(gold)) != len(gold):
        raise ValueError('duplicate document in ranking or judgments')
    if not gold:
        return {'empty_at_10': float(not ranking)}
    hits = [i for i, doc in enumerate(ranking[:10], 1) if doc in gold]
    dcg = sum(1 / math.log2(i + 1) for i in hits)
    ideal = sum(1 / math.log2(i + 1) for i in range(1, min(10, len(gold)) + 1))
    # Fixed context budget. Count whole documents only, in retrieval order.
    used = useful = 0
    for doc in ranking[:10]:
        if used + sizes[doc] > 128:
            break
        used += sizes[doc]
        useful += int(doc in gold)
    return {
        **{f'recall_at_{k}': sum(i <= k for i in hits) / len(gold) for k in (1, 5, 10)},
        'all_at_10': float(len(hits) == len(gold)),
        'mrr_at_10': 1 / hits[0] if hits else 0.0,
        'ndcg_at_10': dcg / ideal,
        'evidence_per_128_words': useful,
    }


def summarize(rows):
    # Resample entire seed histories, not correlated queries within a history.
    grouped = defaultdict(lambda: defaultdict(list))
    for row in rows:
        for metric, value in row['metrics'].items():
            grouped[(row['day'], row['kind'], metric)][row['seed']].append(value)
    result = []
    for (day, kind, metric), seeds in sorted(grouped.items()):
        means = [statistics.fmean(v) for v in seeds.values()]
        interval = None
        if len(means) >= 5:
            rng = random.Random(86420)
            draws = sorted(statistics.fmean(rng.choices(means, k=len(means))) for _ in range(2000))
            interval = [draws[49], draws[1949]]
        result.append(dict(day=day, kind=kind, metric=metric, mean=statistics.fmean(means),
                           seed_means=means, bootstrap95=interval, queries=sum(map(len, seeds.values()))))
    return result


def replay(events, root: Path):
    from teresis.mmap_store import MmapStore

    path = root / 'mapped.teresis'
    sizes, heads, retired = {}, {}, set()
    measured_day = None
    counts = defaultdict(int)
    with MmapStore(root / 'live.teresis') as live, MmapStore(path) as writer:
        reader = None
        try:
            for event in events:
                if event['version'] != VERSION:
                    raise ValueError('incompatible plan')
                if 'id' in event:
                    key = event['key']
                    for store in (live, writer):
                        actual = store.add(event['text'], key=key, session=event['session'])
                        if actual != event['id']:
                            raise RuntimeError('unexpected record ID')
                    sizes[actual] = len(event['text'].split())
                    if key:
                        if key in heads:
                            retired.add(heads[key])
                        heads[key] = actual
                    continue
                counts[event['day']] += 1
                if measured_day != event['day']:
                    if reader is not None:
                        reader.close()
                    writer.checkpoint()
                    reader = MmapStore(path, read_only=True)
                    measured_day = event['day']
                def ranked(store):
                    return [(hit.id, hit.score) for hit in store.hybrid(event['query'], k=10)]
                reference = ranked(live)
                actual = ranked(reader)
                ids = [doc for doc, _ in actual]
                metrics = score(event['gold'], ids, sizes)
                failures = []
                if actual != reference:
                    failures.append('mapped_divergence')
                if retired.intersection(ids):
                    failures.append('retired_hit')
                if 'original' in event:
                    head = reader.lookup(event['key'])
                    resumed = reader.resume([event['original']]).goals[0][1]
                    if head != event['gold'][0]:
                        failures.append('wrong_head')
                    if resumed != event['gold'][0]:
                        failures.append('wrong_resume')
                yield dict(**event, ranking=actual, reference=reference, metrics=metrics, failures=failures)
            if counts != {day: 128 for day in DAYS}:
                raise ValueError('incomplete history')
        finally:
            if reader is not None:
                reader.close()


def evaluate(plan: Path, digest: str, work: Path, out: Path):
    from itertools import groupby
    rows, seen = [], []
    with plan.open('rb') as stream:
        check = hashlib.sha256()
        for block in iter(lambda: stream.read(1 << 20), b''):
            check.update(block)
        if check.hexdigest() != digest:
            raise ValueError('plan digest mismatch')
        stream.seek(0)
        for seed, events in groupby(map(json.loads, stream), key=lambda e: e['seed']):
            if seed in seen:
                raise ValueError('non-contiguous seed')
            seen.append(seed)
            with tempfile.TemporaryDirectory(dir=work) as root:
                rows.extend(replay(events, Path(root)))
    if not rows:
        raise ValueError('missing or incompatible judgments')
    failures = sum(bool(row['failures']) for row in rows)
    report = dict(plan_sha256=digest, seeds=seen, failed_queries=failures,
                  summary=summarize(rows), rows=rows)
    with out.open('x') as f:
        json.dump(report, f, allow_nan=False)
    print(f'{len(rows)} queries; {failures} invariant failures')
    return int(bool(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    create = commands.add_parser('freeze')
    create.add_argument('plan', type=Path)
    create.add_argument('--seeds', type=int, nargs='+', required=True)
    create.add_argument('--per-day', type=int, default=8)
    create.add_argument('--opaque-keys', action='store_true')
    run = commands.add_parser('run')
    run.add_argument('plan', type=Path)
    run.add_argument('--sha256', required=True)
    run.add_argument('--work', type=Path, required=True)
    run.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if args.action == 'freeze':
        print(freeze(args.plan, args.seeds, args.per_day, args.opaque_keys))
        return 0
    return evaluate(args.plan, args.sha256, args.work, args.out)


if __name__ == '__main__':
    raise SystemExit(main())
