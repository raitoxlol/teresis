#!/usr/bin/env python3
"""LongMemEval_s retrieval, asked of the C++ and the Blood engine over the same
journals. No language model writes anything.

    taskset -c 0,1 python3 bench_lme.py CPP BLOOD --data longmemeval_s_cleaned.json

CPP and BLOOD are agent programs. One journal per question is written by the
real C++ Store, one record per user/assistant round (bench/compare.py's units,
at most 2,000 characters). Each question is asked
  - over MCP (memory_find: words, five records, no vectors), and
  - through the stdin search drivers, asking for 50 records: words, words and
    vector, and recall.
A session's place is where its first record appears (bench/compare.py).

Time per question over MCP is the whole process: start, open, one search,
exit. Through the drivers it is their own index-build plus query time.

Vectors are all-minilm through the local Ollama, two threads, taken from a
cache of earlier runs where it has them. --words-only skips them.

Finished questions are saved beside --out as .partial.jsonl. The same command
again skips them.

Exit codes: 0 every question answered alike, 1 some differ or a program failed.
Refusals that both engines give alike are counted and listed in the JSON.
"""
import argparse
import array
import hashlib
import json
import math
import os
import random
import shutil
import sqlite3
import statistics
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import bench_common as B
from bench_engines import Server, request, run_driver
from verify_search import ask

sys.path.insert(0, str(B.ROOT / 'bench'))
import compare as C  # noqa: E402

MODEL = 'all-minilm'
RECORDS = 50  # compare.py's TOPN.
ARMS = {'mcp memory_find': (None, False), 'words': (1, False), 'words + vector': (1, True), 'recall': (2, True)}


def key_of(text):
    return hashlib.sha256(f'{MODEL}::{text}'.encode('utf-8', 'replace')).hexdigest()


def vectors(texts, cache_path, earlier):
    """{text: float32 bytes}, embedding what neither cache holds."""
    mine = sqlite3.connect(cache_path)
    mine.execute('CREATE TABLE IF NOT EXISTS emb(k TEXT PRIMARY KEY, v BLOB)')
    caches = [mine] + [sqlite3.connect(f'file:{p}?mode=ro', uri=True) for p in earlier if Path(p).is_file()]
    out, missing = {}, []
    for text in texts:
        for cache in caches:
            row = cache.execute('SELECT v FROM emb WHERE k=?', (key_of(text),)).fetchone()
            if row:
                out[text] = row[0]
                break
        else:
            missing.append(text)
    print(f'vectors: {len(out)} from caches, {len(missing)} to embed', flush=True)
    start = time.time()
    for at in range(0, len(missing), 32):
        batch = missing[at:at + 32]
        body = json.dumps({'model': MODEL, 'input': batch, 'options': {'num_thread': 2}}).encode()
        reply = urllib.request.urlopen(urllib.request.Request(
            'http://127.0.0.1:11434/api/embed', body, {'Content-Type': 'application/json'}), timeout=600)
        for text, v in zip(batch, json.load(reply)['embeddings']):
            out[text] = array.array('f', v).tobytes()
            mine.execute('INSERT OR REPLACE INTO emb VALUES (?,?)', (key_of(text), out[text]))
        mine.commit()
        if at // 32 % 25 == 0:
            print(f'  embedded {at + len(batch)}/{len(missing)} in {time.time() - start:.0f} s', flush=True)
    return out, len(missing)


