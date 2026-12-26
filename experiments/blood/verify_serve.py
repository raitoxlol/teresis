"""Check the long-lived writer against the real C++ Store on synthetic journals.

Usage: verify_serve.py [SEED]    run every check
       verify_serve.py --time    time appends beside the Store
       verify_serve.py --plant   plant bugs and see what notices
Build serve, write, write_reference, write_shim.so, replay, store_reference and
the compact maker's objects first (see README).
"""
import fcntl
import os
import random
import select
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_groups import frame
from verify_write import HERE, MAGIC, PRELOAD, dump, engine

SERVE = os.environ.get('SERVE', str(HERE / 'serve'))


class Server:
    """One long-lived process: Blood's on a directory and name, or the Store's."""

    def __init__(self, path, cpp=False, env=None):
        self.path, self.cpp = path, cpp
        args = [HERE / 'write_reference', path, '--serve'] if cpp else [SERVE, path.parent, path.name]
        if env:
            env = dict(os.environ, **{PRELOAD: str(HERE / 'write_shim.so')}, **env)
        self.process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, bufsize=0)

    def ask(self, line):
        """The answer, or None if the process died first."""
        try:
            self.process.stdin.write(line + b'\n')
        except BrokenPipeError:
            return None
        answer = b''
        while not answer.endswith(b'\n'):
            assert select.select([self.process.stdout], [], [], 60)[0], ('no answer', line)
            part = os.read(self.process.stdout.fileno(), 1 << 20)
            if not part:
                return None
            answer += part
        return answer

    def close(self):
        self.process.kill()
        self.process.communicate()


def word(data):
    return data.hex().encode() or b'-'


def line(op, request, entries=(), session=b'', expected=0, branch=b'main', target=b''):
    """An entry is (key, text, inputs), with inputs as a list of IDs."""
    words = [op.encode(), word(request), word(session), b'%d' % expected, word(target), word(branch)]
    for key, text, inputs in entries:
        words += [word(key), word(text), b','.join(b'%d' % i for i in inputs) or b'-']
    return b' '.join(words)


def same(got, want):
    """What a caller learns. Refusals differ only in their wording."""
    if want.startswith(b'refused'):
        return got.startswith(b'refused')
    return got == want


def fresh_memory(path):
    server = Server(path)
    answer = server.ask(b'dump')
    server.close()
    assert answer and answer.startswith(b'state '), answer
    return answer


