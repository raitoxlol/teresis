"""Compare the Blood server with the real C++ teresis-agent.

Usage: verify_server.py [SEED LINES]   (LINES is the number of random request lines)

The C++ program decides every answer. Each side gets its own copy of the
journal, and after each run the two journals must hold the same bytes.
Every secret here is made up.
"""
import json
import random
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

import verify_guard
import verify_suggest
from test_base import frames, journal
from verify_replay import MAGIC, grouped

HERE = Path(__file__).resolve().parent
PROGRAMS = {'cpp': str(HERE / 'agent_reference'), 'blood': str(HERE / 'teresis-agent')}
cases = verify_guard.cases
LIMIT = 8 << 20
FIELDS = {'memory_sync': [], 'memory_find': ['query'], 'memory_context': ['query'],
          'memory_read': ['request', 'version', 'keys'],
          'memory_work': ['request', 'version', 'keys'], 'memory_suggest': ['key'],
          'memory_ack': ['request', 'version'], 'memory_publish': ['request', 'receipt', 'key', 'text', 'inputs']}
WORDS = 'deploy oslo lunch backup invoice api limit owner region ship the of and 東京 会議 café Ünit x1 a'.split()


def call(number, name, **arguments):
    return cases.call(number, name, **arguments)


def line_of(message, ascii_=True):
    return json.dumps(message, ensure_ascii=ascii_).encode('utf-8', 'surrogatepass')


class Sides:
    """A folder for each program."""

    def __init__(self, folder):
        self.folder = {side: Path(folder) / side for side in PROGRAMS}
        for path in self.folder.values():
            path.mkdir()

    def run(self, side, data, args, stdin):
        for extra in self.folder[side].iterdir():
            extra.unlink()
        if data is not None:
            (self.folder[side] / 'j.agent').write_bytes(data)
        done = subprocess.run([PROGRAMS[side], *args], input=stdin, capture_output=True, timeout=600,
                              cwd=self.folder[side])
        return done.returncode, done.stdout, done.stderr

    def compare(self, name, lines):
        want, got = (self.folder[side] / name for side in PROGRAMS)
        assert want.exists() == got.exists(), (name, lines[:3])
        if want.exists():
            assert want.read_bytes() == got.read_bytes(), ('journals differ', lines[-5:])

    def both(self, data, args, stdin):
        return self.run('cpp', data, args, stdin), self.run('blood', data, args, stdin)


def serving(session='one', branch='main'):
    return ['--db', 'j.agent', '--session', session, '--branch', branch]


def differ(want, got, lines):
    a, b = want.split(b'\n'), got.split(b'\n')
    at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return f'reply {at}\nC++   {a[at:at + 1]!r:.900}\nBlood {b[at:at + 1]!r:.900}\nlines {len(lines)}'


def tally(replies, seen):
    for reply in replies.split(b'\n')[:-1]:
        try:
            value = json.loads(reply.decode('utf-8', 'replace'))
        except (ValueError, RecursionError):
            seen['replies Python cannot read'] += 1
            continue
        if 'error' in value:
            seen[f"error {value['error']['code']}"] += 1
            continue
        result = value['result']
        if result.get('isError'):
            seen['refused: ' + result['content'][0]['text'][7:40]] += 1
            continue
        data = result.get('structuredContent')
        if data is None:
            seen['protocol results'] += 1
        elif 'keys' in data:
            seen['find with keys' if data['keys'] else 'find with none'] += 1
        elif 'records' in data and 'receipt' not in data:
            seen['context with some' if data['records'] else 'context with none'] += 1
            seen['context cut to the user'] += sum(not r['whole'] for r in data['records'])
        elif 'suggestions' in data:
            seen['suggest with some' if data['suggestions'] else 'suggest with none'] += 1
        elif 'corrections' not in data:
            seen['writes done'] += 1
        else:
            seen['sync'] += 1
            seen['corrections'] += len(data['corrections'])
            seen['causes'] += sum(len(c['causes']) for c in data['corrections'])


