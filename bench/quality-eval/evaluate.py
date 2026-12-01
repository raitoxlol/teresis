"""Offline preparation for the completed LoCoMo experiment. See README.md."""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / 'src'))
from omnimemeval_prepare import prepare, load_prompts, read_pinned, LOCOMO_SHA256, PROMPT_SHA256

DATA = Path('/home/nuc/Projects/teresis/.data/locomo10.json')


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


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['prepare'])
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    prepare_all(args.output)
