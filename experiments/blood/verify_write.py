"""Compare write with the real C++ Store on synthetic journals.

Usage: verify_write.py [SEED]    run every check
       verify_write.py --plant   plant bugs in write.blood and see what notices
Build write, write_reference, write_shim.so, replay and store_reference first.
"""
import fcntl
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_groups import field, frame, number

HERE = Path(__file__).resolve().parent
PRELOAD = 'DYLD_INSERT_LIBRARIES' if sys.platform == 'darwin' else 'LD_PRELOAD'
WRITE = os.environ.get('WRITE', str(HERE / 'write'))
MAGIC = b'TRAG0001'
DONE = -signal.SIGKILL


def run(args, env=None):
    env = dict(os.environ, **{PRELOAD: str(HERE / 'write_shim.so')}, **env) if env else None
    return subprocess.run(args, capture_output=True, env=env, timeout=60)


# A command is (op, request, session, expected, entries); an entry is
# (key, text, inputs). Keys, texts and IDs are bytes, as they reach argv.
def command(op, request, entries=(), session=b'', expected=0):
    return op, request, session, expected, list(entries)


def put(request, key, text=b'x', inputs=b'-'):
    return command('write', request, [(key, text, inputs)])


def blood(path, c, env=None):
    op, request, session, expected, entries = c
    args = [WRITE, path.parent, path.name, op, request]
    if op != 'write':
        args += [session, str(expected)]
    for key, text, inputs in entries:
        args += [key] if op == 'observe' else [key, text, inputs]
    return run(args, env)


def cpp(path, c, target=b'', branch=b'main', env=None):
    op, request, session, expected, entries = c
    return run([HERE / 'write_reference', path, op, request, session, str(expected), target, branch,
                *[x for e in entries for x in e]], env)


def answer(result):
    """What a caller learns. Refusals differ only in their wording."""
    assert result.returncode in (0, 1), result
    return result.returncode, result.stdout


def dump(path):
    """The journal as the C++ Store and as replay read it. They must agree."""
    # The Store writes an image beside a journal, so read a copy.
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / 'copy'
        shutil.copy(path, copy)
        store = run([HERE / 'store_reference', copy]).stdout.decode().removesuffix('end\n')
    with open(path, 'rb') as data:
        replay = subprocess.run([HERE / 'replay'], stdin=data, capture_output=True, check=True).stdout.decode()
    assert store == replay, (store, replay)
    return store


def base(path):
    """A small history made by the Store: two values and one session."""
    for c in (command('write', b'b1', [(b'a', b'one', b'-'), (b'b', b'two', b'-')]),
              command('observe', b'b2', [(b'a', b'', b'-'), (b'c', b'', b'-')], b'me', 1)):
        assert cpp(path, c).returncode == 0
    return path.read_bytes()


def engine(path, *args):
    result = run([HERE / 'write_reference', path, *args])
    assert result.returncode == 0, result


def compacted(start, folder, keep):
    """A journal the Store compacted."""
    path = folder / f'compacted{keep}'
    path.write_bytes(start)
    engine(path, '--compact', str(keep))
    return path.read_bytes()


def checkpointed(start, folder):
    path = folder / 'checkpointed'
    path.write_bytes(start)
    engine(path, '--checkpoint')
    return path.read_bytes()


def torn(seq):
    return frame(seq, b'x' * 500)[:-3]