class History:
    """Makes commands that are mostly valid, from the answers so far."""

    def __init__(self, rng):
        self.rng = rng
        self.branches = {b'main': dict(head=0, values={}, parent=None)}
        self.sessions = {}  # (branch, agent): receipt and the keys it read.
        self.sent = []
        self.count = 0

    def text(self):
        return bytes(self.rng.randrange(256) for _ in range(self.rng.choice([1, 8, 40, 3000])))

    def next(self):
        rng = self.rng
        self.count += 1
        request = b'r%d' % self.count
        roll = rng.random()
        if self.sent and roll < .07:
            return rng.choice(self.sent)
        on = rng.choice(list(self.branches))
        branch = self.branches[on]
        agent = rng.choice([b'one', b'two', b'three'])
        receipt, seen = self.sessions.get((on, agent), (0, []))
        keys = [b'a', b'b', b'ab', b'\xff\x00', 'é'.encode(), b'k' * 60, b'two words', b'..']
        chosen = rng.sample(keys, rng.randrange(1, 4))
        values = branch['values']

        def inputs(keys_):
            usable = [i for k, i in values.items() if k not in chosen and (keys_ is None or k in keys_)]
            return rng.sample(usable, min(len(usable), 2)) if usable and rng.random() < .35 else []

        def entries(names, readable=None):
            out = [(k, b'' if rng.random() < .1 else self.text(), inputs(readable)) for k in names]
            return [(k, t, i if t else []) for k, t, i in out]

        current = max(branch['head'], receipt)
        fields = dict(session=agent, expected=current, branch=on)
        op = rng.choices(['write', 'observe', 'publish', 'ack', 'work', 'fork', 'merge', 'bad'],
                         [26, 20, 18, 9, 10, 4, 5, 8])[0]
        if op == 'write':
            fields = dict(branch=on, entries=entries(chosen))
        elif op == 'observe':
            fields['entries'] = [(k, b'', []) for k in chosen]
        elif op == 'publish':
            names = rng.sample(seen, min(len(seen), rng.randrange(1, 3))) if seen else chosen
            fields.update(expected=receipt, entries=entries(names, seen))
        elif op == 'work':
            live = sorted(values) or chosen
            fields['entries'] = [(k, b'', []) for k in rng.sample(live, min(len(live), 2))]
        elif op == 'fork':
            fields = dict(branch=on, target=b'side%d' % rng.randrange(40))
        elif op == 'merge':
            children = [n for n, b in self.branches.items() if b['parent']]
            child = rng.choice(children) if children else b'none'
            parent = self.branches[child]['parent'] if children else on
            fields = dict(branch=parent, target=child)
        elif op == 'bad':
            op = rng.choice(['write', 'observe', 'publish', 'ack', 'sing'])
            fields.update(expected=rng.choice([0, current + 5, 2**64 - 1]),
                          entries=rng.choice([[], [(b'', b'x', [])], [(b'a', b'x', [999999])],
                                              [(b'a', b'x', []), (b'a', b'y', [])]]))
            if op == 'write':
                fields['session'] = b''
        return dict(op=op, request=request, **fields)

    def accepted(self, c, answer):
        words = answer.split()
        revision, ids = int(words[1]), [int(x) for x in words[3:]]
        if c in self.sent:
            return
        self.sent.append(c)
        op, on = c['op'], c['branch']
        branch = self.branches[on]
        agent = (on, c.get('session'))
        if op in ('write', 'publish'):
            branch['head'] = revision
            for (key, _, _), record in zip(c['entries'], ids):
                branch['values'].pop(key, None)
                if record:
                    branch['values'][key] = record
        if op in ('observe', 'publish', 'ack', 'work'):
            _, seen = self.sessions.get(agent, (0, []))
            seen = sorted(set(seen) | {e[0] for e in c.get('entries', ())})
            self.sessions[agent] = revision, seen
        if op == 'work':
            branch['head'] = revision
        if op == 'fork':
            self.branches[c['target']] = dict(head=revision, values=dict(branch['values']), parent=on)
        if op == 'merge':
            child = self.branches.pop(c['target'])
            branch['head'] = revision
            branch['values'].update(child['values'])


def replace(source, target):
    """A new file at target, as compaction leaves one."""
    shutil.copy(source, str(target) + '.new')
    Path(str(target) + '-index').unlink(missing_ok=True)
    os.replace(str(target) + '.new', target)


def serialized(seed, folder, files=4, steps=500):
    """The same commands go to a file that several long-lived processes share
    and to one that one Store writes. Answers and bytes must match after every
    command, and after every refusal Blood's memory must equal a fresh replay."""
    rng = random.Random(seed)
    count = dict.fromkeys(['commands', 'by Blood', 'accepted', 'refused', 'memory checks', 'kills',
                           'compactions', 'checkpoints', 'expired'], 0)
    ops = set()

    def spawn(path):
        env = None
        if rng.random() < .8:
            env = {'SHIM_AT': str(rng.randrange(20, 700)), 'SHIM_DO': rng.choice(['kill', 'after', 'half'])}
        return Server(path, env=env)

    for number in range(files):
        mixed, pure = folder / f'mixed{number}', folder / f'pure{number}'
        history = History(rng)
        blood = [spawn(mixed) for _ in range(3)]
        cpp = [Server(mixed, cpp=True)]
        alone = Server(pure, cpp=True)
        for step in range(steps):
            if step and rng.random() < .02:
                kind = b'checkpoint' if rng.random() < .4 else b'compact %d' % rng.choice([1, 3, 20, 100, 100000])
                assert cpp[0].ask(kind) == b'done\n'
                count['checkpoints' if kind == b'checkpoint' else 'compactions'] += 1
                replace(mixed, pure)
            c = history.next()
            request = line(**c)
            want = alone.ask(request)
            use_cpp = rng.random() < .25
            if use_cpp:
                got = cpp[0].ask(request)
            else:
                at = rng.randrange(len(blood))
                server = blood[at]
                got = server.ask(request)
                while got is None:  # Killed. Whatever it wrote, a retry must agree.
                    count['kills'] += 1
                    server.close()
                    server = blood[at] = spawn(mixed)
                    got = server.ask(request)
                count['by Blood'] += 1
            assert same(got, want), (seed, number, step, c, got, want)
            assert mixed.read_bytes() == pure.read_bytes(), (seed, number, step, c, got)
            count['commands'] += 1
            count['expired'] += b'expired' in want
            if want.startswith(b'refused'):
                count['refused'] += 1
                if not use_cpp:
                    memory = server.ask(b'dump')
                    if memory is not None:
                        assert memory == fresh_memory(mixed), (seed, number, step, c, got)
                        count['memory checks'] += 1
            else:
                count['accepted'] += 1
                ops.add(c['op'])
                history.accepted(c, want)
            if step % 60 == 59:
                expected = fresh_memory(mixed)
                for i, server in enumerate(blood):
                    memory = server.ask(b'dump')
                    if memory is None:
                        server.close()
                        blood[i] = spawn(mixed)
                    else:
                        assert memory == expected, (seed, number, step, i)
                assert dump(mixed) == dump(pure) != 'invalid\n'
        for server in [*blood, *cpp, alone]:
            server.close()
    assert ops == {'write', 'observe', 'publish', 'ack', 'work', 'fork', 'merge'}, ops
    assert min(count.values()) > 0, count
    return ', '.join(f'{v} {k}' for k, v in count.items())


