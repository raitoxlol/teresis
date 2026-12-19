"""Paired review evaluation. See review_protocol.md for the frozen policy."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from locomo import CAT_NAMES, parse_evidence, units_for_conv
from selective_recall import PLAN, PREFIX, queries
from teresis.embed import FastEmbedEmbedder
from teresis.fact_reader import FactReader, LocalAnswerability
from teresis.mmap_store import MmapStore

HERE = Path(__file__).parent


class Trace:
    """Keep model spans in memory for the no-promotion counterfactual only."""
    def __init__(self, model):
        self.model = model
        self.checked = []

    def span(self, question, passage):
        answer = None
        try:
            answer = self.model.span(question, passage)
            return answer
        finally:
            self.checked.append((passage, ' '.join(answer.split()) if answer else None))


def evaluate(store, encoder, verifier, label, question, gold, kind, names=None, old=None):
    trace = Trace(verifier)
    reader = FactReader(store, encoder=encoder, verifier=trace)
    result = reader.review(question)
    direct = store.hybrid(question, encoder.embed_query([question]), k=10)
    if result.ranked_ids != tuple(h.id for h in direct) or result.decision == 'collection_changed':
        raise RuntimeError('ranking changed')
    ranking = [names[i] if names else i for i in result.ranked_ids]
    winner = ranking[0] if ranking else None
    original = winner if trace.checked and trace.checked[0][1] else None
    if old is not None and (old['hybrid'] != winner or old['fact'] != original or old['gold'] != gold):
        raise RuntimeError(f'baseline changed at {label}')
    citation = result.citation_id
    if citation is not None and (citation != result.ranked_ids[0] or original is None):
        raise RuntimeError('review promoted unchecked evidence')
    reviewed = winner if citation is not None else None
    rescue = reviewed
    if result.reason == 'alternative_only' and len(trace.checked) == 3:
        (_, _), (a, first), (b, second) = trace.checked
        if first and first == second and a != b:
            rescue = ranking[1]
    return dict(id=label, kind=kind, gold=gold, ranking=ranking, hybrid=winner, fact=original,
                reviewed=reviewed, rescue=rescue, decision=result.decision, reason=result.reason)


def synthetic(plan, encoder, verifier):
    raw = plan.read_bytes()
    if hashlib.sha256(raw).hexdigest() != PLAN:
        raise ValueError('wrong frozen plan')
    histories = defaultdict(list)
    for event in map(json.loads, raw.splitlines()):
        histories[event['seed']].append(event)
    extra = json.loads((HERE / 'evidence_questions.json').read_text())
    contents = sorted({e['text'] for h in histories.values() for e in h if 'id' in e})
    passages = dict(zip(contents, encoder.embed(contents), strict=True))
    texts = sorted(set(extra['calibration']) | {q for h in histories.values() for _, q, _ in queries(h, extra)})
    vectors = dict(zip(texts, encoder.embed_query(texts), strict=True))
    with gzip.open(HERE / 'results/fact-ranks.json.gz') as f:
        previous = {(r['seed'], r['query']): r for r in json.load(f)['rows']}

    class Cached:
        def embed_query(self, batch):
            return [vectors[q] for q in batch]

    def check(store, seed, tests):
        for i, (kind, question, gold) in enumerate(tests):
            old = previous.pop((seed, question))
            ranks = old['ranks']
            row = evaluate(store, Cached(), verifier, f'{seed}-{i}', question, gold, kind)
            if (row['ranking'] != ranks['hybrid'] or row['gold'] != old['gold']
                    or ([row['fact']] if row['fact'] else []) != ranks['fact']):
                raise RuntimeError(f'baseline changed at {seed}-{i}')
            yield row

    for seed, events in histories.items():
        with tempfile.TemporaryDirectory() as root, MmapStore(Path(root) / 'data.teresis') as store:
            for e in events:
                if 'id' in e:
                    if store.add(e['text'], [passages[e['text']]], key=e['key'], session=e['session']) != e['id']:
                        raise RuntimeError('record IDs changed')
            store.checkpoint()
            yield from check(store, seed, queries(events, extra))
    for seed in ('incident', 'transfer'):
        if seed == 'incident':
            data = json.loads((HERE / 'incident_questions.json').read_text())
            docs, positive, negative = data['documents'], data['positives'], data['negatives']
            texts = data['calibration'] + positive + negative
        else:
            docs, positive, negative = map(list, zip(*json.loads((HERE / 'fact_transfer.json').read_text())))
            texts = positive + negative
        vectors = dict(zip(texts, encoder.embed_query(texts), strict=True))
        tests = [(seed + '_positive', q, [i]) for i, q in enumerate(positive, 1)]
        tests.extend((seed + '_negative', q, []) for q in negative)
        with tempfile.TemporaryDirectory() as root, MmapStore(Path(root) / 'data.teresis') as store:
            for doc, vec in zip(docs, encoder.embed(docs), strict=True):
                store.add(doc, [vec])
            store.checkpoint()
            yield from check(store, seed, tests)
    if previous:
        raise RuntimeError('incomplete synthetic replay')


def transfer(encoder, verifier):
    cases = json.loads((HERE / 'review_transfer.json').read_text())
    docs = [doc for case in cases for doc in case['passages']]
    with tempfile.TemporaryDirectory() as root, MmapStore(Path(root) / 'new.teresis') as store:
        for doc, vec in zip(docs, encoder.embed(docs), strict=True):
            store.add(doc, [vec])
        store.checkpoint()
        offset = 1
        for i, case in enumerate(cases):
            gold = [offset + j for j in case.get('gold', [])]
            yield evaluate(store, encoder, verifier, f'new-{i}', case['question'], gold,
                           'conflict' if case.get('conflict') else 'new_positive')
            if 'negative' in case:
                yield evaluate(store, encoder, verifier, f'new-{i}-neg', case['negative'], [], 'new_negative')
            offset += len(case['passages'])


def locomo(path, encoder, verifier):
    with gzip.open(HERE / 'results/fact-locomo-ranks.json.gz') as f:
        baseline = json.load(f)
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != baseline['sha256']:
        raise ValueError('wrong LoCoMo fixture')
    previous = {r['id']: r for r in baseline['rows']}
    for ci, item in enumerate(json.loads(raw)):
        units, _ = units_for_conv(item['conversation'])
        with tempfile.TemporaryDirectory() as root, MmapStore(Path(root) / 'turns.teresis') as store:
            turns = {}
            vectors = encoder.embed([text for _, text, _ in units])
            for (turn, text, _), vector in zip(units, vectors, strict=True):
                turns[store.add(text, [vector], session=turn.split(':')[0])] = turn
            store.checkpoint()
            for qi, q in enumerate(item['qa']):
                name = f'c{ci}_q{qi}'
                if name not in previous:
                    continue
                category = int(q['category'])
                gold = sorted(parse_evidence(q.get('evidence') or [])) if category != 5 else []
                yield evaluate(store, encoder, verifier, name, q['question'], gold,
                               CAT_NAMES.get(category, 'adversarial'), turns, previous.pop(name))
    if previous:
        raise RuntimeError('incomplete LoCoMo replay')


def summarize(rows):
    groups = defaultdict(Counter)
    for r in rows:
        counts = groups[r['kind']]
        counts['n'] += 1
        counts[r['decision']] += 1
        counts[r['reason']] += 1
        for method in ('hybrid', 'fact', 'reviewed', 'rescue'):
            if r[method] is not None:
                counts[method + ('_correct' if r[method] in r['gold'] else '_wrong')] += 1
    return groups


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for name in ('plan', 'locomo', 'model', 'qa', 'out'):
        ap.add_argument('--' + name, type=Path, required=True)
    args = ap.parse_args()
    encoder = FastEmbedEmbedder(specific_model_path=str(args.model), query_prefix=PREFIX)
    verifier = LocalAnswerability(args.qa)
    rows = []
    for cases in (transfer(encoder, verifier), synthetic(args.plan, encoder, verifier),
                  locomo(args.locomo, encoder, verifier)):
        rows.extend(cases)
        print(f'{len(rows)} rows validated', flush=True)
    with args.out.open('x') as f:
        json.dump(dict(summary=summarize(rows), rows=rows), f)


if __name__ == '__main__':
    main()