def alternating(seed, folder, env=None, files=6, steps=270):
    """The same commands go to a file with random writers and to one that only
    the Store writes. Answers and bytes must match after every command."""
    rng = random.Random(seed)
    total = accepted = written = 0
    compactions = checkpoints = expired = 0
    for number_ in range(files):
        mixed, pure = folder / f'mixed{number_}', folder / f'pure{number_}'
        head, receipts, high, sent = 0, {}, 0, []
        keys = [b'a', b'b', b'ab', b'\xff\x01', 'é'.encode(), b'k' * 60, b'two words', b'-', b'..']
        values = {}
        text = lambda: bytes(rng.randrange(1, 256) for _ in range(rng.choice([1, 8, 40, 6000])))
        for step in range(steps):
            if rng.random() < .03:
                # The Store rewrites the shared history. Both files then get
                # the same bytes, so later answers and bytes still must match.
                if rng.random() < .6:
                    engine(mixed, '--compact', str(rng.choice([1, 2, 10, 40, 100000])))
                    compactions += 1
                else:
                    engine(mixed, '--checkpoint')
                    checkpoints += 1
                for side in (mixed, pure):
                    side.with_name(side.name + '-index').unlink(missing_ok=True)
                shutil.copy(mixed, pure)
                assert dump(mixed) != 'invalid\n'
            roll = rng.random()
            request = b'r%d' % step
            agent = rng.choice([b'one', b'two', b'three'])
            receipt = receipts.get(agent, 0)
            chosen = rng.sample(keys, rng.randrange(1, 4))
            usable = [i for k, i in values.items() if k not in chosen]
            inputs = lambda: (b','.join(b'%d' % i for i in rng.sample(usable, min(len(usable), 2)))
                              if usable and rng.random() < .4 else b'-')
            entries = [(k, b'' if rng.random() < .1 else text(), inputs()) for k in chosen]
            entries = [(k, t, i if t else b'-') for k, t, i in entries]
            extra = None
            if sent and roll < .06:
                c = rng.choice(sent)  # A retry.
            elif sent and roll < .09:
                old = rng.choice(sent)
                c = put(old[1], b'other', text())
            elif roll < .35:
                c = command('write', request, entries)
            elif roll < .55:
                c = command('observe', request, [(k, b'', b'-') for k in chosen], agent, max(head, receipt))
            elif roll < .75:
                c = command('publish', request, entries, agent, receipt)
            elif roll < .85:
                # Only the Store writes these; write has to replay them.
                op = rng.choice(['ack', 'work'])
                found = [(k, b'', b'-') for k in rng.sample(sorted(values), min(2, len(values)))]
                c = command(op, request, [] if op == 'ack' else found, agent, max(head, receipt))
                extra = True
            elif roll < .92:
                op = rng.choice(['observe', 'publish'])
                c = command(op, request, [(k, b'', b'-') for k in chosen] if op == 'observe' else entries, agent,
                            rng.choice([0, receipt + 1, head + 7, 2**64 - 1]))
            else:
                c = put(request, *rng.choice([(b'', b'x'), (b'k' * 4097, b'x'), (b'a', b'x', b'0'),
                                              (b'a', b'x', b'%d' % (high + 1)), (b'a', b'', b'1')]))
            use_blood = not extra and c[0] in ('write', 'observe', 'publish') and rng.random() < .65
            got = blood(mixed, c, env) if use_blood else cpp(mixed, c)
            want = cpp(pure, c)
            assert answer(got) == answer(want), (seed, number_, step, c, got, want)
            expired += b'expired' in got.stderr
            assert mixed.read_bytes() == pure.read_bytes(), (seed, number_, step, c)
            total += 1
            written += use_blood
            if got.returncode:
                continue
            accepted += 1
            words = got.stdout.split()
            revision, ids = int(words[1]), [int(x) for x in words[3:]]
            if c in sent:
                continue
            if not extra:
                sent.append(c)
            if c[0] in ('write', 'publish'):
                head = revision
                for (k, _, _), i in zip(c[4], ids):
                    values.pop(k, None)
                    if i:
                        values[k] = i
                        high = max(high, i)
                # Records built on a replaced value are gone; ask the Store.
                alive = {bytes.fromhex(x.split()[0]) for x in dump(mixed).splitlines()[1:]}
                values = {k: v for k, v in values.items() if k in alive}
            if c[0] == 'work':
                head = revision
            if c[0] in ('observe', 'publish', 'ack', 'work'):
                receipts[c[2]] = revision
        assert dump(mixed) == dump(pure) != 'invalid\n'
    assert env or accepted >= 500 and compactions and checkpoints and expired, (accepted, compactions, expired)
    return (f'{total} commands on {files} files, {written} by write, {accepted} accepted, '
            f'{compactions} compactions, {checkpoints} checkpoints, {expired} expired retries')


