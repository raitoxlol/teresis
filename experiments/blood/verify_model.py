#!/usr/bin/env python3
"""Compare the Blood model code and `--models` server with the C++ ones.

Usage: verify_model.py [SEED] [--models DIR] [--plant]

Needs model_check, model_reference, teresis-agent and agent_reference; README.md
says how to build them. Small made-up models cover the shapes, the words, broken
folders and whole MCP sessions. With --models, the folder that
`teresis agent-models` fills is used too. --plant breaks the Blood code one way
at a time, in copies of this folder, and expects a failure each time.

Tokens, names, errors, answers, journals and every bit of a vector or score must
be equal. Build the C++ model.cpp with Clang: GCC rounds a few steps elsewhere,
which moves the last digits of a vector.
"""
import argparse
import json
import math
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORDS = ('we ship the release from oslo every friday after tests pass port gateway host berlin moved to paris '
         'cafe naive user assistant where what when is it 8080 42 deploy key token budget meeting').split()
ODD = ['Café', 'naïve', 'İstanbul', 'ǅ', '한국어', '中文字', 'カタカナ', 'ﬁne', 'e\u0301', 'ß', 'Ω', '\u200b', '\u00a0', '\u3000',
       '—', '¿', '...', "don't", 'x' * 101, '\t', '\x01', '𝔘', '👩‍🚀', 'ो', 'ӂ', '\ufffd', 'AbC', '１２', 'ཀྵ', '\u0dda']


def text(rng, longest=60):
    out = []
    for _ in range(rng.choice([0, 1, 3, 8, 20, longest])):
        kind = rng.random()
        out.append(rng.choice(WORDS) if kind < .75 else rng.choice(ODD) if kind < .95 else
                   chr(rng.choice([rng.randrange(32, 0x3000), rng.randrange(0x3000, 0xd7ff), rng.randrange(0x10000, 0x323b0)])))
    return rng.choice([' ', ' ', '']).join(out)


def vocabulary(rng, chinese):
    pieces = ['[PAD]', '[UNK]', '[CLS]', '[SEP]', '[MASK]']
    pieces += list('abcdefghijklmnopqrstuvwxyz0123456789.,?!-—¿') + ['##' + c for c in 'abcdefghijklmnopqrstuvwxyz0123456789']
    pieces += WORDS + ['##ing', '##ed', '##ss', 'ω', '中', '文', '\u1112', '##\u1161', '##\u11ab', 'カ', '##タ']
    if chinese: pieces += [chr(0x4e00 + i) for i in range(3100)]
    pieces = list(dict.fromkeys(pieces))
    rest = pieces[4:]
    rng.shuffle(rest)
    return pieces[:4] + rest


