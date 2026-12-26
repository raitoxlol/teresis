"""Compare bounded evidence lists. Only the grader sees answer annotations."""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import tempfile
from time import perf_counter_ns
import zipfile

if __package__:
    from .passages import BUDGET, K, normalize, read, squad
else:
    from passages import BUDGET, K, normalize, read, squad


@dataclass
class Question:
    qid: str
    kind: str
    query: str
    support: set
    sources: set
    target: str | list | None = None
    absent: bool = False
    body: dict | None = None
    intervals: list | None = None


def longmem_rows(path, large):
    if not large:
        yield from read(path, 'd6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442')
        return
    import ijson

    with path.open('rb') as f:
        if hashlib.file_digest(f, 'sha256').hexdigest() != '9d79e5524794a2e6900a3aa9cb7d9152c5a3e8319c9a87c25494ba1eacee495f':
            raise ValueError('unexpected corpus revision')
    with path.open('rb') as f:
        yield from ijson.items(f, 'item', use_float=True)


def longmem(path, large=False):
    for r in longmem_rows(path, large):
        docs, groups, support, sources, body = [], [], set(), set(), {}
        sessions = zip(r['haystack_dates'], r['haystack_sessions'], r['haystack_session_ids'], strict=True)
        for group, (date, turns, sid) in enumerate(sessions):
            if sid in r['answer_session_ids']:
                sources.add(group)
            for t in turns:
                if t.get('has_answer'):
                    support.add(len(docs))
                    body[len(docs)] = len(f'{date} {t["role"]}: '.encode())
                docs.append(f'{date} {t["role"]}: {t["content"]}')
                groups.append(group)
        qid = r['question_id']
        yield docs, groups, [Question(qid, r['question_type'], r['question'], support, sources,
                                      normalize(r['answer']), qid.endswith('_abs'), body)]


def meetings(path):
    with zipfile.ZipFile(path) as archive:
        files = sorted(p for p in archive.namelist() if '/data/ALL/test/' in p and p.endswith('.json'))
        raw = [archive.read(p) for p in files]
    if hashlib.sha256(b''.join(raw)).hexdigest() != '88234fc3b72a77988bc530e3521e89cb31d28c9e9d8da891878fd746929fab45':
        raise ValueError('unexpected meeting transcripts')
    for filename, data in zip(files, raw, strict=True):
        meeting = json.loads(data)
        docs = [f'{t["speaker"]}: {t["content"]}' for t in meeting['meeting_transcripts']]
        tasks = []
        for i, q in enumerate(meeting['specific_query_list']):
            spans = [(int(a), int(b)) for a, b in q['relevant_text_span']]
            if not spans or not all(0 <= a <= b < len(docs) for a, b in spans):
                raise ValueError('invalid interval')
            tasks.append(Question(f'{Path(filename).stem}_{i}', 'meeting', q['query'], set(), set(),
                                  intervals=spans))
        yield docs, [0]*len(docs), tasks


def fiqa(path):
    with path.open('rb') as f:
        if hashlib.file_digest(f, 'sha256').hexdigest() != '32c7df99ed21252fdfb2cf3f5673502a8d245ee0c44c4a133570d92ce2b3ad02':
            raise ValueError('unexpected post corpus')
    with zipfile.ZipFile(path) as archive:
        docs, ids = [], {}
        with archive.open('fiqa/corpus.jsonl') as f:
            for post in map(json.loads, f):
                ids[post['_id']] = len(docs)
                docs.append(post['text'] or ' ')
        with archive.open('fiqa/queries.jsonl') as f:
            queries = {r['_id']: r['text'] for r in map(json.loads, f)}
        gold = defaultdict(set)
        with archive.open('fiqa/qrels/test.tsv') as f:
            next(f)
            for line in f:
                qid, record, score = line.decode().split()
                if int(score) > 0:
                    gold[qid].add(ids[record])
    if len(gold) != 648 or len(docs) != len(ids):
        raise ValueError('incomplete post corpus')
    tasks = [Question(qid, 'post', queries[qid], support, support) for qid, support in gold.items()]
    yield docs, list(range(len(docs))), tasks