def concurrent(folder):
    """Four processes at a time: write, the Store, and Store bursts that group."""
    path = folder / 'shared'
    base(path)

    def one(i):
        if i % 50 == 17:  # Keeps everything, but replaces the file under the others.
            engine(path, '--compact', '100000')
            return []
        if i % 20 == 3:
            result = run([HERE / 'write_reference', path, '--burst', f'g{i}-', '5'])
            assert result.returncode == 0, result
            return [(line.split()[0].encode(), line.split()[2], line.split()[4]) for line in result.stdout.decode().splitlines()]
        name = b'n%d' % i
        result = (cpp if i % 3 == 0 else blood)(path, put(name, name, name))
        assert result.returncode == 0, result
        words = result.stdout.decode().split()
        return [(name, words[1], words[3])]

    with ThreadPoolExecutor(4) as pool:
        done = [x for part in pool.map(one, range(400)) for x in part]
        # One request from several writers at once is written once.
        same = list(pool.map(lambda i: answer((cpp if i % 2 else blood)(path, put(b'same', b'same'))), range(40)))
    assert len(set(same)) == 1 and same[0][0] == 0, set(same)
    lines = dump(path).splitlines()
    last = int(lines[0].split()[1])
    revisions = sorted(int(r) for _, r, _ in done) + [int(same[0][1].split()[1])]
    assert revisions == list(range(3, last + 1)), (len(done), last)
    stored = {bytes.fromhex(k): (bytes.fromhex(v), i, r) for k, v, i, r in (x.split() for x in lines[1:])}
    for name, revision, record in done:
        assert stored[name] == (name, record, revision), name
    return f'{len(done) + 1} commands, revisions 3..{last} with no gap or repeat'


def cases(folder):
    """Starting files and commands for the fault and order checks."""
    start = base(folder / 'start')
    change = command('write', b'new', [(b'a', b'changed' * 2000, b'-'), (b'd', b'four', b'2')])
    return [('append', start, change),
            ('observe', start, command('observe', b'new', [(b'b', b'', b'-')], b'me', 2)),
            ('publish', start, command('publish', b'new', [(b'a', b'mine', b'-')], b'me', 2)),
            ('torn tail', start + torn(3), change),
            ('retry', start, put(b'b1', b'a')),
            ('new file', None, put(b'new', b'a', b'first' * 2000)),
            ('compacted', compacted(start, folder, 100), change),
            ('compacted torn tail', compacted(start, folder, 1) + torn(3), change),
            ('compacted retry', compacted(start, folder, 100), put(b'b1', b'a')),
            ('checkpointed', checkpointed(start, folder), change)]


def fresh(folder, data):
    path = Path(tempfile.mkdtemp(dir=folder)) / 'j'
    if data is not None:
        path.write_bytes(data)
    return path


def steps(folder, data, c):
    """The calls write makes for one command, as (name, fd, size)."""
    path, log = fresh(folder, data), folder / 'log'
    log.unlink(missing_ok=True)
    result = blood(path, c, {'SHIM_LOG': str(log)})
    return [(name, int(fd), int(size)) for _, name, fd, size in (x.split() for x in log.read_text().splitlines())], result


def faults(folder, wanted):
    """Disturb every call in turn and see what is left behind."""
    counts = {}
    for name, data, c in cases(folder):
        if name.endswith('retry'):  # The saved command is b1 with its own arguments.
            c = command('write', b'b1', [(b'a', b'one', b'-'), (b'b', b'two', b'-')])
        clean = fresh(folder, data)
        expected = blood(clean, c)
        assert expected.returncode == 0, (name, expected)
        before = 'revision 0 tail 0\n' if data is None else dump(fresh(folder, data))
        after = dump(clean)
        calls, _ = steps(folder, data, c)
        for n, (call, fd, size) in enumerate(calls, 1):
            for what in wanted:
                if what == 'half' and call != 'pwrite' or what == 'short' and call not in ('pread', 'pwrite', 'read', 'write'):
                    continue
                path = fresh(folder, data)
                result = blood(path, c, {'SHIM_AT': str(n), 'SHIM_DO': what})
                where = name, n, call, size, what, result
                counts[what] = counts.get(what, 0) + 1
                acknowledged = b'revision' in result.stdout
                if what in ('kill', 'after', 'half'):
                    assert result.returncode == DONE, where
                elif what in ('fail', 'eintr') and call == 'fstat' and n < [x[0] for x in calls].index('flock'):
                    # std only takes a size hint from it while reading the arguments.
                    assert result.returncode == 0 and result.stdout == expected.stdout, where
                elif what == 'short' or what == 'eintr' and call not in ('fsync', 'fstat', 'fstatat'):
                    assert result.returncode == 0 and result.stdout == expected.stdout, where
                    assert path.read_bytes() == clean.read_bytes(), where
                else:
                    assert result.returncode == 2 and not acknowledged, where
                if not path.exists():
                    assert data is None and not acknowledged, where
                    continue
                left = path.read_bytes()
                if data is None and 0 < len(left) < 8:  # Neither engine opens half a magic number.
                    assert dump(path) == 'invalid\n', where
                    continue
                if not left:
                    assert data is None and not acknowledged, where
                    seen = None
                else:
                    seen = dump(path).split(' tail ')[0], dump(path).split('\n', 1)[1]
                wholly = [(x.split(' tail ')[0], x.split('\n', 1)[1]) for x in (before, after)]
                assert seen in (None, *wholly), (where, seen)
                if acknowledged:
                    assert seen == wholly[1], (where, seen)
                # Both engines carry on, and the retry gets one answer.
                copy = fresh(folder, left)
                retry, again = blood(path, c), cpp(copy, c)
                assert retry.returncode == 0 and answer(retry) == answer(again), (where, retry, again)
                assert retry.stdout == expected.stdout and path.read_bytes() == copy.read_bytes(), where
                assert dump(path) == after, where
    return ', '.join(f'{v} {k}' for k, v in counts.items())