def make(folder, rng, scoring, hidden=None, chinese=False, **config):
    """A folder with a random BERT of a random small shape."""
    folder.mkdir(parents=True)
    heads = rng.choice([1, 2, 4])
    hidden = hidden or rng.choice([8, 16, 24, 40, 64])
    words = vocabulary(rng, chinese)
    c = {'model_type': 'bert', 'hidden_act': 'gelu', 'hidden_size': hidden, 'num_attention_heads': heads,
         'intermediate_size': rng.choice([5, 16, 33, 96]), 'max_position_embeddings': rng.choice([8, 64, 300, 512]),
         'num_hidden_layers': rng.choice([1, 2, 3]), 'vocab_size': len(words), 'layer_norm_eps': rng.choice([1e-12, 1e-5, 0.001])}
    c.update(config)
    inner, prefix = c['intermediate_size'], rng.choice(['', 'bert.'])
    shapes = {'embeddings.word_embeddings.weight': (len(words), hidden),
              'embeddings.position_embeddings.weight': (c['max_position_embeddings'], hidden),
              'embeddings.token_type_embeddings.weight': (2, hidden)}
    def both(name, out, into=None):
        shapes[name + '.weight'] = (out, into) if into else (out,)
        shapes[name + '.bias'] = (out,)
    both('embeddings.LayerNorm', hidden)
    for i in range(c['num_hidden_layers']):
        at = f'encoder.layer.{i}.'
        for part in ('attention.self.query', 'attention.self.key', 'attention.self.value', 'attention.output.dense'):
            both(at + part, hidden, hidden)
        both(at + 'intermediate.dense', inner, hidden)
        both(at + 'output.dense', hidden, inner)
        both(at + 'attention.output.LayerNorm', hidden)
        both(at + 'output.LayerNorm', hidden)
    if scoring: both('pooler.dense', hidden, hidden)
    shapes = {prefix + name: shape for name, shape in shapes.items()}
    if scoring:
        shapes['classifier.weight'], shapes['classifier.bias'] = (1, hidden), (1,)
    header, data = {'__metadata__': {'format': 'pt'}}, bytearray()
    names = list(shapes)
    rng.shuffle(names)
    for name in names:
        n = math.prod(shapes[name])
        near = 1 if 'LayerNorm.weight' in name else 0
        blob = struct.pack(f'<{n}f', *(rng.gauss(near, .3) for _ in range(n)))
        header[name] = {'dtype': 'F32', 'shape': list(shapes[name]), 'data_offsets': [len(data), len(data) + len(blob)]}
        data += blob
    head = json.dumps(header).encode()
    head += b' ' * (-len(head) % 8)
    (folder / 'model.safetensors').write_bytes(struct.pack('<Q', len(head)) + head + data)
    (folder / 'config.json').write_text(json.dumps(c))
    (folder / 'vocab.txt').write_text(rng.choice(['\n', '\r\n']).join(words) + rng.choice(['', '\n']), newline='')
    if rng.random() < .6:
        (folder / '1_Pooling').mkdir()
        (folder / '1_Pooling' / 'config.json').write_text(json.dumps({'pooling_mode_mean_tokens': rng.random() < .7}))
    if rng.random() < .5: (folder / 'tokenizer_config.json').write_text('{"do_lower_case": true}')


def ask(program, folder, lines):
    done = subprocess.run([HERE / program, folder], input='\n'.join([*lines, '']).encode(), capture_output=True, timeout=300)
    return done.returncode, done.stdout.decode(), done.stderr.decode('utf-8', 'replace')


def compare(folder, lines, seen):
    with ThreadPoolExecutor(2) as pool:
        want, got = pool.map(lambda p: ask(p, folder, lines), ('model_reference', 'model_check'))
    # Why a text is not JSON has one name here and six in the C++.
    want = (*want[:2], re.sub('truncated JSON|invalid JSON escape|text after JSON|duplicate JSON key|JSON nested too deeply', 'invalid JSON', want[2]))
    assert want[0] == got[0] and want[2] == got[2], (folder, want[0], want[2], got[0], got[2][:500])
    if want[0]:
        seen[want[2].strip().split(folder.name)[0][:60]] += 1
        return
    a, b = want[1].splitlines(), got[1].splitlines()
    assert len(a) == len(b) == len(lines) + 1 and a[0] == b[0], (folder, a[0], b[0], len(a), len(b))
    for line, x, y in zip(lines, a[1:], b[1:]):
        assert x == y, (folder, line[:200], x[:200], y[:200])
        seen['equal lines'] += 1


def model_lines(rng, scoring, count):
    h = lambda s: s.encode().hex() or '-'
    out = [f'{kind} {h(text(rng, 400))}' for _ in range(count) for kind in 'tu']
    # Any bytes at all.
    out += ['t ' + (rng.randbytes(rng.randrange(1, 40)).hex()) for _ in range(count)]
    if scoring: out += [' '.join(['s', h(text(rng)), *(h(text(rng, 200)) for _ in range(5))]) for _ in range(count)]
    else: out += ['e ' + h(text(rng, 300)) for _ in range(count)]
    return out


