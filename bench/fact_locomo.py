"""Separate, offline LoCoMo citation and category-5 rejection check (no generated answers)."""
from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from locomo import CAT_NAMES, parse_evidence, units_for_conv
from locomo_production_hybrid import PREFIX
from teresis.embed import FastEmbedEmbedder
from teresis.fact_reader import FactReader, LocalAnswerability
from teresis.mmap_store import MmapStore


def run(data, encoder, verifier):
    for ci, item in enumerate(data):
        units, _ = units_for_conv(item['conversation'])
        turns = {}
        with tempfile.TemporaryDirectory() as root, MmapStore(Path(root) / 'facts.teresis') as store:
            passages = [text for _, text, _ in units]
            for (turn, text, _), vector in zip(units, encoder.embed(passages), strict=True):
                turns[store.add(text, [vector], session=turn.split(':')[0])] = turn
            store.checkpoint()
            reader = FactReader(store, encoder=encoder, verifier=verifier)
            for qi, question in enumerate(item['qa']):
                category = int(question['category'])
                gold = sorted(parse_evidence(question.get('evidence') or [])) if category != 5 else []
                if category != 5 and (category not in CAT_NAMES or not gold):
                    continue
                query = question['question']
                lexical = store.hybrid(query, k=10)
                hybrid = store.hybrid(query, encoder.embed_query([query]), k=10)
                fact = reader.recall(query)
                if fact.id is not None and (not hybrid or fact.id != hybrid[0].id):
                    raise RuntimeError('verifier changed the winning document')
                yield dict(id=f'c{ci}_q{qi}', category=category, gold=gold,
                           lexical=turns[lexical[0].id] if lexical else None,
                           hybrid=turns[hybrid[0].id] if hybrid else None, fact=turns.get(fact.id))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('fixture', type=Path)
    ap.add_argument('--model', type=Path, required=True)
    ap.add_argument('--qa', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    args = ap.parse_args()
    raw = args.fixture.read_bytes()
    encoder = FastEmbedEmbedder(specific_model_path=str(args.model), query_prefix=PREFIX)
    rows = list(run(json.loads(raw), encoder, LocalAnswerability(args.qa)))
    summary = defaultdict(Counter)
    for row in rows:
        group = CAT_NAMES.get(row['category'], 'adversarial')
        for method in ('lexical', 'hybrid', 'fact'):
            key = f'{group}/{method}'
            summary[key]['total'] += 1
            if row[method] is None:
                summary[key]['empty'] += 1
            elif row[method] in row['gold']:
                summary[key]['correct'] += 1
            else:
                summary[key]['unsupported'] += 1
    with args.out.open('x') as f:
        json.dump(dict(sha256=hashlib.sha256(raw).hexdigest(), summary=summary, rows=rows), f)
    print(json.dumps(summary))


if __name__ == '__main__':
    main()