def concurrent(seed, folder, each=500):
    """Three Blood processes and one Store append at once, Blood ones are killed
    at random times, and the Store compacts and checkpoints mid-run."""
    path = folder / 'shared'
    Server(path).ask(b'dump')
    stop = threading.Event()
    servers = {}
    kills = checkpoints = compactions = 0

    def killer():
        rng = random.Random(seed)
        while not stop.wait(rng.uniform(.01, .08)):
            server = servers.get(rng.randrange(3))
            if server:
                server.process.kill()

    def worker(i):
        nonlocal kills, checkpoints, compactions
        rng = random.Random(seed * 10 + i)
        done, refused, receipt = [], 0, 0
        server = Server(path, cpp=i == 3)
        for n in range(each):
            if i == 3 and n % 40 == 20:
                kind = rng.choice([b'compact 100000', b'checkpoint'])
                assert server.ask(kind) == b'done\n'
                checkpoints += kind == b'checkpoint'
                compactions += kind != b'checkpoint'
            name = b'w%d-%d' % (i, n)
            if rng.random() < .25:  # Usually refused: a session with a stale view.
                request = line('observe', name, [(b'shared', b'', [])], b's%d' % i, receipt)
            elif rng.random() < .1:
                request = line('write', name, [(b'shared', name, [])])
            else:
                request = line('write', name, [(name, name * rng.choice([1, 300]), [])])
            if i < 3:
                servers[i] = server
            got = server.ask(request)
            while got is None:
                kills += 1
                server.close()
                server = servers[i] = Server(path)
                got = server.ask(request)
            if got.startswith(b'refused'):
                refused += 1
            else:
                assert got.startswith(b'revision '), got
                done.append((request, got))
                if request.startswith(b'observe'):
                    receipt = int(got.split()[1])
        servers.pop(i, None)
        return server, done, refused

    thread = threading.Thread(target=killer)
    thread.start()
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(worker, range(4)))
    stop.set()
    thread.join()
    done = [x for _, part, _ in results for x in part]
    assert kills and checkpoints and compactions
    expected = fresh_memory(path)
    for i, (server, _, _) in enumerate(results[:3]):
        memory = server.ask(b'dump')
        assert memory is None or memory == expected, i
    revisions = [int(got.split()[1]) for _, got in done]
    last = int(dump(path).split()[1])
    # A checkpoint is the only other thing that takes a revision.
    assert len(set(revisions)) == len(revisions), 'a revision was given twice'
    assert 0 <= last - len(revisions) <= checkpoints and max(revisions) <= last, (last, len(revisions), checkpoints)
    # Every acknowledged command answers the same again, from either engine.
    before = path.read_bytes()
    both = [Server(path), Server(path, cpp=True)]
    for request, got in done:
        for server in both:
            assert server.ask(request) == got, (request, got)
    assert path.read_bytes() == before and dump(path) != 'invalid\n'
    for server in [*both, *(s for s, _, _ in results)]:
        server.close()
    refused = sum(r for _, _, r in results)
    return (f'{len(done) + refused} commands, {len(done)} acknowledged and all present, {refused} refused, '
            f'{kills} processes killed and restarted, {compactions} compactions, {checkpoints} checkpoints')