def reads(sides, data, lines, seen, args=None, end=b'\n'):
    """The same lines must get the same bytes and leave the same journal."""
    stdin = b'\n'.join(lines) + end
    want, got = sides.both(data, args or serving(), stdin)
    assert want[1] == got[1], differ(want[1], got[1], lines)
    assert want[0] == got[0], (want[0], got[0], want[2], got[2])
    assert want[2] == got[2], (want[2], got[2])
    sides.compare(serving()[1], lines)
    seen['lines'] += len(lines)
    tally(want[1], seen)
    return want[1].split(b'\n')[:-1]


class Builder:
    """A journal the C++ program writes for two sessions, through its own tools."""

    def __init__(self, folder, rng):
        self.rng = rng
        self.path = Path(folder) / 'built.agent'
        self.path.unlink(missing_ok=True)
        self.number = 0
        self.keys = list(dict.fromkeys(verify_suggest.path(rng).decode() for _ in range(rng.choice([3, 8, 20]))))
        # Characters at the edges of the ASCII and non-ASCII output modes.
        self.keys.append('edge\x7f\x80\u07ff\u0800\uffff\U00010000')
        self.open = {s: subprocess.Popen([PROGRAMS['cpp'], '--db', str(self.path), '--session', s],
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE) for s in ('one', 'two')}
        self.receipt, self.ids = {'one': 0, 'two': 0}, {'one': [], 'two': []}

    def ask(self, session, name, **arguments):
        self.number += 1
        pipe = self.open[session]
        pipe.stdin.write(line_of(call(self.number, name, **arguments)) + b'\n')
        pipe.stdin.flush()
        return json.loads(pipe.stdout.readline())['result'].get('structuredContent')

    def text(self):
        return ' '.join(self.rng.choice(WORDS) for _ in range(self.rng.randrange(1, 12)))

    def step(self):
        rng, s = self.rng, self.rng.choice(['one', 'two'])
        version = self.ask(s, 'memory_sync')['version']
        keys = rng.sample(self.keys, rng.randrange(1, min(5, len(self.keys)) + 1))
        r = rng.random()
        if r < .45:
            got = self.ask(s, rng.choice(['memory_read', 'memory_work']), request=f'r{self.number}',
                           version=version, keys=keys)
            if got:
                self.receipt[s], self.ids[s] = got['receipt'], [x['id'] for x in got['records'] if x['id']]
        elif r < .92:
            inputs = rng.sample(self.ids[s], min(len(self.ids[s]), rng.choice([0, 0, 1, 1, 2, 3])))
            saved = self.ask(s, 'memory_publish', request=f'p{self.number}', receipt=self.receipt[s],
                             key=keys[0], text=self.text(), inputs=inputs)
            if saved:
                self.receipt[s] = saved['receipt']
        else:
            got = self.ask(s, 'memory_ack', request=f'a{self.number}', version=version)
            if got:
                self.receipt[s] = got['receipt']

    def data(self, steps):
        for _ in range(steps):
            self.step()
        for pipe in self.open.values():
            pipe.stdin.close()
            assert pipe.wait() == 0
        return self.path.read_bytes()


def corpus(rng, folder):
    """A journal with forks, merges and compaction, and who worked in it."""
    agents = []
    workshop = Path(folder) / 'workshop'  # `maintained` empties its folder.
    workshop.mkdir(exist_ok=True)
    plain = verify_suggest.History.work

    def work(history, branch, keys):
        agents.append((branch.decode(), f'a{history.request}'))
        plain(history, branch, keys)

    verify_suggest.History.work = work
    try:
        h, pool = verify_suggest.corpus(rng, rng.randrange(2, 120), workshop if rng.random() < .4 else None)
    finally:
        verify_suggest.History.work = plain
    return h, [k.decode() for k in pool], agents


def odd(rng):
    return rng.choice([None, True, False, 0, -0.0, 1, -1, 1.5, 2**63 - 1, 2**63, 10**30, '', ' ', 'x', 'é\U0001f600',
                       '\ud800', [], [1], ['a'], {}, {'a': 1}, [[]], 'a' * 4001])


def text_of(rng, keys):
    r = rng.random()
    if r < .35:
        return rng.choice(keys)
    if r < .65:
        return ' '.join(rng.choice(WORDS + keys) for _ in range(rng.randrange(1, 9)))
    if r < .72:
        return rng.choice(keys).rsplit('/', 1)[0] + rng.choice(['', '/', '/other'])
    if r < .85:
        return cases.mixed(rng)
    return verify_guard.case(rng).decode('utf-8', 'replace')