def broken(folder, rng, seen):
    """One good folder, spoiled in one way at a time."""
    good = folder / 'good'
    make(good, rng, False, hidden=8, num_hidden_layers=1, max_position_embeddings=64)
    config = json.loads((good / 'config.json').read_text())
    weights = (good / 'model.safetensors').read_bytes()
    size = struct.unpack('<Q', weights[:8])[0]
    header, body = json.loads(weights[8:8 + size]), weights[8 + size:]
    first = next(n for n in header if n.endswith('query.weight'))
    def packed(head, tail=body):
        raw = head if isinstance(head, bytes) else json.dumps(head).encode()
        return struct.pack('<Q', len(raw)) + raw + tail
    def field(**change): return packed({**header, first: {**header[first], **change}})
    start, end = header[first]['data_offsets']
    put = lambda name, data: lambda at: (at / name).write_bytes(data)
    def link(name):
        def spoil(at):
            target = at / name
            if target.is_dir(): shutil.rmtree(target)
            else: target.unlink(missing_ok=True)
            target.symlink_to('nowhere')
        return spoil
    def pipe(at):
        (at / 'config.json').unlink()
        os.mkfifo(at / 'config.json')
    cases = [(lambda name: lambda at: (at / name).unlink())(n) for n in ('config.json', 'vocab.txt', 'model.safetensors')]
    cases += [link(n) for n in ('config.json', 'tokenizer_config.json', '1_Pooling', 'vocab.txt')] + [pipe]
    for change in ({'model_type': 'gpt'}, {'hidden_act': 'relu'}, {'position_embedding_type': 'relative'},
                   {'position_embedding_type': 'absolute'}, {'hidden_size': 12}, {'hidden_size': 8.0}, {'hidden_size': -8},
                   {'hidden_size': '8'}, {'hidden_size': None}, {'num_attention_heads': 3}, {'num_attention_heads': 0},
                   {'intermediate_size': 7}, {'intermediate_size': 10**15}, {'intermediate_size': 99999}, {'num_hidden_layers': 2},
                   {'num_hidden_layers': 0}, {'num_hidden_layers': 49}, {'max_position_embeddings': 7},
                   {'max_position_embeddings': 32}, {'vocab_size': 9}, {'layer_norm_eps': 0}, {'layer_norm_eps': -1},
                   {'layer_norm_eps': '1'}, {'layer_norm_eps': None}, {'layer_norm_eps': True}, {'layer_norm_eps': 1e-300},
                   {'layer_norm_eps': 1e39}, {'layer_norm_eps': 1}, {'extra': [{'deep': [1, 2.5e3, 'x\u00e9']}]}):
        cases.append(put('config.json', json.dumps({**config, **change}).encode()))
    cases += [put('config.json', x) for x in (b'', b'[]', b'{', b'{}', b'{"a":1,}', b'{} x', json.dumps(config).encode() + b'\n ',
                                              b'\xef\xbb\xbf' + json.dumps(config).encode(), b'{"a":01}', b'{"a":"\\q"}',
                                              json.dumps(config).encode()[:-1] + b',"model_type":"bert"}',
                                              json.dumps(config).encode()[:-1] + b',"x":[{"y":1,"\\u0079":2}]}',
                                              json.dumps(config).encode()[:-1] + b',"x":' + b'[' * 70 + b']' * 70 + b'}')]
    cases += [put('model.safetensors', x) for x in (
        b'', b'1234567', weights[:8], weights[:100], weights[:-1], weights[:-4], weights + b'1234', packed(b'{}'), packed(b'[]'),
        packed({k: v for k, v in header.items() if k != first}), field(dtype='F16'), field(shape=[8, 9]), field(shape=[64]),
        field(shape=[8, 0]), field(shape=[8, -8]), field(shape=[1 << 29, 8]), field(shape=[1 << 20, 1 << 20]), field(shape=[4, 16]),
        field(data_offsets=[start]), field(data_offsets=[start, end - 4]), field(data_offsets=[end, start]),
        field(data_offsets=[start, len(body) + 4]), packed({**header, 'more': {'dtype': 'F32', 'shape': [1], 'data_offsets': [0, 4]}}),
        packed({**header, 'more': {'dtype': 'F32', 'shape': [1], 'data_offsets': [end - 4, end]}}),
        packed({**header, 'more': {'dtype': 'F32', 'shape': [0], 'data_offsets': [0, 0]}}), packed({**header, 'more': {}}),
        packed(header, body[:start] + struct.pack('<f', math.nan) + body[start + 4:]),
        packed(header, body[:start] + struct.pack('<f', -math.inf) + body[start + 4:]),
        struct.pack('<Q', 2**63) + weights[8:], struct.pack('<Q', (16 << 20) + 1) + weights[8:])]
    words = (good / 'vocab.txt').read_text(encoding='utf-8').splitlines()
    def listed(w): return put('vocab.txt', '\n'.join(w).encode())
    cases += [listed(words[:-1]), listed(words + ['extra']), listed(words[:-1] + ['oslo']), listed(words[:-1] + ['']),
              *(listed([w if w != gone else 'gone' for w in words]) for gone in ('[UNK]', '[CLS]', '[SEP]'))]
    cases += [put('tokenizer_config.json', x) for x in (b'{"do_lower_case": false}', b'{"do_lower_case": 0}', b'{', b'{}')]
    lines = model_lines(rng, False, 2)
    jobs = []
    for i, spoil in enumerate(cases):
        at = folder / f'broken{i}'
        shutil.copytree(good, at)
        spoil(at)
        jobs.append(at)
    with ThreadPoolExecutor(4) as pool: list(pool.map(lambda at: compare(at, lines, seen), jobs))


