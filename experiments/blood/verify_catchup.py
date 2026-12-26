"""A long-running server must answer as a newly started one and as the C++.

Usage: verify_catchup.py [SEED STEPS]

Writers append to one journal between questions: the Store (branches, merges,
replaced and erased values, checkpoints), C++ servers and the Blood server that
is being asked, so its index grows after its own commits and after others'.
Compaction is left out: it replaces the file, and both servers stop there.
"""
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

from verify_replay import command, entry, journal

HERE = Path(__file__).resolve().parent
CPP, BLOOD, STORE = HERE / 'agent_reference', HERE / 'teresis-agent', HERE / 'write_reference'
WORDS = ('deploy deployed deploying oslo lunch backup backups invoice invoices api limit owner region ship shipping '
         "the of and 東京 会議 café Ünit x1 a didn't").split()
KEYS = ['a/one', 'a/two', 'a/b/three', 'b/four', 'b/five', 'plain', 'deploy/owner', 'deploy/region']


class Server:
    def __init__(self, program, path, session, branch):
        self.pipe = subprocess.Popen([program, '--db', path, '--session', session, '--branch', branch],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.number = 0

    def ask(self, name, **arguments):
        self.number += 1
        line = {'jsonrpc': '2.0', 'id': self.number, 'method': 'tools/call',
                'params': {'name': name, 'arguments': arguments}}
        self.pipe.stdin.write(json.dumps(line).encode() + b'\n')
        self.pipe.stdin.flush()
        return json.loads(self.pipe.stdout.readline())['result']

    def close(self):
        self.pipe.stdin.close()
        assert self.pipe.wait() == 0


def hexed(text):
    return text.encode().hex() or '-'


def boundaries(folder):
    """Cross bitmap words with a warm reader, a mapped prefix and several appends per search."""
    path = Path(folder) / 'edges.agent'
    seed = [command(b'write', b's%d' % i, [entry(b'k%d' % i, b'backup %d' % i)]) for i in range(1, 257)]
    seed.append(command(b'work', b'learn', [entry(b'k64'), entry(b'k128')], agent=b'writer', expected=256))
    path.write_bytes(journal(*seed))
    cpp = Server(CPP, path, 'reader', 'main')
    blood = Server(BLOOD, path, 'reader', 'main')

    def compare():
        for name, args in [('memory_find', {'query': 'backup deploy'}), ('memory_suggest', {'key': 'k64'}),
                           ('memory_find', {'query': 'derived'}), ('memory_context', {'query': 'backup'})]:
            want = cpp.ask(name, **args)
            got = blood.ask(name, **args)
            assert 'structuredContent' in want and got == want, (name, want, got)

    def write(request, *items):
        subprocess.run([STORE, path, 'write', request, '', '0', '', 'main', *items], capture_output=True, check=True)

    try:
        compare()
        assert Path(str(path) + '-index').exists()
        write('child', 'plan', 'derived deploy', '64,128')
        compare()
        write('change', 'k64', 'Oslo deploy', '-', 'k128', '', '-')
        write('more', *(item for i in range(63) for item in (f'more{i}', 'deploy', '-')))
        compare()
        write('replace', 'more61', 'derived', '-', 'k128', 'backup', '-')
        write('erase', 'more61', '', '-')
        compare()
    finally:
        cpp.close()
        blood.close()
    print('warm reader matches C++ across bitmap boundaries and dependent retirement')


def run(seed, steps, folder):
    rng = random.Random(seed)
    path = str(Path(folder) / 'j.agent')
    store = subprocess.Popen([STORE, path, '--serve'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def tell(line):
        store.stdin.write(line + '\n')
        store.stdin.flush()
        return store.stdout.readline()

    def text():
        return ' '.join(rng.choice(WORDS) for _ in range(rng.randrange(1, 12)))

    def write(branch, target=None, op='write'):
        words = [op, hexed(f's{count["requests"]}'), '-', '0', hexed(target or ''), hexed(branch)]
        count['requests'] += 1
        if op == 'write':
            for key in rng.sample(KEYS, rng.randrange(1, 4)):
                words += [hexed(key), '-' if rng.random() < .15 else hexed(text()), '-']
        return tell(' '.join(words)).startswith('revision')

    count = dict.fromkeys(['requests', 'store', 'cpp', 'blood', 'forks', 'merges', 'checkpoints', 'answers',
                           'keys found', 'suggestions'], 0)
    assert write('main')
    branch = rng.choice(['main', 'side'])
    assert write('main', 'side', 'fork')
    old = Server(BLOOD, path, 'reader', branch)
    cpp = Server(CPP, path, 'reader', branch)
    writers = {'cpp': Server(CPP, path, 'w1', branch), 'blood': old}
    branches, receipts = ['main', 'side'], {'cpp': 0, 'blood': 0}
    for step in range(steps):
        for _ in range(rng.choice([0, 1, 1, 1, 2, 4])):
            roll = rng.random()
            if roll < .5:
                count['store'] += write(rng.choice(branches))
            elif roll < .56:
                name = f'b{count["requests"]}'
                if write(rng.choice(branches), name, 'fork'):
                    branches.append(name)
                    count['forks'] += 1
            elif roll < .62:
                # Fork, change and merge at once: a merge after unrelated writes is nearly always refused.
                name = f'm{count["requests"]}'
                if write('main', name, 'fork'):
                    write(name)
                    count['merges'] += write('main', name, 'merge')
            elif roll < .66:
                assert tell('checkpoint') == 'done\n'
                count['checkpoints'] += 1
            else:
                who = rng.choice(['cpp', 'blood'])
                server = writers[who]
                version = server.ask('memory_sync')['structuredContent']['version']
                got = server.ask(rng.choice(['memory_read', 'memory_work']), request=f'{who}r{step}-{count["requests"]}',
                                 version=version, keys=rng.sample(KEYS, rng.randrange(1, 4)))
                count['requests'] += 1
                if 'structuredContent' in got:
                    receipts[who] = got['structuredContent']['receipt']
                    used = [r['id'] for r in got['structuredContent']['records'] if r['id']]
                    done = server.ask('memory_publish', request=f'{who}p{count["requests"]}', receipt=receipts[who],
                                      key=got['structuredContent']['records'][0]['key'], text=text(),
                                      inputs=used[1:])
                    count[who] += 'structuredContent' in done
                else:
                    server.ask('memory_ack', request=f'{who}a{count["requests"]}', version=version)
        new = Server(BLOOD, path, 'reader', branch)
        questions = [('memory_find', {'query': text()}) for _ in range(3)]
        questions += [('memory_suggest', {'key': rng.choice(KEYS + ['a', 'a/', 'deploy'])}) for _ in range(2)]
        questions.append(('memory_sync', {}))
        if rng.random() < .5:
            rng.shuffle(questions)
        for name, arguments in questions:
            want = cpp.ask(name, **arguments)
            for side, server in (('caught up', old), ('new', new)):
                got = server.ask(name, **arguments)
                # Request numbers differ; only the results are compared.
                assert got == want, (seed, step, name, arguments, side, want, got)
            data = want.get('structuredContent', {})
            count['answers'] += 1
            count['keys found'] += len(data.get('keys', ()))
            count['suggestions'] += len(data.get('suggestions', ()))
        new.close()
    for server in (old, cpp, writers['cpp']):
        server.close()
    store.stdin.close()
    assert store.wait() == 0
    assert all(count.values()), count
    print(f'seed {seed} branch {branch}: {steps} steps,', ', '.join(f'{v} {k}' for k, v in count.items()))


if __name__ == '__main__':
    seed, steps = (int(x) for x in sys.argv[1:3]) if len(sys.argv) > 1 else (1, 300)
    with tempfile.TemporaryDirectory() as folder:
        boundaries(folder)
    for offset in range(3):
        with tempfile.TemporaryDirectory() as folder:
            run(seed + offset, steps, folder)