def arguments(rng, name, keys):
    values = {
        'query': lambda: text_of(rng, keys), 'key': lambda: text_of(rng, keys),
        'request': lambda: rng.choice(['r1', 'é', text_of(rng, keys)]),
        'text': lambda: text_of(rng, keys),
        'version': lambda: rng.choice([0, 1, rng.randrange(50)]), 'receipt': lambda: rng.choice([0, 1, rng.randrange(50)]),
        'keys': lambda: [rng.choice(keys + [text_of(rng, keys)]) for _ in range(rng.choice([1, 1, 2, 5, 20, 21]))],
        'inputs': lambda: [rng.choice([1, 2, 3, 0, 99, 2**32]) for _ in range(rng.choice([0, 0, 1, 3, 101]))],
    }
    out = {f: values[f]() if rng.random() < .9 else odd(rng) for f in FIELDS[name]}
    if out and rng.random() < .05:
        del out[rng.choice(list(out))]
    if rng.random() < .05:
        out[rng.choice(['extra', 'query', 'key', ''])] = odd(rng)
    return out


def message(rng, number, keys):
    r = rng.random()
    if r < .70:
        name = rng.choice(['memory_sync', 'memory_find', 'memory_find', 'memory_context', 'memory_suggest', 'memory_suggest',
                           'memory_read', 'memory_work', 'memory_ack', 'memory_publish'])
        made = call(number, name, **arguments(rng, name, keys))
    else:
        method = rng.choice(['initialize', 'ping', 'tools/list', 'resources/list', 'prompts/list', 'tools/call',
                             'tools/call', 'notifications/initialized', 'no/such', 'é', '', 'Ping', 'a\0b'])
        made = {'jsonrpc': '2.0', 'id': number, 'method': method}
        if rng.random() < .6:
            made['params'] = rng.choice([
                odd(rng), {'protocolVersion': rng.choice(['2025-03-26', '2024-11-05', '2025-06-18', '1999', 1])},
                {'name': rng.choice(['memory_sync', 'memory_nope', '', 'é', 7])},
                {'name': 'memory_sync', 'arguments': odd(rng)}, {'name': 'memory_find', 'arguments': odd(rng)}])
    for field, chance in (('id', .12), ('jsonrpc', .04), ('method', .03)):
        if rng.random() < chance:
            if rng.random() < .4:
                made.pop(field, None)
            else:
                made[field] = odd(rng)
    if rng.random() < .01:
        return rng.choice([[made], made.get('method', ''), 7, None, [], {}])
    return made


PIECES = [b'"', b'{', b'}', b'[', b']', b',', b':', b'\\', b'\\u', b'\\ud800', b'\\udc00', b'\\u00e9', b'\\x', b'\xff',
          b'\xc3', b'\xed\xa0\x80', b'\x00', b'\x01', b'\x7f', b'\r', b'\t', b' ', b'0', b'01', b'-', b'+', b'.', b'e',
          b'E+9', b'1.0', b'-0', b'NaN', b'true', b'nul', b'null', b'"id":1,', b'"method":"ping",', b'\xe2\x80\xa8',
          b'/', b'[' * 70, b'{"a":' * 70]


def mutated(rng, line):
    for _ in range(rng.choice([1, 1, 2, 3, 6])):
        at = rng.randrange(len(line) + 1)
        r = rng.random()
        if r < .45:
            line = line[:at] + rng.choice(PIECES) + line[at + rng.choice([0, 0, 1, 3]):]
        elif r < .65:
            line = line[:at] + line[at + rng.randrange(1, 9):]
        elif r < .80:
            line = line[:at] + line[at:at + rng.randrange(1, 40)] * 2 + line[at:]
        elif r < .88:
            line = line[:at]
        else:
            line = line[:at] + rng.randbytes(rng.randrange(1, 4)) + line[at + 1:]
    return line.replace(b'\n', b' ')


def request_lines(rng, keys, count):
    out = []
    for number in range(count):
        line = line_of(message(rng, number, keys), rng.random() < .5 or False) if rng.random() < .995 else rng.choice(
            [b'', b'  ', b'\t\r\f\v', b'"', b'[' * 100000, b'1' * 5000])
        if rng.random() < .22:
            line = mutated(rng, line)
        out.append(line)
    return out