def broken(seed, folder):
    """A failed call stops the process until reopen, and leaves a usable file."""
    first = line('write', b'1', [(b'a', b'one', [])])
    second = line('write', b'2', [(b'a', b'two' * 100, [])])
    failures = 0
    for n in range(1, 60):
        path = folder / f'j{n}'
        server = Server(path, env={'SHIM_AT': str(n), 'SHIM_DO': 'fail'})
        answers = [server.ask(first), server.ask(second)]
        if not all(a.startswith(b'revision') for a in answers if a):
            bad = next(i for i, a in enumerate(answers) if not a or not a.startswith(b'revision'))
            if answers[bad] and answers[bad].startswith(b'broken: errno'):
                failures += 1
                assert server.ask(first) == b'broken: reopen first\n' and server.ask(b'dump') == b'broken: reopen first\n'
                assert server.ask(b'reopen') == b'reopened\n'
                for request, revision in ((first, b'1'), (second, b'2')):
                    assert server.ask(request).split()[1] == revision, (n, request)
                assert dump(path) != 'invalid\n'
        server.close()
    assert failures > 8, failures
    return f'{failures} failed calls, each refused further work until reopen'


def locks(seed, folder):
    """dump reads under the shared lock and leaves a torn tail alone."""
    path = folder / 'j'
    server = Server(path)
    assert server.ask(line('write', b'1', [(b'a', b'one', [])])) == b'revision 1 ids 1\n'
    whole = server.ask(b'dump')
    path.write_bytes(path.read_bytes() + frame(2, b'x' * 500)[:-3])
    torn = path.read_bytes()
    with open(path, 'rb') as held:
        fcntl.flock(held, fcntl.LOCK_SH)
        assert server.ask(b'dump') == whole == fresh_memory(path) and path.read_bytes() == torn
        server.process.stdin.write(line('write', b'2', [(b'b', b'two', [])]) + b'\n')
        assert not select.select([server.process.stdout], [], [], .3)[0] and path.read_bytes() == torn
        fcntl.flock(held, fcntl.LOCK_UN)
    assert os.read(server.process.stdout.fileno(), 100) == b'revision 2 ids 2\n'
    # Between commands the lock is free.
    with open(path, 'rb') as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    # A damaged file stops the process, and stays as it was.
    damaged = path.read_bytes() + frame(9, b'x')
    path.write_bytes(damaged)
    assert server.ask(b'dump') == b'broken: damaged journal\n' and path.read_bytes() == damaged
    assert server.ask(b'dump') == b'broken: reopen first\n'
    server.close()
    return 'waited for writers only, cut a torn tail only when writing, stopped on damage'


def generated(seed, folder):
    """A retry of a write that had vectors, without them, answers as the Store."""
    maker = folder / 'compactor'
    subprocess.run(['g++', '-O1', '-std=c++20', '-pthread', HERE / 'test_compact_maker.cpp', HERE / 'store.o',
                    HERE / 'model.o', HERE / 'engine.o', '-o', maker], check=True, cwd=HERE)
    path = folder / 'j'
    subprocess.run([maker, path, '100', 'vectors'], check=True)
    retry = [(b'a', b'one', []), (b'b', b'two', [])]
    for target, ok in ((b'm', True), (b'', False), (b'n', False)):
        request = line('write', b'r1', retry, target=target)
        answers = []
        for cpp in (False, True):
            server = Server(path, cpp=cpp)
            answers.append(server.ask(request))
            server.close()
        assert same(*answers) and answers[1].startswith(b'revision') == ok, (target, answers)
    return 'a retry without vectors is the same request only with its model named'


CHECKS = [locks, broken, generated, serialized, concurrent]


def check(function, seed=1):
    with tempfile.TemporaryDirectory() as folder:
        return function(seed, Path(folder))


def timed(server, requests):
    took = []
    for request in requests:
        start = time.perf_counter()
        answer = server.ask(request)
        took.append(time.perf_counter() - start)
    return statistics.median(took) * 1e6, answer