def metrics(sessions, gold):
    """compare.py's score, and recall_all@5."""
    out = C.score(sessions, gold)
    out['recall_all@5'] = float(gold <= set(sessions[:5]))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('cpp')
    ap.add_argument('blood')
    ap.add_argument('--data', required=True)
    ap.add_argument('--search-cpp')
    ap.add_argument('--search-blood')
    ap.add_argument('--maker')
    ap.add_argument('--limit', type=int, default=0, help='stratified subset (0 = every answerable question)')
    ap.add_argument('--words-only', action='store_true')
    ap.add_argument('--earlier-cache', action='append',
                    default=[str(Path.home() / 'Projects/teresis/.data/embed_cache_all-minilm.sqlite')])
    ap.add_argument('--plant-wrong', type=int, help="change Blood's answers for this question number, to see it caught")
    ap.add_argument('--out')
    args = ap.parse_args()
    scratch = B.scratch()
    bin_ = scratch / 'bin'
    args.cpp, args.blood = (str(Path(p).resolve()) for p in (args.cpp, args.blood))
    search = {'cpp': args.search_cpp or str(bin_ / 'search_cpp'), 'blood': args.search_blood or str(bin_ / 'search_blood')}
    maker = args.maker or str(bin_ / 'maker')

    data = json.loads(Path(args.data).read_text())
    questions = C.select(data, args.limit)
    del data
    units = [C.units_for(q) for q in questions]
    arms = {a: m for a, m in ARMS.items() if not (args.words_only and m[1])}
    vec, embedded = {}, 0
    if not args.words_only:
        texts = dict.fromkeys([t for u in units for _, t, _ in u] + [q['question'] for q in questions])
        vec, embedded = vectors(texts, scratch / 'embeddings.sqlite', args.earlier_cache)

    target = Path(args.out) if args.out else scratch / 'lme.json'
    partial = target.with_suffix('.partial.jsonl')  # One line per finished question.
    run = B.signature([args.cpp, args.blood, search['cpp'], search['blood'], maker], Path(args.data).stat().st_size,
                      [q['question_id'] for q in questions], args.words_only, args.plant_wrong)
    done, earlier_seconds = [], 0
    if partial.exists():
        lines = partial.read_text().splitlines()
        if lines and json.loads(lines[0]) == run:
            for line in lines[1:]:
                try:
                    done.append(json.loads(line))
                except ValueError:
                    break  # Cut off by a stop.
    partial.write_text(''.join(json.dumps(x) + '\n' for x in [run, *done]))
    if done:
        earlier_seconds = done[-1]['seconds']
        print(f'resuming after {len(done)} finished questions', flush=True)

    work = scratch / f'lme-{os.getpid()}'
    work.mkdir()
    (work / 'sealed').mkdir()
    (work / 'sealed' / 'j.agent').write_bytes(b'')
    (work / 'sealed').chmod(0o500)  # No C++ index beside the driver's journal.
    scores = {a: {'cpp': [], 'blood': []} for a in arms}
    times = {a: {'cpp': [], 'blood': []} for a in arms}
    differ = {a: [] for a in arms}
    errors, start, load = [], time.time() - earlier_seconds, B.load()

    def take(row):
        for arm in arms:
            for side in ('cpp', 'blood'):
                scores[arm][side].append(row['scores'][arm][side])
                times[arm][side].append(row['times'][arm][side])
        for arm in row['differ']:
            differ[arm].append(row['id'])
        errors.extend(row['errors'])

    for row in done:
        take(row)
    try:
        for number, (q, unit) in enumerate(zip(questions, units)):
            if number < len(done):
                continue
            row = {'id': q['question_id'], 'scores': {a: {} for a in arms}, 'times': {a: {} for a in arms},
                   'differ': [], 'errors': []}
            journal = work / 'j.agent'
            journal.unlink(missing_ok=True)
            (work / 'j.agent-index').unlink(missing_ok=True)
            keys, sids, seen = [], [], {}
            for sid, _, _ in unit:  # A session id can appear twice in one history.
                seen[sid] = seen.get(sid, 0) + 1
                keys.append(f'{sid}:{seen[sid]}'.encode())
                sids.append(sid)
            entries = [(k, t.encode('utf-8', 'replace'), vec.get(t, b'')) for k, (_, t, _) in zip(keys, unit)]
            model = b'' if args.words_only else MODEL.encode()
            B.make_journal(maker, journal, [B.write_op(entries[i:i + 4], model) for i in range(0, len(entries), 4)])
            gold = set(q['answer_session_ids'])
            session_of_key = {k.decode(): s for k, s in zip(keys, sids)}
            order = ('cpp', 'blood') if number % 2 == 0 else ('blood', 'cpp')  # A B B A

            # Over MCP. Time is the whole process: open, one search, exit.
            answers = {}
            for side in order:
                (work / 'j.agent-index').unlink(missing_ok=True)
                t = time.perf_counter()
                server = Server({'cpp': args.cpp, 'blood': args.blood}[side], journal)
                answers[side] = server.ask(request(1, 'memory_find', query=q['question']))
                server.close()
                row['times']['mcp memory_find'][side] = (time.perf_counter() - t) * 1000
            if args.plant_wrong == number:
                answers['blood'] = answers['blood'].replace(b'"keys": ["', b'"keys": ["planted-', 1)
            if answers['cpp'] != answers['blood']:
                row['differ'].append('mcp memory_find')
            for side in order:
                found = json.loads(answers[side])['result']
                if found.get('isError'):
                    row['errors'].append((q['question_id'], side, found['content'][0]['text']))
                    ranked = []
                else:
                    ranked = list(dict.fromkeys(session_of_key.get(k, k) for k in found['structuredContent']['keys']))
                row['scores']['mcp memory_find'][side] = metrics(ranked, gold)

            # Through the drivers. Record IDs count the entries from 1.
            body = journal.read_bytes()
            for arm, (mode, semantic) in arms.items():
                if mode is None:
                    continue
                stdin = work / 'driver.in'
                stdin.write_bytes(B.field(body) + ask(b'main', q['question'], RECORDS, 0,
                                                      vec[q['question']] if semantic else b'',
                                                      model if semantic else b'', mode))
                lines = {}
                for side in order:
                    command = [search[side]] + ([str(work / 'sealed' / 'j.agent')] if side == 'cpp' else [])
                    # The driver's own index-build and query times: the C++ one first copies the journal to disk.
                    lines[side], build, query = run_driver(command, stdin, work)[:3]
                    row['times'][arm][side] = build + query
                if args.plant_wrong == number and arm == 'words':
                    ids = lines['blood'].split()
                    lines['blood'] = b' '.join(ids[2:4] + ids[0:2] + ids[4:]) + b' \n'
                if lines['cpp'] != lines['blood']:
                    row['differ'].append(arm)
                for side in order:
                    words = lines[side].split()
                    if words[:1] in ([b'refused'], [b'invalid'], [b'unsupported']):
                        row['errors'].append((q['question_id'], side, lines[side].decode()))
                        words = []
                    ranked = list(dict.fromkeys(sids[int(i) - 1] for i in words[::2]))
                    row['scores'][arm][side] = metrics(ranked, gold)
            take(row)
            row['seconds'] = time.time() - start
            with open(partial, 'a') as saved:
                saved.write(json.dumps(row) + '\n')
            if (number + 1) % 25 == 0:
                print(f'{number + 1}/{len(questions)}  differ {sum(map(len, differ.values()))}  '
                      f'{time.time() - start:.0f} s  load {B.load():.1f}', flush=True)
    finally:
        (work / 'sealed').chmod(0o700)
        shutil.rmtree(work, ignore_errors=True)

    names = ['recall_any@5', 'recall_all@5', 'recall_all@10', 'ndcg@10']
    out = ['| ask | engine | recall_any@5 | recall_all@5 | recall_all@10 | NDCG@10 | ms/question median (p95) |'
           ' questions that differ |', '|---|---|---:|---:|---:|---:|---:|---:|']
    report = {'commit': B.git_head(), 'date': time.strftime('%Y-%m-%d %H:%M'), 'questions': len(questions),
              'seconds': time.time() - start, 'load': [load, B.load()], 'embedded_now': embedded,
              'argv': sys.argv[1:], 'arms': {}, 'errors': errors}
    for arm in arms:
        for side, engine in (('cpp', 'C++'), ('blood', 'Blood')):
            means = {m: 100 * statistics.mean(r[m] for r in scores[arm][side]) for m in names}
            ordered = sorted(times[arm][side])
            median, p95 = statistics.median(ordered), ordered[math.ceil(.95 * len(ordered)) - 1]
            shown = [f'{means[m]:.2f}' for m in names]
            if arm == 'mcp memory_find':  # Five records cannot say anything about ten.
                shown[2] = shown[3] = '—'
                means.pop('recall_all@10'), means.pop('ndcg@10')
            out.append(f'| {arm} | {engine} | ' + ' | '.join(shown) +
                       f' | {median:.1f} ({p95:.1f}) | {len(differ[arm])} |')
            report['arms'].setdefault(arm, {})[side] = {**means, 'ms_median': median, 'ms_p95': p95,
                                                        'differ': differ[arm]}
    target.write_text(json.dumps(report, indent=1))
    target.with_suffix('.md').write_text('\n'.join(out) + '\n')
    print('\n'.join(out))
    total = sum(map(len, differ.values()))
    print(f'\n{len(questions)} questions, {total} ranked results differ, {len(errors)} refusals, '
          f'{report["seconds"]:.0f} s. Wrote {target}')
    return 1 if total else 0


if __name__ == '__main__':
    sys.exit(main())