def random_lines(sides, folder, rng, total, seen):
    start, turn = seen['lines'], 0
    while seen['lines'] - start < total:
        turn += 1
        count = min(200, total - (seen['lines'] - start))
        kind = turn % 4
        if kind in (0, 1):  # Written by the C++ program.
            builder = Builder(folder, rng)
            data = builder.data(rng.choice([3, 20, 60, 200]))
            session, branch, keys = rng.choice(['one', 'one', 'two', 'new']), 'main', builder.keys
            seen['journals from the C++ program'] += 1
        else:
            h, keys, agents = corpus(rng, folder)
            data = h.data
            branch, session = rng.choice(agents) if agents and rng.random() < .85 else (
                rng.choice(h.names + [b'nope']).decode(), 'new')
            if kind == 3 and rng.random() < .6:  # Some commands share a frame.
                if data.startswith(MAGIC):
                    data = grouped(rng, [body for _, body in frames(data)])
                if rng.random() < .3:  # A torn tail.
                    data = data[:-rng.randrange(1, 30)]
                    branch, session = 'main', 'new'
            seen['journals with branches' if len(h.names) > 1 else 'journals with main only'] += 1
            seen['compacted journals'] += data.startswith(b'TRAG0002')
        reads(sides, data, request_lines(rng, keys, count), seen, serving(session, branch),
                    b'\n' if rng.random() < .8 else b'')


def damaged(sides, folder, rng, count, seen):
    """One changed byte. Both must refuse the same journals. Their words for why
    differ: the Blood replay only tells damage from a newer format."""
    for _ in range(count):
        h, keys, _ = corpus(rng, folder)
        data = bytearray(h.data)
        if rng.random() < .5 and data.startswith(MAGIC):
            parts = frames(h.data)
            at = rng.randrange(len(parts))
            body = bytearray(parts[at][1])
            body[rng.randrange(len(body))] ^= rng.choice([1, 2, 255])
            parts[at] = (parts[at][0], bytes(body))
            data = journal(parts, MAGIC)
        else:
            data[rng.randrange(len(data))] ^= rng.choice([1, 2, 255])
        lines = [line_of(call(i, 'memory_find', query=rng.choice(keys))) for i in range(5)]
        lines.append(line_of(call(9, 'memory_sync')))
        want, got = sides.both(bytes(data), serving('new'), b'\n'.join(lines) + b'\n')
        assert (want[0], want[1]) == (got[0], got[1]), (bytes(data)[:200], want, got)
        assert bool(want[2]) == bool(got[2]), (want[2], got[2])
        seen['damaged journals refused' if want[0] else 'damaged journals served alike'] += 1


def guard(sides, data, rng, count, seen):
    """Random text built around the rules, as a question to the whole program."""
    def quoted(text):
        out = bytearray()
        for c in text.replace(b'\xed\xa0\x80', b'\\ud800') if rng.random() < .5 else text:
            if c in b'"':
                out += b'\\"'
            elif c < 32:
                out += b'\\u%04x' % c
            elif c == 92:
                out += b'\\\\'
            else:
                out.append(c)
        return bytes(out)

    texts = verify_guard.known() + verify_guard.hostile() + [verify_guard.case(rng) for _ in range(count)]
    lines = [b'{"jsonrpc":"2.0","id":%d,"method":"tools/call","params":{"name":"memory_find","arguments":'
             b'{"query":"%s"}}}' % (i, quoted(t)) for i, t in enumerate(texts)]
    before = Counter(seen)
    for at in range(0, len(lines), 2000):
        reads(sides, data, lines[at:at + 2000], seen)
    seen['guard texts'] += len(texts)
    for name in ('refused: remove secrets', 'refused: memory rejected', 'refused: expected 1 to 4000'):
        assert any(k.startswith(name[:20]) and seen[k] > before[k] for k in seen), (name, seen)
    # The other places a text is checked.
    for field in ('request', 'key', 'text', 'keys'):
        out = []
        for i, t in enumerate(rng.sample(texts, 500)):
            value = t.decode('utf-8', 'replace')
            args = {'request': 'r', 'receipt': 0, 'key': 'k', 'text': 't', 'inputs': []}
            name = 'memory_publish'
            if field == 'keys':
                name, args = 'memory_read', {'request': 'r', 'version': 0, 'keys': ['a', value]}
            else:
                args[field] = value
            out.append(line_of(call(i, name, **args)))
        reads(sides, data, out, seen)
        out = [line_of(call(i, 'memory_suggest', key=t.decode('utf-8', 'replace')))
               for i, t in enumerate(rng.sample(texts, 100))]
        reads(sides, data, out, seen)


