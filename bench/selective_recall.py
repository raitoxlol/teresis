"""Score the frozen selective-retrieval protocol. Requires a staged local encoder."""
from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from collections import defaultdict
from pathlib import Path

from teresis.embed import FastEmbedEmbedder
from teresis.mmap_store import MmapStore
from similarity_gate import EvidenceReader

PLAN = 'c71e18996c1c0af5d786e757bdf9cd9c44a322bf6a1905d93152dc57d781ebf1'
PREFIX = 'Represent this sentence for searching relevant passages: '
LABELS = ('release branch', 'build runner', 'study cohort', 'analysis method', 'meeting venue', 'travel preference')


def queries(events, extra):
    literals = {}
    for event in events:
        if event['day'] != 365 or 'kind' not in event:
            continue
        if event['kind'] == 'literal':
            literals[event['query']] = event['gold']
        yield event['kind'], event['query'], event['gold']
    for project in sorted({q.split()[0] for q in literals}):
        for template in extra['related_negatives']:
            yield 'related_negative', template.format(project=project), []
        for label, template in zip(LABELS, extra['additional_positives'], strict=True):
            yield 'additional_positive', template.format(project=project), literals[f'{project} {label}']


def metrics(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row['kind']].append(row)
    summary = {}
    for kind, group in groups.items():
        per_method = {}
        for method in group[0]['ranks']:
            counts = defaultdict(int)
            for row in group:
                ids = row['ranks'][method]
                gold = set(row['gold'])
                if not gold:
                    counts['false_accept'] += bool(ids)
                else:
                    counts['correct_first'] += bool(ids) and ids[0] in gold
                    counts['any'] += bool(gold.intersection(ids))
                    counts['all'] += gold.issubset(ids)
                    counts['false_reject'] += not ids
                    counts['wrong_nonempty'] += bool(ids) and not gold.intersection(ids)
            per_method[method] = dict(n=len(group), **counts)
        summary[kind] = per_method
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan', type=Path)
    parser.add_argument('--model', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    raw = args.plan.read_bytes()
    if hashlib.sha256(raw).hexdigest() != PLAN:
        parser.error('expected the frozen opaque-key plan from #139')
    probe_bytes = Path(__file__).with_name('evidence_questions.json').read_bytes()
    extra = json.loads(probe_bytes)
    histories = defaultdict(list)
    for event in map(json.loads, raw.splitlines()):
        histories[event['seed']].append(event)
    encoder = FastEmbedEmbedder(specific_model_path=str(args.model), query_prefix=PREFIX)
    # Encode every distinct string once, not once per repetition. No labels,
    # keys, result scores or document IDs are inputs to either encoder.
    contents = sorted({e['text'] for h in histories.values() for e in h if 'id' in e})
    passages = dict(zip(contents, encoder.embed(contents), strict=True))
    texts = sorted(set(extra['calibration']) | {q for h in histories.values() for _, q, _ in queries(h, extra)})
    vectors = dict(zip(texts, encoder.embed_query(texts), strict=True))
    rows = []
    for seed, history in histories.items():
        with tempfile.TemporaryDirectory() as root, MmapStore(Path(root) / 'test.teresis') as store:
            for e in history:
                if 'id' in e:
                    i = store.add(e['text'], [passages[e['text']]], key=e['key'], session=e['session'])
                    if i != e['id']:
                        raise RuntimeError('record IDs changed')
            store.checkpoint()
            reader = EvidenceReader(store, encode_queries=lambda batch: [vectors[q] for q in batch],
                                    negatives=extra['calibration'], alpha=0.1)
            for kind, query, gold in queries(history, extra):
                vector = [vectors[query]]
                result = reader.recall(query, k=10)
                methods = {'lexical': store.hybrid(query, k=10), 'dense': store.search(vector, k=10),
                           'hybrid': store.hybrid(query, vector, k=10), 'selective': result.hits}
                ranks = {name: [hit.id for hit in hits] for name, hits in methods.items()}
                rows.append(dict(seed=seed, query=query, kind=kind, gold=gold, ranks=ranks,
                                 reason=result.reason, null_tail=result.null_tail))
    summary = metrics(rows)
    with args.out.open('x') as f:
        json.dump(dict(plan=PLAN, questions=hashlib.sha256(probe_bytes).hexdigest(), model=encoder.name,
                       summary=summary, rows=rows), f, allow_nan=False)
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