# ---- Sessions

def session(program, db, args, messages):
    lines = [{'jsonrpc': '2.0', 'id': i, 'method': 'tools/call', 'params': {'name': name, 'arguments': given}}
             for i, (name, given) in enumerate(messages)]
    done = subprocess.run([HERE / program, '--db', db, '--session', 's', *args], capture_output=True, timeout=300,
                          input=''.join(json.dumps(m) + '\n' for m in lines).encode())
    return done.returncode, done.stdout, done.stderr


class Writer:
    """Tool calls that publish one key after another and ask in between."""
    def __init__(self, rng): self.rng, self.head, self.n, self.keys, self.short = rng, 0, 0, [], []

    def calls(self, writes, asks):
        out = []
        for _ in range(writes):
            # Pairs of lines, often a long one and its short answer: the reader
            # gets the start of the line before.
            if self.n % 2 == 0: self.thread = self.rng.choice(['chat/1:', 'chat/2:', 'notes#', 'plan-'])
            thread = self.thread
            key = self.rng.choice(self.keys) if self.keys and self.rng.random() < .15 else f'{thread}{self.n:03d}'
            body = self.rng.choice(['user: ', 'assistant: ', '']) + (text(self.rng, 80) or 'empty') + f' {self.n}'
            if self.rng.random() < .5: body = ' '.join(self.rng.choices(WORDS + ODD[:6], k=3 if self.n % 2 else self.rng.randrange(35, 70)))
            if self.n % 2 and len(body) < 60: self.short.append(body)
            if self.rng.random() < .2: body = 'user: ' + body + '\nassistant: ' + text(self.rng)
            out.append(('memory_read', {'request': f'r{self.n}', 'version': self.head, 'keys': [key]}))
            given = {'request': f'p{self.n}', 'receipt': self.head + 1, 'key': key, 'text': body, 'inputs': []}
            out.append(('memory_publish', given))
            if self.rng.random() < .2: out.append(('memory_publish', given))
            if self.rng.random() < .1: out.append(('memory_publish', {**given, 'text': body + ' changed'}))
            self.head, self.n = self.head + 2, self.n + 1
            self.keys.append(key)
        for _ in range(asks):
            q = self.rng.choice(self.short) if self.short and self.rng.random() < .4 else text(self.rng) or 'where'
            out += [('memory_find', {'query': q}), ('memory_context', {'query': q})]
        return out


def sessions(folder, models, rng, seen, rounds, writes, asks, args=()):
    a, b = folder / 'cpp.agent', folder / 'blood.agent'
    writer, flags = Writer(rng), ['--models', str(models), *args]
    for turn in range(rounds):
        calls = writer.calls(writes, asks)
        with ThreadPoolExecutor(2) as pool:
            want, got = pool.map(lambda x: session(x[0], x[1], flags, calls), (('agent_reference', a), ('teresis-agent', b)))
        assert want[0] == got[0] == 0 and want[2] == got[2] == b'', (want[0], got[0], want[2], got[2])
        for call, x, y in zip(calls, want[1].splitlines(), got[1].splitlines(), strict=True):
            assert x == y, (call, x[:1500], y[:1500])
            seen[call[0] + (' refused' if b'"isError":true' in x.replace(b' ', b'') else '')] += 1
        assert a.read_bytes() == b.read_bytes(), turn
        seen['equal journals'] += 1
        # The index each saves when it opens a journal of 256 commands or more.
        x, y = (Path(f'{path}-index') for path in (a, b))
        assert x.exists() == y.exists()
        if x.exists():
            assert x.read_bytes() == y.read_bytes(), (turn, x.stat().st_size, y.stat().st_size)
            seen['equal indexes'] += 1
        # Each goes on from what the other wrote, sometimes without its index.
        a, b = b, a
        if turn == 2: x.unlink(); y.unlink()
    return a