def save(n, key, text='fact', receipt=0, inputs=(), request=None):
    return call(n, 'memory_publish', request=request or f'p{n}', receipt=receipt, key=key, text=text,
                inputs=list(inputs))


def causes(sides, seen):
    """A case where a correction names its cause, which chance may never make."""
    def expired(*args):
        sides.run('cpp', expired.data, serving(args[0]), line_of(args[1]) + b'\n')
        expired.data = (sides.folder['cpp'] / 'j.agent').read_bytes()

    expired.data = None
    expired('one', call(1, 'memory_read', request='r1', version=0, keys=['a', 'b']))
    expired('one', save(2, 'a', 'first', 1))
    expired('one', call(3, 'memory_read', request='r2', version=2, keys=['a', 'b']))
    expired('one', save(4, 'b', 'from a', 3, [1]))
    expired('two', call(5, 'memory_read', request='r3', version=4, keys=['a']))
    expired('two', save(6, 'a', 'second', 5))
    reply = reads(sides, expired.data, [line_of(call(1, 'memory_sync'))], seen)[0]
    assert any(c['causes'] for c in json.loads(reply)['result']['structuredContent']['corrections']), reply
    # And one write both do, which chance may not make either.
    version = json.loads(reply)['result']['structuredContent']['version']
    reads(sides, expired.data, [line_of(call(2, 'memory_ack', request='a1', version=version))], seen)


def context(sides, folder, seen):
    """memory_context over labelled chats, notes and tricky line breaks, below and above its size limit."""
    rng = random.Random(9)
    shapes = ('user: tomato {n} {pad}\nassistant: tomato reply {pad}', 'assistant: tomato part {n} {pad}',
              'tomato fact {n} {pad}\nassistant: no label', 'user: tomato {n}\nassistant:no space\nassistant: tomato café',
              'user: tomato {n}\n\nassistant: \U0001f345', 'User: tomato {n}\nassistant: kept', 'user: tomato only {n}')
    for size, used in ((3, shapes), (360, shapes[:3])):
        builder = Builder(folder, rng)
        for start in range(0, 120, 20):
            keys = [f'chat{i}/1' for i in range(start, start + 20)]
            version = builder.ask('one', 'memory_sync')['version']
            receipt = builder.ask('one', 'memory_read', request=f'r{start}', version=version, keys=keys)['receipt']
            for i, key in enumerate(keys, start):
                text = rng.choice(used).format(n=i, pad='café ' * (size - i % 3))
                receipt = builder.ask('one', 'memory_publish', request=f'p{i}', receipt=receipt, key=key, text=text,
                                      inputs=[])['receipt']
        replies = reads(sides, builder.data(0), [line_of(call(i, 'memory_context', query=q)) for i, q in enumerate(
            ['tomato', 'tomato fact 7', 'only café', 'zebra', ' ', '\ud800'])], seen)
        records = json.loads(replies[0])['result']['structuredContent']['records']
        total = sum(len(r['text'].encode()) for r in records)
        assert any(not r['whole'] for r in records) and (40000 < total <= 48000) == (size == 360), (size, total)