def timing():
    """One key per command. Both processes flush twice per append."""
    for keys in (0, 20000):
        with tempfile.TemporaryDirectory() as folder:
            start = Path(folder) / 'start'
            data = bytearray(MAGIC)
            from test_groups import field, number
            for i in range(keys):
                entry = field(b'key%06d' % i) + field(b'value %d' % i) + number(0) * 3
                head = b''.join(map(field, (b'write', b'p%d' % i, b'main', b'', b''))) + number(0) + number(1)
                data += frame(i + 1, head + entry)
            start.write_bytes(data)
            took = {False: [], True: []}
            refusal = {False: [], True: []}
            for round_ in range(3):
                for cpp in (False, True):
                    path = Path(folder) / f'j{round_}{cpp}'
                    shutil.copy(start, path)
                    server = Server(path, cpp=cpp)
                    server.ask(line('write', b'open', [(b'open', b'x', [])]))
                    appends = [line('write', b'r%d' % i, [(b'key%06d' % i, b'value', [])]) for i in range(500)]
                    took[cpp].append(timed(server, appends)[0])
                    stale = [line('observe', b's%d' % i, [(b'a', b'', [])], b'me', 0) for i in range(20)]
                    median, answer = timed(server, stale)
                    assert answer.startswith(b'refused'), answer
                    refusal[cpp].append(median)
                    server.close()
            for what, times in (('append', took), ('refusal', refusal)):
                blood, cpp = (statistics.median(times[x]) for x in (False, True))
                print(f'{keys} keys: {what} Blood {blood:.0f} us, C++ Store {cpp:.0f} us', flush=True)


# A file, text in it and what replaces the first occurrence.
BUGS = {
    'record numbers answered for IDs': ('replay.blood', 'ids.push(public(state, if observe || work { visible(state, b, i) } else { state.branches[b].ids[i] }))',
                                        'ids.push(if observe || work { visible(state, b, i) } else { state.branches[b].ids[i] })'),
    'expired request forgotten': ('replay.blood', 'state.requests.insert(s[request.start..request.end].to_vec(), Done { revision: 0, ids: [], body: Span { start: 0, end: 0 } })', ''),
    'generated retry compared with vectors': ('write.blood', 'stored.view_of() == body', 'false'),
    'listing jumps past the last change': ('replay.blood', 'logs[at][0].revision), last_touch)', 'logs[at][0].revision), 0)'),
    'refusal not decided before the state changes': ('write.blood', 'if !why.is_empty() { fail Denied.Refused(why) }', ''),
    'reader cuts a torn tail': ('write.blood', 'if writer && j.end < size {', 'if j.end < size {'),
    'works on after a failure': ('serve.blood', '    broken = true\n', ''),
    'replaced file not noticed': ('write.blood', 'else { forget(mut j) }', 'else { size = j.end }'),
    'lock kept between commands': ('serve.blood', 'lock(j.fd, 8)?', ''),
    'descriptor left locked by a failed open': ('write.blood', '        errdefer close(fd)\n', ''),
}


def plant(bug):
    name, old, new = BUGS[bug]
    with tempfile.TemporaryDirectory() as top:
        folder = Path(top) / 'experiments' / 'blood'
        shutil.copytree(HERE, folder, ignore=shutil.ignore_patterns('.blood', '__pycache__'))
        (Path(top) / 'native').symlink_to(HERE.parent.parent / 'native')
        source = (folder / name).read_text()
        assert old in source, bug
        (folder / name).write_text(source.replace(old, new, 1))
        for entry, out in (('write_main', 'write'), ('serve_main', 'serve'), ('replay_main', 'replay')):
            built = subprocess.run(['blood', 'build', '--release', f'inspect.{entry}', '-o', out],
                                   cwd=folder, capture_output=True)
            assert not built.returncode, (bug, built.stdout, built.stderr)
        checks = [['verify_serve.py', '--only', f.__name__] for f in CHECKS]
        checks += [['verify_write.py', '--only', x] for x in ('alternating', 'refused', 'replaced')] + [['test_base.py']]

        def fails(args):
            try:
                return subprocess.run([sys.executable, *args], cwd=folder, capture_output=True, timeout=600).returncode
            except subprocess.TimeoutExpired:
                return True

        with ThreadPoolExecutor(2) as pool:
            caught = [a[-1] for a, bad in zip(checks, pool.map(fails, checks)) if bad]
    return f'{bug}: ' + ('caught by ' + ', '.join(caught) if caught else 'NOT CAUGHT')


def main():
    if sys.argv[1:] == ['--plant']:
        with ThreadPoolExecutor(3) as pool:  # Each plant has its own copy.
            for result in pool.map(plant, BUGS):
                print(result, flush=True)
    elif sys.argv[1:] == ['--time']:
        timing()
    elif sys.argv[1:2] == ['--only']:
        print(check(next(f for f in CHECKS if f.__name__ == sys.argv[2])))
    else:
        seed = int(sys.argv[1]) if sys.argv[1:] else 1
        for function in CHECKS:
            print(f'{function.__name__}: {check(function, seed)}', flush=True)


if __name__ == '__main__':
    main()