def server(folder, rng, seen):
    models = folder / 'models'
    make(models / 'embed', rng, False, hidden=16, max_position_embeddings=300)
    make(models / 'reader', rng, True, max_position_embeddings=300)
    make(models / 'fast', rng, True, max_position_embeddings=64)
    make(folder / 'other' / 'embed', rng, False, hidden=16)
    shutil.copytree(models / 'reader', folder / 'other' / 'reader')
    make(folder / 'wide' / 'embed', rng, False, hidden=24)
    shutil.copytree(models / 'reader', folder / 'wide' / 'reader')
    db = sessions(folder, models, rng, seen, 5, 130, 40)
    calls = Writer(rng).calls(0, 3) + [('memory_publish', {'request': 'new', 'receipt': 0, 'key': 'k', 'text': 't', 'inputs': []}),
                                       ('memory_publish', {'request': 'p1', 'receipt': 0, 'key': 'k', 'text': 't', 'inputs': []})]
    swapped = folder / 'swapped'
    swapped.mkdir()
    (swapped / 'embed').symlink_to(models / 'reader')
    (swapped / 'reader').symlink_to(models / 'embed')
    (folder / 'half' / 'embed').mkdir(parents=True)
    unread = folder / 'unread'
    unread.mkdir()
    (unread / 'embed').symlink_to(models / 'embed')
    (unread / 'reader').symlink_to(models / 'embed')
    for flags in ([], ['--models', models, '--fast'], ['--models', folder / 'other'], ['--models', folder / 'wide'],
                  ['--models', swapped], ['--models', unread], ['--models', folder / 'half'], ['--models', folder / 'none'],
                  ['--models', folder / 'none-é'], ['--models', folder / 'other', '--fast'], ['--fast']):
        copies = []
        for program in ('agent_reference', 'teresis-agent'):
            at = folder / f'{program}.copy.agent'
            Path(f'{at}-index').unlink(missing_ok=True)
            shutil.copyfile(db, at)
            copies.append((session(program, at, flags, calls), at.read_bytes()))
        (want, x), (got, y) = copies
        assert want == got and x == y, (flags, want, got)
        seen['equal flags'] += 1
    # Where the models are by default.
    home = folder / 'home'
    (home / '.cache' / 'teresis').mkdir(parents=True)
    (home / '.cache' / 'teresis' / 'agent-models').symlink_to(models)
    (home / 'x' / 'teresis').mkdir(parents=True)
    (home / 'x' / 'teresis' / 'agent-models').symlink_to(folder / 'other')
    for env in ({'HOME': str(home)}, {'HOME': str(home), 'XDG_CACHE_HOME': str(home / 'x')}, {'HOME': str(home), 'XDG_CACHE_HOME': ''},
                {'HOME': ''}, {}, {'XDG_CACHE_HOME': str(home)}):
        sides = [subprocess.run([HERE / p, '--db', folder / 'env.agent', '--session', 's', '--models'], env=env, capture_output=True,
                                input=b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n') for p in ('agent_reference', 'teresis-agent')]
        assert (sides[0].returncode, sides[0].stdout, sides[0].stderr) == (sides[1].returncode, sides[1].stdout, sides[1].stderr), (env, sides)
        seen['environments'] += 1


PLANTS = [
    ('math.blood', 'e = std.simd.f32x8.fma(f, std.simd.f32x8.splat(0.000212194440), e)', 'e = e'),
    ('math.blood', 'peak = std.f32.max(peak, x[i])', 'peak = x[i]'),
    ('model.blood', 'let kind = if r >= question { h }', 'let kind = if r > question { h }'),
    ('model.blood', 'if characters > 100 {', 'if characters > 101 {'),
    ('model.blood', 'std.num.max(room / 2, room - passage.len())', 'room - passage.len()'),
    ('model.blood', 'if spans[i].start < spans[i - 1].end', 'if spans[i].start + 4 < spans[i - 1].end'),
    ('model.blood', '    sample.push_bytes(front.view_of())\n', ''),
    ('recall.blood', 'score_add(0.6, place, floor)', 'score_add(0.5, place, floor)'),
    ('recall.blood', "            passage.push('\\n')\n", ''),
    ('recall.blood', 'if end - text.start > 240 {', 'if end - text.start > 280 {'),
    ('recall.blood', 'end = text.start + 240', 'end = text.start + 225'),
    ('server.blood', '    if state.requests.index_of_slice_opt(command.request.view_of()).is_some() { return .None }\n    if state.dim',
     '    if state.dim'),
    ('server.blood', 'let asked = bytes(QUERY_PREFIX)', 'let asked = bytes("")'),
    ('server.blood', 'understands(served.models[0], query, served.locale)', 'query.len() > 0'),
    ('search.blood', 'vectors.docs.push(n - 1)', 'vectors.docs.push(n)'),
    ('write.blood', 'let given = bare(body, 0, body.len())?', 'let given = bare(s, old.start, old.end)?'),
    ('writer.blood', 'for x in entry.vector { out.push_u32_le(std.f32.to_bits(x)) }', 'for x in entry.vector { out.push_u32_le(std.f32.to_bits(x + 0.001)) }'),
]


def plant(job):
    """Whether the checks catch one planted bug."""
    n, (name, old, new) = job
    with tempfile.TemporaryDirectory() as folder:
        top = Path(folder) / 'blood'
        shutil.copytree(HERE, top, ignore=shutil.ignore_patterns('.blood', 'tmp*', '__pycache__', 'teresis-agent', 'model_check'))
        source = (top / name).read_text()
        assert source.count(old) == 1, (name, old, source.count(old))
        (top / name).write_text(source.replace(old, new))
        for entry, out in (('main', 'teresis-agent'), ('model_main', 'model_check')):
            subprocess.run(['blood', 'build', '--release', f'inspect.{entry}', '-o', out], cwd=top, check=True, capture_output=True)
        done = subprocess.run([sys.executable, top / 'verify_model.py', str(n + 1)], capture_output=True, text=True)
    return done.returncode != 0 and 'AssertionError' in done.stderr, name, old


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('seed', type=int, nargs='?', default=1)
    parser.add_argument('--models', type=Path)
    parser.add_argument('--plant', nargs='?', const='', help='only the plants whose old text holds this')
    args = parser.parse_args()
    if args.plant is not None:
        with ThreadPoolExecutor(4) as pool: results = list(pool.map(plant, [job for job in enumerate(PLANTS) if args.plant in job[1][1]]))
        for caught, name, old in results: print('caught' if caught else 'MISSED', name, old.strip()[:90])
        sys.exit(not all(caught for caught, *_ in results))
    rng, seen = random.Random(args.seed), Counter()
    with tempfile.TemporaryDirectory(dir=HERE) as folder:
        folder = Path(folder)
        for i in range(24):
            scoring = i % 2 == 1
            make(folder / f'm{i}', rng, scoring, chinese=i % 8 == 0)
            compare(folder / f'm{i}', model_lines(rng, scoring, 25), seen)
        print('models match', dict(seen), flush=True)
        seen = Counter()
        broken(folder / 'b', rng, seen)
        assert len(seen) > 20, seen
        print('broken folders match', dict(seen), flush=True)
        seen = Counter()
        (folder / 's').mkdir()
        server(folder / 's', rng, seen)
        for name in ('memory_find', 'memory_context', 'memory_publish', 'memory_publish refused', 'equal indexes'): assert seen[name], name
        print('sessions match', dict(seen), flush=True)
        if args.models:
            seen = Counter()
            for name in ('embed', 'reader', 'fast'): compare(args.models / name, model_lines(rng, name != 'embed', 12), seen)
            for name, flags in (('r', []), ('f', ['--fast'])):
                (folder / name).mkdir()
                sessions(folder / name, args.models, rng, seen, 2, 25, 6, flags)
            print('downloaded models match', dict(seen))


if __name__ == '__main__':
    main()