def hotpot(path):
    import pyarrow.parquet as pq

    with path.open('rb') as f:
        if hashlib.file_digest(f, 'sha256').hexdigest() != 'c20b638ca82b21d04fe12e14ff417ad05153d4d215a65de54497fca4e972f7c6':
            raise ValueError('unexpected corpus revision')
    for r in pq.read_table(path).to_pylist():
        docs, groups, ids = [], [], {}
        titles = r['context']['title']
        for group, (title, sentences) in enumerate(zip(titles, r['context']['sentences'], strict=True)):
            for n, sentence in enumerate(sentences):
                ids[title, n] = len(docs)
                docs.append(f'{title}: {sentence}')
                groups.append(group)
        facts = r['supporting_facts']
        support = {ids.get(pair, -1) for pair in zip(facts['title'], facts['sent_id'], strict=True)}
        sources = {titles.index(title) if title in titles else -1 for title in facts['title']}
        yield docs, groups, [Question(r['id'], r['type'], r['question'], support, sources)]


def locomo(path):
    from locomo import CAT_NAMES, parse_evidence, units_for_conv

    data = read(path, '79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4')
    for ci, r in enumerate(data):
        units, _ = units_for_conv(r['conversation'])
        ids = {key: i for i, (key, _, _) in enumerate(units)}
        sessions = {}
        groups = [sessions.setdefault(key.split(':')[0], len(sessions)) for key, _, _ in units]
        tasks = []
        for qi, q in enumerate(r['qa']):
            kind = CAT_NAMES.get(int(q['category']))
            gold = parse_evidence(q.get('evidence', []))
            if kind and gold:
                support = {ids.get(key, -1) for key in gold}
                sources = {groups[i] if i >= 0 else -1 for i in support}
                tasks.append(Question(f'c{ci}_q{qi}', kind, q['question'], support, sources))
        yield [text for _, text, _ in units], groups, tasks


def span_tasks(path):
    for docs, tasks in squad(path):
        yield docs, list(range(len(docs))), [Question(qid, 'span', q, gold, gold, spans)
                                             for qid, q, gold, spans, _ in tasks]


def choose(pool, groups, sizes, mode, k=K, budget=BUDGET):
    if not pool:
        return []
    taken = [pool[0][0]]
    counts = Counter([groups[taken[0]]])
    share = budget // min(k, len(pool))

    def utility(item):
        i, score = item
        seen = counts[groups[i]]
        if mode == 'distinct':
            return not seen, score
        if mode in ('cost', 'both'):
            score *= math.sqrt(min(1, share / sizes[i]))
        if mode in ('diverse', 'both'):
            score /= 1 + seen
        return score

    while len(taken) < min(k, len(pool)):
        i, _ = max((hit for hit in pool if hit[0] not in taken), key=utility)
        taken.append(i)
        counts[groups[i]] += 1
    return taken


