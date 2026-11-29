"""Frozen disjoint LoCoMo comparison. Outputs are exclusive-create; no retries."""
import argparse
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / 'src'))
from omnimemeval_prepare import prepare, load_prompts, read_pinned, LOCOMO_SHA256, PROMPT_SHA256

DATA = Path('/home/nuc/Projects/teresis/.data/locomo10.json')
ANSWER = 'gpt-4.1-mini-2025-04-14'
JUDGE = 'gpt-4o-mini-2024-07-18'


def prepare_all(out):
    selection = json.loads((HERE / 'selection.json').read_text())['selection']
    if len(selection) != 100 or len({(r['sample_id'], r['qa_index']) for r in selection}) != 100:
        raise ValueError('selection must have 100 unique questions')
    data = json.loads(read_pinned(DATA, LOCOMO_SHA256))
    prompts = load_prompts(HERE / 'prompts-pinned.py')
    rows = []
    for sample in data:
        selected = {r['qa_index'] for r in selection if r['sample_id'] == sample['sample_id']}
        if selected:
            start = time.monotonic()
            rows.extend(prepare(sample, prompts, len(selected), 20, selected))
            print(sample['sample_id'], len(selected), round(time.monotonic() - start, 2), flush=True)
    if {(r['sample_id'], r['qa_index'], r['category']) for r in rows} != {(r['sample_id'], r['qa_index'], r['category']) for r in selection}:
        raise ValueError('selection mismatch')
    with out.open('x') as f:
        json.dump({'dataset_sha256': LOCOMO_SHA256, 'prompt_sha256': PROMPT_SHA256,
                   'selection_sha256': hashlib.sha256((HERE / 'selection.json').read_bytes()).hexdigest(),
                   'judge_system_prompt': prompts['JUDGE_SYSTEM_PROMPT'], 'judge_prompt': prompts['JUDGE_PROMPT'],
                   'top_k': 20, 'rows': rows}, f, ensure_ascii=False, indent=2)


def score(prepared, output):
    sys.path.insert(0, '/home/nuc/.local/share/hermes-agent-stable')
    from agent.credential_pool import load_pool
    entry = load_pool('openai-api').choose()
    if not entry:
        raise RuntimeError('No configured OpenAI route')
    source = json.loads(prepared.read_text())
    if len(source['rows']) != 100:
        raise ValueError('wrong question count')
    def call(model, messages):
        payload = {'model': model, 'messages': messages, 'temperature': 0}
        request = urllib.request.Request('https://api.openai.com/v1/chat/completions',
            data=json.dumps(payload).encode(), headers={'Authorization': 'Bearer ' + entry.runtime_api_key,
                                                        'Content-Type': 'application/json'})
        start = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=90) as r:
                response = json.load(r)
        except urllib.error.HTTPError as exc:
            try:
                error = json.loads(exc.read()).get('error', {})
                error = {k: error.get(k) for k in ('type', 'code', 'message')}
            except Exception:
                error = {}
            raise RuntimeError(f'HTTP {exc.code}: {error}') from None
        if response.get('model') != model:
            raise ValueError('model mismatch: ' + str(response.get('model')))
        return {'request': payload, 'response': response, 'latency_seconds': time.monotonic() - start}
    with output.open('x') as f:
        for row in source['rows']:
            record = {'sample_id': row['sample_id'], 'qa_index': row['qa_index'], 'status': 'failed'}
            try:
                record['answer'] = call(ANSWER, row['answer_messages'])
                content = record['answer']['response']['choices'][0]['message']['content']
                messages = [{'role': 'system', 'content': source['judge_system_prompt']},
                            {'role': 'user', 'content': source['judge_prompt'].format(question=row['question'],
                                golden_answer=row['gold_answer'], response=content)}]
                record['judge'] = call(JUDGE, messages)
                text = record['judge']['response']['choices'][0]['message']['content']
                labels = re.findall(r'"label"\s*:\s*"(CORRECT|WRONG)"', text, re.I)
                if len(labels) != 1:
                    raise ValueError('judge label not uniquely parseable')
                record.update(status='scored', label=labels[0].upper())
            except Exception as exc:
                record['error'] = str(exc)
            f.write(json.dumps(record, ensure_ascii=False) + '\n')
            f.flush()
            print(row['sample_id'], row['qa_index'], record['status'], record.get('label', ''), record.get('error', ''), flush=True)
            if record['status'] != 'scored':
                raise RuntimeError('Stopped on first failure; output retained')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['prepare', 'score'])
    parser.add_argument('output', type=Path)
    parser.add_argument('--prepared', type=Path)
    args = parser.parse_args()
    if args.action == 'prepare':
        prepare_all(args.output)
    else:
        if args.prepared is None:
            parser.error('--prepared required for score')
        score(args.prepared, args.output)