def killed(folder):
    return faults(folder, ['kill', 'after', 'half'])


def failed(folder):
    return faults(folder, ['fail', 'eintr', 'short'])


def noisy(folder):
    return alternating(2, folder, {'SHIM_NOISY': '1'}, 1, 120) + ' with every transfer short or interrupted'


def order(folder):
    """The calls on the journal, in the order Journal makes them."""
    shapes = {}
    for name, data, c in cases(folder):
        calls, result = steps(folder, data, c)
        assert result.returncode == (1 if name.endswith('retry') else 0), (name, result)
        start = next((i for i, x in enumerate(calls) if x[0] == 'flock'), None)
        assert start is not None, (name, 'no lock', calls)
        journal = calls[start][1]
        words = []
        for call, fd, size in calls[start:]:
            where = 'journal' if fd == journal else 'out' if fd == 1 else 'err' if fd == 2 else 'dir'
            if call == 'write' and where == 'err':
                continue
            word = f'{call} {where}' + (f' {size}' if call == 'pwrite' and size in (8, 32) else '')
            if not words or word != words[-1] or call != 'pread':
                words.append(word)
        shapes[name] = words
    opened = ['flock journal', 'fstat journal', 'fstatat dir', 'pread journal']
    frame_ = ['pwrite journal 32', 'pwrite journal', 'fsync journal', 'pwrite journal 8', 'fsync journal', 'write out']
    for name in ('append', 'observe', 'publish'):
        assert shapes[name] == opened + frame_, (name, shapes[name])
    assert shapes['torn tail'] == opened + ['ftruncate journal', 'fsync journal'] + frame_, shapes['torn tail']
    assert shapes['retry'] == opened, shapes['retry']
    assert shapes['new file'] == opened[:3] + ['pwrite journal 8', 'fsync journal', 'fsync dir', 'pread journal'] + frame_, \
        shapes['new file']
    calls, _ = steps(folder, base(fresh(folder, None)), command('write', b'b1', [(b'a', b'one', b'-'), (b'b', b'two', b'-')]))
    assert [x[0] for x in calls[-2:]] == ['fsync', 'write'], calls
    assert shapes['compacted'] == shapes['checkpointed'] == opened + frame_, shapes
    assert shapes['compacted torn tail'] == shapes['torn tail'] and shapes['compacted retry'] == opened, shapes
    return ', '.join(shapes)