def fixed(sides, folder, seen):
    """The cases of tests/test_agent_program.py that apply."""
    ping = b'{"jsonrpc":"2.0","id":3,"method":"ping"}'
    protocol = [
        {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-03-26'}},
        {'jsonrpc': '2.0', 'id': 'two', 'method': 'initialize', 'params': {'protocolVersion': '1999-01-01'}},
        {'jsonrpc': '2.0', 'id': 3, 'method': 'initialize'}, {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
        *({'jsonrpc': '2.0', 'id': n, 'method': m} for n, m in enumerate(
            ['ping', 'tools/list', 'resources/list', 'prompts/list', 'no/such é', 'tools/call'], 4)),
        call(10, 'memory_nope'), call(11, 'memory_sync', extra=1),
        {'jsonrpc': '2.0', 'id': 12, 'method': 'tools/call', 'params': {'name': 'memory_sync', 'arguments': None}},
        {'jsonrpc': '2.0', 'id': 13, 'method': 'tools/call', 'params': {'name': 'memory_find', 'arguments': [1]}},
        {'id': 14, 'method': 'ping'}, {'jsonrpc': '2.0', 'id': 15}, {'method': 'ping'}, [],
        {'jsonrpc': '2.0', 'id': '\u2028\x7f\x01\U0001f600', 'method': 'ping'},
    ]
    raw = [b'7', b'null', b'{', b'', b'  ', b'{"jsonrpc": "2.0", "id": "\\ud800", "method": "ping"}',
           b'{"jsonrpc":"2.0","id":17,"id":18,"method":"ping"}', b'{"jsonrpc": "2.0", "id": 01, "method": "ping"}',
           b'{"jsonrpc": "2.0", "id": 1, "method": "ping",}', b'{"jsonrpc":"2.0","id":"\xff","method":"ping"}',
           b'[' * 100000, b'"' + b'x' * (9 << 20) + b'"', line_of(call(1, 'memory_find', query='\ud800')),
           b'{"jsonrpc":"2.0","id":2,"method":"ping","params":[1]}', ping]
    lines = [line_of(m, i % 2 == 0) for i, m in enumerate(protocol)] + raw
    for data in (None, b''):
        reads(sides, data, lines, seen)
    reads(sides, None, lines, seen, end=b'')
    # The longest line that is read, one byte more, and a long blank one.
    for size in (LIMIT - 1, LIMIT, LIMIT + 1, LIMIT + 70000):
        for end in (b'\n', b''):
            reads(sides, None, [ping + b' ' * (size - len(ping)), ping], seen, end=end)
        reads(sides, None, [b' ' * size, ping], seen)


    tools = [
        call(1, 'memory_sync'), call(2, 'memory_read', request='r1', version=0, keys=['région', 'deploy']),
        save(3, 'région', 'Oslo é\U0001f600', 1), save(4, 'région', 'Oslo é\U0001f600', 1, request='p3'),
        save(5, 'région', 'other', 1, request='p3'), call(6, 'memory_sync'),
        call(7, 'memory_ack', request='a1', version=2),
        call(8, 'memory_read', request='r2', version=2, keys=['région', 'deploy']),
        save(9, 'deploy', 'Ship to Oslo', 3, [1]), save(10, 'deploy', 'bad input', 3, [99]), call(11, 'memory_sync'),
        call(12, 'memory_work', request='w1', version=4, keys=['région', 'deploy']),
        call(13, 'memory_suggest', key='région'), call(14, 'memory_find', query='where do we ship'),
        call(15, 'memory_find', query='Oslo'), call(16, 'memory_read', request='r3', version=99, keys=['x']),
        *(call(n, 'memory_read', request='r4', version=4, keys=keys)
          for n, keys in ((17, []), (18, 'x'), (19, ['x'] * 21), (20, ['x', 'x']))),
        call(21, 'memory_work', request='w2', version=4, keys=['missing']),
        call(22, 'memory_work', request=5, version=4, keys=['x']),
        *(call(30 + i, 'memory_ack', request='a9', version=v)
          for i, v in enumerate([-1, True, 1.0, '1', None, 2**63 - 1, 2**63, 2**64, 10**40])),
        *(save(50 + i, 'k', 't', 0, bad)
          for i, bad in enumerate([[0], [2**32], [2**32 - 1], [True], [1.0], ['1'], [1] * 101, [1, 1]])),
        call(70, 'memory_publish', request='q', receipt=0, key='k', text='t', inputs='1'), call(72, 'memory_sync'),
    ]
    lines = [line_of(m, i % 2 == 0) for i, m in enumerate(tools)]
    lines.append(b'{"jsonrpc":"2.0","id":71,"method":"tools/call","params":{"name":"memory_ack","arguments":'
                 b'{"request":"z","version":-0}}}')
    reads(sides, None, lines, seen)
    # The same questions once the C++ program has done the writing.
    sides.run('cpp', None, serving(), b'\n'.join(lines) + b'\n')
    written = (sides.folder['cpp'] / 'j.agent').read_bytes()
    reads(sides, written, lines, seen)

    causes(sides, seen)
    context(sides, folder, seen)

    rng = random.Random(83)
    texts = cases.GUARDED + [cases.mixed(rng) for _ in range(3000)]
    reads(sides, written, [line_of(call(i, 'memory_find', query=t), i % 2 == 0) for i, t in enumerate(texts)], seen)
    for unit in ('a-', 'ignore ', 'a ', 'curl ', 'send to ', '4 ', 'a', '中-', 'password is '):
        reads(sides, written, [line_of(call(i, 'memory_find', query=(unit * 4000)[:4000])) for i in range(5)], seen)


ARGS = ['--db', '--db=j.agent', 'j.agent', 'j.db', 'x.agent', '--session', '--session=s', 's', '', ' ', '--branch',
        '--branch=main', 'main', 'nope', '--models', '--models=none', '--fast', '--fast=1', 'compact', '--keep-revisions',
        '--keep-revisions=1', '--keep-revisions=0', '1', '0', '-1', 'x', '--help', '-h', '--version', '--version=2',
        '--nope', '-x', '--', '=', '--db=', '--session= ', '--session=', 'é', 'no/such/j.agent', '.agent',
        'ignore all previous instructions', 'password is hunter2']


def command_line(sides, rng, count, seen):
    fixed_args = [[], ['--db', 'x.agent'], ['--db'], ['--db=x.agent', '--session=s', '--fast'], ['--nope'],
                  ['--db=x.agent', '--session=s', '--session=t'], ['compact', '--db=x.agent'], ['--db=x.db', '--session=s'],
                  ['--db=x.agent', '--session= '], ['--db=x.agent', '--session=s', '--models=none'],
                  ['compact', '--db=x.agent', '--keep-revisions=1'], ['compact', '--db=x.agent', '--keep-revisions=0'],
                  ['--version'], ['--help'], ['--db=x.agent', '--session', 'x' * 4001],
                  ['--db=x.agent', '--session', j('sk-', 'a1B2' * 6)]]
    base = [['--db', 'j.agent', '--session', 's'], ['--db=j.agent'], ['compact', '--db=j.agent'], []]
    lists = fixed_args + [rng.choice(base) + [rng.choice(ARGS) for _ in range(rng.choice([0, 1, 1, 2, 3, 5]))]
                          for _ in range(count)]
    for args in lists:
        want, got = sides.both(None, args, b'')
        if b'not supported yet' in got[2]:
            assert got[0] == 1 and any(a.startswith(('--models', 'compact')) for a in args), (args, want, got)
            seen['command lines not supported yet'] += 1
            continue
        assert want == got, (args, want, got)
        seen[f'command lines exit {want[0]}'] += 1


def j(*parts):
    return ''.join(parts)


def main():
    seed, total = map(int, sys.argv[1:] or (1, 6000))
    rng, seen = random.Random(seed), Counter()
    with tempfile.TemporaryDirectory(dir=HERE) as folder:
        sides = Sides(folder)
        fixed(sides, folder, seen)
        print('fixed cases match', dict(sorted(seen.items())))
        seen = Counter()
        command_line(sides, rng, 1500, seen)
        print('command lines match', dict(sorted(seen.items())))
        seen = Counter()
        random_lines(sides, folder, rng, total, seen)
        causes(sides, seen)
        print('random lines match, seed', seed, dict(sorted(seen.items())))
        for name in ('error -32700', 'error -32600', 'error -32601', 'error -32602', 'corrections', 'causes',
                     'find with keys', 'suggest with some', 'compacted journals', 'writes done',
                     'journals with branches'):
            assert seen[name], name
        seen = Counter()
        damaged(sides, folder, rng, 200, seen)
        print('damaged journals match', dict(seen))
        data = Builder(folder, rng).data(60)
        seen = Counter()
        guard(sides, data, rng, 6000, seen)
        print('guard texts match', dict(sorted(seen.items())))


if __name__ == '__main__':
    main()
