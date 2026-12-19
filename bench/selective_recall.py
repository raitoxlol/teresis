"""Score the frozen selective-retrieval protocol. Requires a staged local encoder."""
from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from collections import defaultdict
from pathlib import Path

from teresis.embed import FastEmbedEmbedder, FastEmbedReranker
from cross_gate import CrossGate
from teresis.mmap_store import MmapStore
from teresis.fact_reader import FactReader, LocalAnswerability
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


def score_history(store, questions, negatives, vectors, rerank, seed, verifier):
    def encode(batch):
        return [vectors[q] for q in batch]

    class CachedEncoder:
        embed_query = staticmethod(encode)

    facts = FactReader(store, encoder=CachedEncoder(), verifier=verifier)
    if negatives:
        reader = EvidenceReader(store, encode_queries=encode, negatives=negatives, alpha=0.1)
        cross = CrossGate(store, encode, rerank, negatives, k=10, alpha=0.1)
    for kind, query, gold in questions:
        vector = [vectors[query]]
        methods = {'lexical': store.hybrid(query, k=10), 'dense': store.search(vector, k=10),
                   'hybrid': store.hybrid(query, vector, k=10)}
        ranks = {name: [hit.id for hit in hits] for name, hits in methods.items()}
        controls = {}
        if negatives:
            result = reader.recall(query, k=10)
            paired = cross.recall(query)
            ranks.update(selective=[h.id for h in result.hits], cross=paired.ranked, cross_selective=paired.selected)
            controls = dict(reason=result.reason, null_tail=result.null_tail, cross_null_tail=paired.null_tail)
        fact = facts.recall(query)
        ranks['fact'] = [fact.id] if fact.id else []
        if fact.id and ranks['fact'] != ranks['hybrid'][:1]:
            raise RuntimeError('unexpected winner change')
        yield dict(seed=seed, query=query, kind=kind, gold=gold, ranks=ranks, fact_reason=fact.reason, **controls)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan', type=Path)
    parser.add_argument('--model', required=True, type=Path)
    parser.add_argument('--reranker-cache', required=True, type=Path)
    parser.add_argument('--qa', required=True, type=Path)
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
    ranker = FastEmbedReranker(cache_dir=str(args.reranker_cache), local_files_only=True)
    verifier = LocalAnswerability(args.qa)
    rows = []
    for seed, history in histories.items():
        with tempfile.TemporaryDirectory() as root, MmapStore(Path(root) / 'test.teresis') as store:
            for e in history:
                if 'id' in e:
                    i = store.add(e['text'], [passages[e['text']]], key=e['key'], session=e['session'])
                    if i != e['id']:
                        raise RuntimeError('record IDs changed')
            store.checkpoint()
            rows.extend(score_history(store, queries(history, extra), extra['calibration'], vectors,
                                      ranker.rerank, seed, verifier))
    incident_bytes = Path(__file__).with_name('incident_questions.json').read_bytes()
    incident = json.loads(incident_bytes)
    tests = [('incident_positive', q, [i]) for i, q in enumerate(incident['positives'], 1)]
    tests.extend(('incident_negative', q, []) for q in incident['negatives'])
    texts = incident['calibration'] + [q for _, q, _ in tests]
    vectors = dict(zip(texts, encoder.embed_query(texts), strict=True))
    with tempfile.TemporaryDirectory() as root, MmapStore(Path(root) / 'incident.teresis') as store:
        docs = incident['documents']
        for doc, vector in zip(docs, encoder.embed(docs), strict=True):
            store.add(doc, [vector])
        store.checkpoint()
        rows.extend(score_history(store, tests, incident['calibration'], vectors, ranker.rerank, 'incident', verifier))
    transfer_bytes = Path(__file__).with_name('fact_transfer.json').read_bytes()
    transfer = json.loads(transfer_bytes)
    tests = [('transfer_positive', q, [i]) for i, (_, q, _) in enumerate(transfer, 1)]
    tests.extend(('transfer_negative', q, []) for _, _, q in transfer)
    texts = [q for _, q, _ in tests]
    vectors = dict(zip(texts, encoder.embed_query(texts), strict=True))
    with tempfile.TemporaryDirectory() as root, MmapStore(Path(root) / 'transfer.teresis') as store:
        docs = [d for d, _, _ in transfer]
        for doc, vector in zip(docs, encoder.embed(docs), strict=True):
            store.add(doc, [vector])
        store.checkpoint()
        rows.extend(score_history(store, tests, [], vectors, ranker.rerank, 'transfer', verifier))
    summary = metrics(rows)
    with args.out.open('x') as f:
        json.dump(dict(plan=PLAN, questions=hashlib.sha256(probe_bytes).hexdigest(), model=encoder.name,
                       incidents=hashlib.sha256(incident_bytes).hexdigest(), reranker=ranker.name,
                       transfer=hashlib.sha256(transfer_bytes).hexdigest(),
                       qa=hashlib.sha256((args.qa / 'model.onnx').read_bytes()).hexdigest(),
                       summary=summary, rows=rows), f, allow_nan=False)
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