def refused(folder):
    """Refusals match the Store. Only a torn tail is ever cut, as the Store cuts it."""
    path = folder / 'start'
    start = base(path)
    assert cpp(path, put(b'b3', b'a', b'newer', b'2')).returncode == 0
    moved = path.read_bytes()
    bad = [put(b'b1', b'z'), put(b'', b'z'), put(b'n', b''), put(b'n', b'k' * 4097), 
           put(b'n', b'z', b'x', b'0'), put(b'n', b'z', b'x', b'9'), put(b'n', b'z', b'x', b'4294967295'),
           put(b'n', b'a', b'x', b'1'), command('write', b'n'),
           command('write', b'n', [(b'z', b'1', b'-'), (b'z', b'2', b'-')]),
           command('observe', b'n', [(b'a', b'', b'-')], b'', 3), command('observe', b'n', [], b'you', 3),
           command('observe', b'n', [(b'a', b'', b'-')], b'you', 1),
           command('observe', b'n', [(b'a', b'', b'-')], b'me', 3),  # Pending correction.
           command('publish', b'n', [(b'a', b'y', b'-')], b'me', 2),
           command('publish', b'n', [(b'a', b'y', b'-')], b'you', 0)]
    for data in (moved, moved + torn(4)):
        for c in bad:
            one, two = fresh(folder, data), fresh(folder, data)
            got, want = blood(one, c), cpp(two, c)
            assert got.returncode == want.returncode == 1, (c, got, want)
            assert one.read_bytes() == two.read_bytes() == moved, c
    for c in [command('publish', b'n', [(b'b', b'y', b'-')], b'me', 2),
              command('publish', b'n', [(b'a', b'y', b'2')], b'me', 2)]:
        one, two = fresh(folder, start), fresh(folder, start)
        assert answer(blood(one, c)) == answer(cpp(two, c)) and one.read_bytes() == two.read_bytes() == start
    # Damaged or unsupported: byte-for-byte unchanged, torn tail and all.
    write = put(b'n', b'z')
    flip = lambda at: moved[:at] + bytes([moved[at] ^ 1]) + moved[at + 1:]
    damaged = [b'TRA', b'NOTAJRNL' + moved[8:], flip(8), flip(16), flip(40), flip(len(moved) - 1),
               moved + b'\0' * 32, moved + frame(9, b'x'), moved + frame(4, b'junk') + torn(5),
               flip(45) + torn(4), b'TRAG0002' + moved[8:], moved + frame(4, b'POST0001'),
               moved + frame(4, b'POST0002') + torn(5)]
    for data in damaged:
        one, two = fresh(folder, data), fresh(folder, data)
        got, want = blood(one, write), cpp(two, write)
        assert got.returncode == want.returncode == 1, (data[:50], got, want)
        assert one.read_bytes() == two.read_bytes() == data, data[:50]
    rng = random.Random(3)
    squeezed = compacted(moved, folder, 1)
    kept = compacted(moved, folder, 100)
    # A request compaction retired stays refused; a kept one still answers.
    for c, data in [(put(b'b1', b'z'), squeezed), (put(b'b1', b'a'), squeezed), (put(b'b1', b'z'), kept),
                    (put(b'n', b'z', b'x', b'1'), squeezed)]:
        for tail in (b'', torn(4)):
            one, two = fresh(folder, data + tail), fresh(folder, data + tail)
            got, want = blood(one, c), cpp(two, c)
            assert got.returncode == want.returncode == 1, (c, got, want)
            assert one.read_bytes() == two.read_bytes() == data, c
    one = fresh(folder, squeezed)
    assert b'expired' in blood(one, put(b'b1', b'a')).stderr
    for start_ in (moved, squeezed, kept):
        for _ in range(150):
            data = bytearray(start_)
            at = rng.randrange(len(data))
            data[at] ^= 1 << rng.randrange(8)
            data = bytes(data[:rng.randrange(8, len(data) + 1)] if rng.random() < .3 else data)
            one, two = fresh(folder, data), fresh(folder, data)
            got, want = blood(one, write), cpp(two, write)
            assert answer(got) == answer(want) and one.read_bytes() == two.read_bytes(), (at, got, want)
    return f'{2 * len(bad) + 10} refused commands, {len(damaged)} damaged files, 450 bit flips'

def paths(folder):
    inside, outside = folder / 'inside', folder / 'outside'
    inside.mkdir()
    outside.mkdir()
    start = base(outside / 'victim')
    (inside / 'link').symlink_to(outside / 'victim')
    (inside / 'dangling').symlink_to(outside / 'absent')
    (inside / 'hard').hardlink_to(outside / 'victim')
    (inside / 'sub').mkdir()
    os.mkfifo(inside / 'pipe')
    (folder / 'alias').symlink_to(inside)
    names = ['link', 'dangling', 'hard', 'sub', 'pipe', '..', '.', '', '../outside/victim', 'sub/j',
             str(outside / 'victim')]
    for directory, name in [(inside, n) for n in names] + [(folder / 'alias', 'j'), (inside / 'absent', 'j')]:
        result = run([WRITE, directory, name, 'write', 'n', 'z', 'x', '-'])
        assert result.returncode in (1, 2) and not result.stdout, (directory, name, result)
    assert (outside / 'victim').read_bytes() == start and not (outside / 'absent').exists()
    assert sorted(x.name for x in outside.iterdir()) == ['victim'] and not (inside / 'j').exists()
    for args in (['write'], ['nothing', 'n'], ['observe', 'n', 'me'], ['write', 'n', 'z'],
                 ['write', 'n', 'z', 'x', '1,'], ['publish', 'n', 'me', '-1', 'z', 'x', '-']):
        result = run([WRITE, inside, 'j', *args])
        assert result.returncode == 2 and not (inside / 'j').exists(), (args, result)
    return f'{len(names) + 2} paths and 6 bad command lines refused'