def expand(doc, start, length, limit):
    # Consume remaining space around the original span without splitting UTF-8.
    lo = min(max(0, start - (limit - length)//2), len(doc) - limit)
    hi = lo + limit
    while lo < start and doc[lo] & 192 == 128:
        lo += 1
    while hi < len(doc) and doc[hi] & 192 == 128:
        hi -= 1
    return lo, hi-lo


def excerpts(selector, docs, query, ordered, fill=False, budget=BUDGET):
    limits = [0] * len(ordered)
    left = len(ordered)
    for size, pos in sorted((len(docs[i]), pos) for pos, i in enumerate(ordered)):
        limits[pos] = min(size, budget // left)
        budget -= limits[pos]
        left -= 1
    windows = selector.windows(query, ordered, limits)
    return [(i, *expand(docs[i], a, n, limit)) if fill else (i, a, n)
            for i, (a, n), limit in zip(ordered, windows, limits, strict=True) if n]


def controls(db, selector, docs, sizes, groups, query, dataset, budgets):
    # Reconstruct the rejected policies outside the product. The native
    # default must agree with the reference selector at each budget.
    pool = [(h.id-1, h.score) for h in db.recall(query, k=50)]
    for n, (k, budget) in enumerate(budgets):
        suffix = f'_{k}_{budget}' if n else ''
        ordered = [i for i, _ in pool[:k]]
        yield 'current' + suffix, k, budget, excerpts(selector, docs, query, ordered, budget=budget)
        ids = choose(pool, groups, sizes, 'cost', k, budget)
        yield 'cost' + suffix, k, budget, excerpts(selector, docs, query, ids, budget=budget)
    if dataset in ('lme', 'hotpot', 'locomo', 'squad'):
        ordered = [i for i, _ in pool[:K]]
        yield 'fill', K, BUDGET, excerpts(selector, docs, query, ordered, fill=True)
    if dataset in ('lme', 'hotpot', 'locomo'):
        plain = [h.id-1 for h in db.search(query, k=K)]
        yield 'bm25', K, BUDGET, excerpts(selector, docs, query, plain)
        for mode in ('distinct', 'diverse', 'both'):
            ids = choose(pool, groups, sizes, mode)
            yield mode, K, BUDGET, excerpts(selector, docs, query, ids)


def contains(q, groups, i, doc, start=0, length=None):
    if groups[i] not in q.sources or q.absent or q.target is None:
        return False
    end = len(doc) if length is None else start + length
    if isinstance(q.target, list):
        return any(start <= a and b <= end for a, b in q.target)
    return bool(q.target.strip()) and q.target in normalize(doc[start:end].decode())


def whole_words(doc, start, end):
    """Exclude a clipped prefix or suffix of a word from supplementary grading."""
    text = doc[start:end].decode().casefold()
    if re.search(r'\w\Z', doc[:start].decode().casefold()):
        text = re.sub(r'^\w+', '', text)
    if re.match(r'\w', doc[end:].decode().casefold()):
        text = re.sub(r'\w+\Z', '', text)
    return normalize(text)


def grade(q, docs, groups, hits, k=K, budget=BUDGET):
    selected = {i for i, _, _ in hits}
    if len(hits) > k or len(hits) != len(selected) or sum(n for _, _, n in hits) > budget:
        raise ValueError('invalid result')
    for i, start, size in hits:
        if not (0 <= i < len(docs) and 0 <= start < start+size <= len(docs[i])):
            raise ValueError('invalid slice')
        docs[i][start:start+size].decode()
    complete = {i for i, _, n in hits if n == len(docs[i])}
    result = dict(windows=hits)
    if q.absent:
        return result
    if q.intervals:
        reached = [any(a <= i <= b for i in selected) for a, b in q.intervals]
        result.update(any=any(reached), all=all(reached))
        return result
    result.update(any=bool(q.support & selected), all=q.support <= selected, intact=q.support <= complete,
                  sources=q.sources <= {groups[i] for i in selected})
    if q.target is not None:
        result.update(hit=any(contains(q, groups, i, docs[i], a, n) for i, a, n in hits),
                      full=any(contains(q, groups, i, docs[i]) for i in selected))
    if q.body is not None:
        result['strict'] = any(q.target in whole_words(docs[i], max(a, q.body[i]), a+n)
                               for i, a, n in hits if i in q.body and a+n > q.body[i])
    return result


def native_pair(db, query, docs, k, budget, reverse):
    results = {}
    for prefer in (reverse, not reverse):
        started = perf_counter_ns()
        hits = db.passages(query, k=k, budget=budget, prefer_complete=prefer)
        us = (perf_counter_ns()-started)//1000
        windows = []
        for h in hits:
            i = h.id - 1
            if h.source_bytes != len(docs[i]) or not docs[i].startswith(h.text.encode(), h.offset):
                raise ValueError('unfaithful passage')
            windows.append((i, h.offset, len(h.text.encode())))
        results['complete' if prefer else 'current'] = (windows, us)
    # Both sides of these comparisons receive at least 192 bytes per slot.
    # Tiny caller budgets can omit hits when a UTF-8 character cannot fit.
    current, complete = results['current'][0], results['complete'][0]
    for rank, (old, new) in enumerate(zip(current, complete, strict=True)):
        i, _, before = old
        j, _, after = new
        if i != j and (not rank or before == len(docs[i]) or after != len(docs[j])):
            raise ValueError('unprotected match or incomplete replacement')
        if before == len(docs[i]) and old != new:
            raise ValueError('lost complete record')
    return results


def run(source, dataset):
    from teresis.agent_store import AgentStore, Entry
    from _coverage_focus import Selector

    budgets = [(K, BUDGET)]
    if dataset in ('lme', 'lme-m', 'locomo'):
        budgets.extend([(5, 960), (5, 4096), (10, 4096)])
    elif dataset in ('meetings', 'fiqa'):
        budgets.append((5, 4096))
    for batch, (texts, groups, tasks) in enumerate(source):
        docs = [s.encode() for s in texts]
        sizes = [len(d) for d in docs]
        selector = Selector(texts)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'study.agent'
            with AgentStore(path) as db:
                db.write('seed', [Entry(f'{g}/{i}', s) for i, (g, s) in
                                  enumerate(zip(groups, texts, strict=True))])
                db.checkpoint()
            with AgentStore(path) as db:
                for pos, q in enumerate(tasks):
                    if not q.absent and not q.intervals and (not q.support or not q.sources):
                        raise ValueError('missing evidence labels')
                    methods = {}
                    for n, (k, budget) in enumerate(budgets):
                        pair = native_pair(db, q.query, docs, k, budget, bool((batch+pos+n) % 2))
                        for name, (windows, us) in pair.items():
                            label = f'{name}_{k}_{budget}' if n else name
                            methods[label] = dict(grade(q, docs, groups, windows, k, budget), us=us)
                    alternatives = controls(db, selector, docs, sizes, groups, q.query, dataset, budgets)
                    for name, k, budget, windows in alternatives:
                        if name in methods:
                            if methods[name]['windows'] != windows:
                                raise ValueError(f'prototype mismatch for {name}')
                        else:
                            methods[name] = grade(q, docs, groups, windows, k, budget)
                    yield dict(id=q.qid, kind=q.kind, group=batch, absent=q.absent, support=sorted(q.support),
                               anywhere=any(contains(q, groups, i, d) for i, d in enumerate(docs)), methods=methods)


def report(path):
    with (gzip.open if path.suffix == '.gz' else open)(path, 'rt') as stream:
        data = list(map(json.loads, stream))
    if len({x['id'] for x in data}) != len(data):
        raise ValueError('duplicate question IDs')
    rows = [x for x in data if not x['absent']]
    print('answerable', len(rows), 'abstention', len(data)-len(rows),
          'anywhere', sum(x['anywhere'] for x in rows), 'missing', sum(-1 in x['support'] for x in rows))
    for method in rows[0]['methods']:
        _, separator, limits = method.partition('_')
        reference = 'current' + separator + limits
        def counts(metric):
            pairs = Counter((x['methods'][reference][metric], x['methods'][method][metric]) for x in rows)
            return f'{metric} {pairs[1,1]+pairs[0,1]} (+{pairs[0,1]}/-{pairs[1,0]})'
        times = sorted(x['methods'][method].get('us', 0) for x in rows)
        metrics = [counts(m) for m in ('any', 'all', 'intact', 'sources', 'hit', 'strict', 'full')
                   if m in rows[0]['methods'][method]]
        if any(times):
            metrics.append('us ' + '/'.join(str(times[math.ceil(len(times)*p)-1]) for p in (.5, .95)))
        print(method, *metrics)
        if 'strict' in rows[0]['methods'][method]:
            # Diagnostic only. Question categories never enter the selector.
            intact = [x for x in rows if x['methods'][method]['intact']]
            missing = sum(not x['methods'][method]['all'] for x in rows)
            absent = Counter(x['kind'] for x in intact if not x['anywhere'])
            print('  missing turns', missing, 'clipped only', len(rows)-missing-len(intact),
                  'intact without literal reference', sum(absent.values()), dict(sorted(absent.items())))


if __name__ == '__main__':
    corpora = {'lme': longmem, 'lme-m': lambda path: longmem(path, large=True), 'hotpot': hotpot,
               'locomo': locomo, 'squad': span_tasks, 'meetings': meetings, 'fiqa': fiqa}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=[*corpora, 'report'])
    parser.add_argument('path', type=Path)
    args = parser.parse_args()
    if args.action == 'report':
        report(args.path)
    else:
        expected = {'lme': 500, 'lme-m': 500, 'locomo': 1536, 'squad': 10570,
                    'hotpot': 7405, 'meetings': 244, 'fiqa': 648}
        seen = set()
        for row in run(corpora[args.action](args.path), args.action):
            if row['id'] in seen:
                raise ValueError('duplicate question ID')
            seen.add(row['id'])
            print(json.dumps(row, separators=(',', ':')), flush=True)
        if len(seen) != expected[args.action]:
            raise ValueError('incomplete run')
