"""Offline paired lexical evidence retrieval. Does not generate or judge answers."""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sqlite3
import tempfile
from collections import defaultdict
from contextlib import closing
from pathlib import Path

if __package__:
    from .memory_lifetime import score
else:
    from memory_lifetime import score


def cases(dataset, data):
    if dataset == 'locomo':
        from fair_eval_offline import workload
        for i, (units, _, qa) in enumerate(workload(data)):
            yield str(i), [(turn, text) for turn, text, _ in units], qa
    else:
        for item in data:
            qid = item['question_id']
            units = []
            for sid, session in zip(item['haystack_session_ids'], item['haystack_sessions'], strict=True):
                content = '\n'.join(f"{turn['role']}: {turn['content']}" for turn in session)
                units.append((sid, content))
            gold = [] if qid.endswith('_abs') else sorted(set(item['answer_session_ids']))
            if not gold and not qid.endswith('_abs'):
                raise ValueError('missing LongMemEval judgments')
            yield qid, units, [(qid, item['question_type'], item['question'], gold)]


def compare(root, units, questions):
    from teresis.mmap_store import MmapStore
    from teresis.text import tokens

    sizes = {doc: len(text.split()) for doc, text in units}
    if not units or len(sizes) != len(units):
        raise ValueError('empty corpus or duplicate document ID')
    with MmapStore(root / 'native.teresis') as native, closing(sqlite3.connect(root / 'fts.db')) as db:
        db.execute("CREATE VIRTUAL TABLE docs USING fts5(text, tokenize='porter unicode61')")
        ids = {}
        for doc, text in units:
            # IDs and relevance labels are never included in either index.
            i = native.add(text)
            ids[i] = doc
            db.execute('INSERT INTO docs(rowid,text) VALUES (?,?)', (i, text))
        db.commit()
        native.checkpoint()
        for qid, category, query, gold in questions:
            words = tokens(query) or tokens(query, keep_stopwords=True)
            match = ' OR '.join(f'"{w}"' for w in words if w.isalnum())
            sql = 'SELECT rowid FROM docs WHERE docs MATCH ? ORDER BY bm25(docs),rowid LIMIT 10'
            fts = [ids[i] for i, in db.execute(sql, (match,))] if match else []
            mapped = [ids[h.id] for h in native.hybrid(query, k=10)]
            rankings = {'fts5': fts, 'native': mapped}
            yield dict(id=qid, category=category, gold=gold, missing_gold=sorted(set(gold) - sizes.keys()),
                       rankings=rankings, metrics={k: score(gold, v, sizes) for k, v in rankings.items()})


def paired(rows):
    # Paired cluster bootstrap. Keep all queries from a conversation together.
    groups = defaultdict(lambda: defaultdict(list))
    for row in rows:
        for metric, native in row['metrics']['native'].items():
            groups[metric][row['group']].append((native, row['metrics']['fts5'][metric]))
    result = {}
    for metric, clusters in groups.items():
        totals = [(sum(a for a, _ in pairs), sum(b for _, b in pairs), len(pairs)) for pairs in clusters.values()]
        n = sum(c for _, _, c in totals)
        a, b = (sum(t[i] for t in totals) / n for i in (0, 1))
        ci = None
        if len(totals) >= 5:
            rng = random.Random(86420)
            draws = []
            for _ in range(2000):
                sample = rng.choices(totals, k=len(totals))
                draws.append(sum(x - y for x, y, _ in sample) / sum(c for _, _, c in sample))
            draws.sort()
            ci = [draws[49], draws[1949]]
        result[metric] = dict(native=a, fts5=b, difference=a - b, paired95=ci, queries=n, clusters=len(totals))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', choices=['locomo', 'longmemeval'])
    parser.add_argument('data', type=Path)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    raw = args.data.read_bytes()
    rows = []
    for group, units, questions in cases(args.dataset, json.loads(raw)):
        with tempfile.TemporaryDirectory(dir=args.work) as root:
            rows.extend(dict(group=group, **row) for row in compare(Path(root), units, questions))
    if not rows or len({r['id'] for r in rows}) != len(rows):
        raise ValueError('empty evaluation or repeated question IDs')
    summary = {'all': paired(rows)}
    if args.dataset == 'locomo':
        summary['conversations_5_to_9'] = paired([r for r in rows if 5 <= int(r['group']) <= 9])
    with args.out.open('x') as f:
        json.dump(dict(dataset=args.dataset, sha256=hashlib.sha256(raw).hexdigest(),
                       summary=summary, rows=rows), f, allow_nan=False)
    print(json.dumps(summary['all'], indent=2))


if __name__ == '__main__':
    main()