def replaced(folder):
    """write waits for the lock, then leaves a file that lost its name."""
    for change in ('renamed over', 'removed', 'moved aside', 'moved away'):
        path, other = fresh(folder, None), fresh(folder, None)
        start = base(path)
        base(other)
        assert cpp(other, put(b'b3', b'z')).returncode == 0
        with open(path, 'rb') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with subprocess.Popen([WRITE, path.parent, path.name, 'write', 'n', 'y', 'x', '-'],
                                  stdout=subprocess.PIPE) as writer:
                time.sleep(.3)
                assert writer.poll() is None and path.read_bytes() == start, 'did not wait for the lock'
                if change == 'removed':
                    path.unlink()
                if change.startswith('moved'):
                    path.rename(path.parent / 'aside')
                if change in ('renamed over', 'moved aside'):
                    other.rename(path)
                fcntl.flock(held, fcntl.LOCK_UN)
                out = writer.communicate(timeout=30)[0]
            assert held.read() == start, (change, 'wrote to the old file')
        gone = change in ('removed', 'moved away')  # A new journal takes its place.
        assert out == (b'revision 1 ids 1\n' if gone else b'revision 4 ids 4\n'), (change, out)
    return 'waited for the lock, then followed the name past a renamed, removed or moved file'


CHECKS = [order, concurrent, replaced, paths, refused, killed, failed, noisy]


def check(function, seed=1):
    with tempfile.TemporaryDirectory() as folder:
        if function is alternating:
            return alternating(seed, Path(folder))
        return function(Path(folder))


# Text in write.blood and what replaces its first occurrence.
BUGS = {
    'no lock': ('std.os.Libc.flock(fd, operation)?', 'std.os.Libc.flock(fd, 8)?'),
    'answer without the last fsync': ('    flush_file(j.fd)?\n    for i in 0..8u64', '    for i in 0..8u64'),
    'no fsync before COMMIT08': ('    flush_file(j.fd)?\n    // COMMIT08', '    // COMMIT08'),
    'no directory fsync': ('        flush_file(j.dir)?\n', ''),
    'no tail cut': ('        cut(j.fd, j.end)?\n', ''),
    'short write ignored': ('        continue(done + n.to_u64())\n', '        break\n'),
    'no replaced-file check': ('if std.sys.stat_dev(now) == std.sys.stat_dev(mine) && std.sys.stat_ino(now) == std.sys.stat_ino(mine) {',
                               'if true {'),
    'follows symlinks': ('std.os.O_CREAT | platform_no_follow())?', 'std.os.O_CREAT)?'),
    'request ID reuse accepted': ('{ fail Denied.Reused }', '{}'),
    'no fsync before a saved answer': ('        flush_file(j.fd)?\n        return Answer', '        return Answer'),
}


def plant(bug):
    old, new = BUGS[bug]
    source = (HERE / 'write.blood').read_text()
    assert old in source, bug
    with tempfile.TemporaryDirectory() as folder:
        for name in HERE.glob('*.blood'):
            if name.is_file():
                shutil.copy(name, folder)
        (Path(folder) / 'write.blood').write_text(source.replace(old, new, 1))
        subprocess.run(['blood', 'build', '--release', 'inspect.write_main', '-o', 'write'],
                       cwd=folder, capture_output=True, check=True)
        def fails(function):
            return subprocess.run([sys.executable, __file__, '--only', function.__name__],
                                  env=dict(os.environ, WRITE=f'{folder}/write'), capture_output=True).returncode

        checks = [*CHECKS, alternating]
        with ThreadPoolExecutor(3) as pool:
            caught = [f.__name__ for f, failed_ in zip(checks, pool.map(fails, checks)) if failed_]
    print(f'{bug}: ' + ('caught by ' + ', '.join(caught) if caught else 'NOT CAUGHT'), flush=True)


def main():
    if sys.argv[1:] == ['--plant']:
        for bug in BUGS:  # One Blood build at a time.
            plant(bug)
    elif sys.argv[1:2] == ['--only']:
        print(check(next(f for f in [*CHECKS, alternating] if f.__name__ == sys.argv[2])))
    else:
        seed = int(sys.argv[1]) if sys.argv[1:] else 1
        for function in [alternating, *CHECKS]:
            print(f'{function.__name__}: {check(function, seed)}', flush=True)


if __name__ == '__main__':
    main()
