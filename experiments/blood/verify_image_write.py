"""Blood writes the index image byte for byte as the C++ does.

Usage: verify_image_write.py [SEED] [--plant]

Build agent_reference, write_reference, image_reference, write_shim.so and
teresis-agent first. Each case is a journal, perhaps with an older image beside
it, which both programs open from separate copies. The image each leaves must be
the same, or neither leaves one, and no temporary file may remain. Then each
file call of a write is failed or the process killed there, the folder is read
only, the journal is compacted meanwhile, and both programs write at once.
--plant breaks the writer one way at a time and expects a failure.
"""
import argparse
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from bench import prepare_alone
from test_checkpoints import journal, small, word
from verify_image import HERE, PARTS, WORDS, build, serve
from verify_replay import command, entry

NAMES = ('strings docs inputs children lengths ordinals inverses terms term_slots forms form_slots '
         'form_terms branches log changes directory pages keys key_slots history sessions seen requests '
         'request_slots request_ids events members work_keys vectors blocks narrow wide').split()


def difference(want, got):
    """Where two images first differ, by header field or part."""
    def number(image, at, size=8):
        return int.from_bytes(image[at:at + size], 'little')
    for at, name in [(8, 'bytes'), (16, 'end'), (24, 'sequence'), (32, 'floor'), (40, 'high'), (44, 'dimension'),
                     (48, 'checkpointed'), (56, 'model'), (72, 'marks')]:
        if number(want, at) != number(got, at):
            return f'header {name}: {number(want, at)} != {number(got, at)}'
    if want[80:352] != got[80:352]:
        return 'header mark list'
    for p in range(PARTS):
        parts = []
        for image in (want, got):
            offset, length = number(image, 352 + p * 24), number(image, 360 + p * 24)
            parts.append(image[offset:offset + length])
        a, b = parts
        if a != b:
            at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
            return f'part {NAMES[p]}: {len(a)} and {len(b)} bytes, first at {at}: {a[at:at + 24]!r} != {b[at:at + 24]!r}'
    return 'padding or header sum'


def open_copy(folder, name, program, journal, image):
    home = folder / name
    shutil.rmtree(home, ignore_errors=True)
    home.mkdir()
    (home / 'j.agent').write_bytes(journal)
    if image is not None:
        (home / 'j.agent-index').write_bytes(image)
        (home / 'j.agent-index').chmod(0o600)
    done = subprocess.run([HERE / program, '--db', home / 'j.agent', '--session', 'saver'], input=b'',
                          capture_output=True, timeout=900)
    assert done.returncode == 0, (program, done.returncode, done.stderr[:500])
    left = sorted(p.name for p in home.iterdir())
    assert set(left) <= {'j.agent', 'j.agent-index'}, (program, left)
    beside = home / 'j.agent-index'
    if not beside.exists():
        return None
    assert beside.stat().st_mode & 0o777 == 0o600, (program, oct(beside.stat().st_mode))
    return beside.read_bytes()


def same(folder, program, journal, image, what, seen):
    """Returns the image both wrote or kept."""
    want = open_copy(folder, 'cxx', 'agent_reference', journal, image)
    got = open_copy(folder, 'blood', program, journal, image)
    if want != got:
        (folder / 'journal').write_bytes(journal)
        why = 'only one wrote' if want is None or got is None else difference(want, got)
        raise AssertionError((what, why, None if want is None else len(want), None if got is None else len(got)))
    seen[what + (' none' if want is None else ' kept' if want == image else ' written')] += 1
    if want not in (None, image):
        for name in NAMES:
            length = int.from_bytes(want[360 + NAMES.index(name) * 24:368 + NAMES.index(name) * 24], 'little')
            seen['filled ' + name] += length > 0
    return want


def tell(path, *args):
    subprocess.run([HERE / 'write_reference', path, *args], capture_output=True, timeout=300)


def grow(path, rng, count, tag, checkpoints=0):
    """More revisions, past what a new image is worth, with every kind of command."""
    store = subprocess.Popen([HERE / 'write_reference', path, '--serve'], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
    number, receipts, heads, branches = 0, {}, {}, ['main']

    def hexed(text):
        return text.encode().hex() or '-'

    def say(op, branch='main', session='', expected=0, target='', entries=()):
        nonlocal number
        number += 1
        words = [op, hexed(f'{tag}{number}'), hexed(session), str(expected), hexed(target), hexed(branch)]
        for key, text, inputs in entries:
            words += [hexed(key), hexed(text), inputs]
        store.stdin.write(' '.join(words) + '\n')
        store.stdin.flush()
        reply = store.stdout.readline().split()
        return int(reply[1]) if reply[0] == 'revision' else None

    keys = [f'area/{i}' for i in range(30)] + ['a/b/c', 'plain'] + [f'new/{tag}/{i}' for i in range(20)]
    for _ in range(count):
        branch, roll = rng.choice(branches), rng.random()
        if rng.random() < checkpoints:
            store.stdin.write('checkpoint\n')
            store.stdin.flush()
            store.stdout.readline()
        if roll < .6:
            entries = []
            for key in rng.sample(keys, rng.randrange(1, 4)):
                value = '' if rng.random() < .08 else ' '.join(rng.choice(WORDS + [f'{tag}{rng.randrange(400)}'])
                                                               for _ in range(rng.randrange(1, 9)))
                entries.append((key, value, '-'))
            done = say('write', branch, entries=entries)
            if done:
                heads[branch] = done
        elif roll < .62 and len(branches) < 4:
            done = say('fork', branch, target=f'{tag}-{number}')
            if done:
                branches.append(f'{tag}-{number - 1}')
                heads[branches[-1]] = done
        elif roll < .64 and len(branches) > 1:
            child = rng.choice(branches[1:])
            done = say('merge', 'main', target=child)
            if done:
                branches.remove(child)
                heads['main'] = done
        else:
            # A session's next command names the newer of its receipt and the
            # branch's head; a change it has not acknowledged refuses it.
            agent = f'{tag}-{rng.choice(["one", "two"])}'
            who = (branch, agent)
            op = rng.choice(['observe', 'work', 'work', 'publish'])
            named = rng.sample(keys[:12], rng.randrange(1, 4))
            expected = receipts.get(who, 0) if op == 'publish' else max(heads.get(branch, 0), receipts.get(who, 0))
            entries = [(k, f'{tag} published' if op == 'publish' else '', '-') for k in named]
            done = say(op, branch, agent, expected, entries=entries)
            if done:
                receipts[who] = done
                if op != 'observe':
                    heads[branch] = done
            else:
                done = say('ack', branch, agent, max(heads.get(branch, 0), receipts.get(who, 0)))
                if done:
                    receipts[who] = done
    store.stdin.close()
    assert store.wait() == 0


def old_segments():
    """A checkpoint from before Chinese and Japanese were split, which the Store
    splits as it reads: runs, pieces beside them and a plain word."""
    write = command(b'write', b'r1', [entry(b'a', '東京都 会議室 x 東京'.encode()), entry(b'b', '大阪府庁 x'.encode())])
    words = [word('東京都'.encode(), (1, 1)), word('会議室'.encode(), (1, 1)), word(b'x', (1, 1), (2, 1)),
             word('東京'.encode(), (1, 1)), word('大阪府庁'.encode(), (2, 1))]
    return journal([write, b'POST0001' + small(0) + small(2) + b''.join(words)])


ASK = (json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                   'params': {'name': 'memory_find', 'arguments': {'query': 'deploy oslo backup'}}}) + '\n').encode()
PRELOAD = 'DYLD_INSERT_LIBRARIES' if sys.platform == 'darwin' else 'LD_PRELOAD'


def shimmed(home, **env):
    return subprocess.Popen([HERE / 'teresis-agent', '--db', home / 'j.agent', '--session', 'saver'],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=dict(os.environ, **{PRELOAD: str(HERE / 'write_shim.so')}, **env))


def fresh(folder, journal):
    home = folder / 'fault'
    shutil.rmtree(home, ignore_errors=True)
    home.mkdir()
    (home / 'j.agent').write_bytes(journal)
    return home


def writing(folder, journal):
    """The file calls of one open that writes an image: all, and where the write starts."""
    home = fresh(folder, journal)
    log = folder / 'calls'
    log.unlink(missing_ok=True)
    child = shimmed(home, SHIM_LOG=str(log))
    answer, errors = child.communicate(ASK, timeout=300)
    assert child.returncode == 0 and (home / 'j.agent-index').exists(), errors
    calls = [line.split()[1] for line in log.read_text().splitlines()]
    start = len(calls) - 1 - calls[::-1].index('openat')
    end = calls.index('rename') + 2
    # One write per part and the header, all flushed before the rename.
    tail = ['ftruncate', 'fsync', 'flock', 'fstat', 'fstatat', 'rename', 'flock']
    wrote = calls[start + 1:end - len(tail)]
    assert wrote and set(wrote) == {'pwrite'} and calls[end - len(tail):end] == tail, calls[start:end]
    return calls, start, end, answer


def faults(folder, journal, image, seen):
    calls, start, end, answer = writing(folder, journal)
    for n in range(start + 1, end + 1):
        name = calls[n - 1]
        for what in ['kill', 'after', 'fail'] + (['half', 'short', 'eintr'] if name == 'pwrite' else []):
            home = fresh(folder, journal)
            child = shimmed(home, SHIM_AT=str(n), SHIM_DO=what)
            got, errors = child.communicate(ASK, timeout=300)
            beside = home / 'j.agent-index'
            held = beside.read_bytes() if beside.exists() else None
            left = sorted(p.name for p in home.iterdir() if p.name not in ('j.agent', 'j.agent-index'))
            assert (home / 'j.agent').read_bytes() == journal, (name, n, what, 'journal changed')
            assert held in (None, image), (name, n, what, 'half an image')
            if what in ('kill', 'after', 'half'):
                assert child.returncode == -signal.SIGKILL, (name, n, what, child.returncode)
                assert len(left) <= 1 and all(x.startswith('j.agent-index.') for x in left), (name, n, what, left)
            else:
                assert child.returncode == 0 and got == answer, (name, n, what, child.returncode, errors[:300])
                assert not left, (name, n, what, left)
                if what in ('short', 'eintr'):
                    assert held == image, (name, n, what, 'no image')
            # Whatever was left, the next open answers and ends with the right image.
            after = shimmed(home)
            got, errors = after.communicate(ASK, timeout=300)
            assert after.returncode == 0 and got == answer, (name, n, what, errors[:300])
            assert beside.read_bytes() == image, (name, n, what)
            seen[f'fault {what}'] += 1


def refused(folder, journal, seen):
    """A folder that takes no new file costs only speed, as in the C++."""
    _, _, _, answer = writing(folder, journal)
    home = fresh(folder, journal)
    home.chmod(0o500)
    try:
        for program in ['agent_reference', 'teresis-agent']:
            done = subprocess.run([HERE / program, '--db', home / 'j.agent', '--session', 'saver'], input=ASK,
                                  capture_output=True, timeout=300)
            assert done.returncode == 0 and done.stdout == answer, (program, done.stderr[:300])
            assert [p.name for p in home.iterdir()] == ['j.agent'], program
    finally:
        home.chmod(0o700)
    seen['read only'] += 1


def replaced(folder, journal, seen):
    """A journal compacted while its image is made gets none of the old one."""
    calls, start, end, _ = writing(folder, journal)
    home = fresh(folder, journal)
    child = shimmed(home, SHIM_AT=str(start + calls[start:end].index('flock') + 1), SHIM_DO='stop')
    _, status = os.waitpid(child.pid, os.WUNTRACED)
    assert os.WIFSTOPPED(status), status
    subprocess.run([HERE / 'write_reference', home / 'j.agent', '--compact', '100000'], check=True,
                   capture_output=True, timeout=300)
    os.kill(child.pid, signal.SIGCONT)
    _, errors = child.communicate(ASK, timeout=300)
    assert child.returncode == 0, errors[:300]
    assert [p.name for p in home.iterdir()] == ['j.agent'], sorted(p.name for p in home.iterdir())
    seen['compacted meanwhile'] += 1


def together(folder, journal, image, seen):
    for turn in range(12):
        home = fresh(folder, journal)
        programs = ['agent_reference', 'teresis-agent'] * 2
        children = [subprocess.Popen([HERE / p, '--db', home / 'j.agent', '--session', 'saver'],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    for p in (programs if turn % 2 else programs[::-1])]
        answers = set()
        for child in children:
            got, errors = child.communicate(ASK, timeout=600)
            assert child.returncode == 0, errors[:300]
            answers.add(got)
        assert len(answers) == 1, answers
        assert sorted(p.name for p in home.iterdir()) == ['j.agent', 'j.agent-index'], list(home.iterdir())
        assert (home / 'j.agent-index').read_bytes() == image
        seen['both at once'] += 1


def run(seed, folder, program, seen):
    rng = random.Random(seed)
    path = folder / 'j.agent'
    build(path, rng, rng.choice([900, 2000]))
    grow(path, rng, 300, 'start')
    Path(str(path) + '-index').unlink(missing_ok=True)
    first = same(folder, program, path.read_bytes(), None, 'fresh', seen)
    assert first is not None
    data = path.read_bytes()
    faults(folder, data, first, seen)
    refused(folder, data, seen)
    replaced(folder, data, seen)
    together(folder, data, first, seen)
    # Each reads the image the other wrote, with the same answers.
    theirs = open_copy(folder, 'blood', program, data, None)
    serve(folder, data, theirs, 'cross', seen)
    same(folder, program, path.read_bytes(), first, 'own image', seen)
    # Too little to replay, then enough, on top of the image; twice over.
    image = first
    for turn, count in enumerate([20, 600, 900]):
        grow(path, rng, count, f't{turn}x')
        image = same(folder, program, path.read_bytes(), image, f'on image {count}', seen)
    same(folder, program, path.read_bytes(), None, 'grown afresh', seen)

    marked = folder / 'm.agent'
    grow(marked, rng, 900, 'm', checkpoints=.01)
    held = same(folder, program, marked.read_bytes(), None, 'checkpoints', seen)
    grow(marked, rng, 900, 'n', checkpoints=.01)
    same(folder, program, marked.read_bytes(), held, 'checkpoints on image', seen)

    early = folder / 'old.agent'
    early.write_bytes(old_segments())
    grow(early, rng, 500, 'o')
    assert same(folder, program, early.read_bytes(), None, 'old segments', seen) is not None

    few = folder / 'few.agent'
    grow(few, rng, 100, 'few')
    assert same(folder, program, few.read_bytes(), None, 'few', seen) is None

    # Fewer than 256 revisions. Crossing 16,384 new records alone must
    # trigger a save, both from scratch and on top of a mapped index.
    bulk = [command(b'write', f'bulk-{i}'.encode(),
                    [entry(f'key-{j}'.encode(), b'bulk') for j in range(i, i + 1024)])
            for i in range(0, 32768, 1024)]
    previous = None
    for end in (16, 32):
        almost = bulk[:end - 1] + [
            command(b'write', b'almost', [entry(f'last-{j}'.encode(), b'bulk') for j in range(1023)])]
        assert same(folder, program, journal(almost), previous, 'bulk below', seen) == previous
        saved = same(folder, program, journal(bulk[:end]), previous, 'bulk threshold', seen)
        assert saved is not None and saved != previous
        previous = saved

    # Parts of several MiB, which are written and summed a MiB at a time.
    large = prepare_alone(folder, 40000) / 'words.agent'
    held = same(folder, program, large.read_bytes(), None, 'large', seen)
    assert max(int.from_bytes(held[360 + p * 24:368 + p * 24], 'little') for p in range(PARTS)) > 3 << 20
    grow(large, rng, 900, 'l')
    same(folder, program, large.read_bytes(), held, 'large on image', seen)

    vectors = folder / 'v.agent'
    subprocess.run([HERE / 'image_reference', '--vectors', vectors, '700'], check=True)
    held = same(folder, program, vectors.read_bytes(), None, 'vectors', seen)
    grow(vectors, rng, 2500, 'v')
    same(folder, program, vectors.read_bytes(), held, 'vectors on image', seen)

    for keep in [40, 100000]:
        old = folder / f'c{keep}.agent'
        build(old, rng, 1500)
        grow(old, rng, 600, f'b{keep}')
        tell(old, '--compact', str(keep))
        same(folder, program, old.read_bytes(), None, f'compacted {keep}', seen)
        grow(old, rng, 500, f'c{keep}')
        held = same(folder, program, old.read_bytes(), None, f'compacted {keep} grown', seen)
        grow(old, rng, 500, f'd{keep}')
        same(folder, program, old.read_bytes(), held, f'compacted {keep} on image', seen)


# One way to break the writer each, which a case above must notice.
PLANTS = {
    'trigger': ('image_write.blood', '/ 16, 256, 2048)', '/ 16, 512, 2048)'),
    'marks': ('image_write.blood', 'marks.stride *= 2', 'marks.stride *= 1'),
    'shared pages': ('image_write.blood', 'page == 0 || store.users[page - 1] > 1', 'page == 0'),
    'key order': ('image_write.blood', 'order.sort_by { x, y =>', 'order.sort_by { y, x =>'),
    'request order': ('image_write.blood', 'for i in platform_stem_order(names[held..names.len()]) { order.push(held + i) }',
                      'for i in held..names.len() { order.push(i) }'),
    'work order': ('image_write.blood', 'for i in platform_id_order(ids.view_of()) {', 'for i in 0..ids.len() {'),
    'pieces order': ('replay.blood', 'order.sort_by { a, b => s[pieces[a].start', 'order.sort_by { b, a => s[pieces[a].start'),
    'no identity check': ('image_write.blood', 'if same && Clib.rename', 'if (same || true) && Clib.rename'),
    'no flush': ('image_write.blood', '                flush_file(fd)?\n                lock(journal, 1)?', '                lock(journal, 1)?'),
    'temp left': ('image_write.blood', 'let _gone = Clib.unlink(c_temp)', 'let _gone = c_temp'),
    'chunk sum': ('image_write.blood', 'out.sums.push_u32_le(std.hash.crc32c(out.buffer.view_of()))',
                  'if out.sums.is_empty() { out.sums.push_u32_le(std.hash.crc32c(out.buffer.view_of())) }'),
    'in place': ('image_write.blood', 'open_at(std.os.AT_FDCWD, temp.view_of(),', 'open_at(std.os.AT_FDCWD, name.view_of(),'),
}


def plant(name, seed):
    file, old, new = PLANTS[name]
    path = HERE / file
    source = path.read_text()
    assert source.count(old) == 1, (name, source.count(old))
    try:
        path.write_text(source.replace(old, new))
        built = subprocess.run(['blood', 'build', '--release', 'inspect.main', '-o', 'teresis-agent'], cwd=HERE,
                               capture_output=True, text=True, timeout=900)
        assert built.returncode == 0, (name, built.stdout[-2000:], built.stderr[-2000:])
        try:
            with tempfile.TemporaryDirectory() as folder:
                run(seed, Path(folder), 'teresis-agent', Counter())
        except (AssertionError, subprocess.TimeoutExpired, ValueError) as why:
            print('caught', name, str(why)[:160], flush=True)
            return
        raise SystemExit(f'planted bug not caught: {name}')
    finally:
        path.write_text(source)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('seed', nargs='?', type=int, default=1)
    parser.add_argument('--plant', nargs='*')
    args = parser.parse_args()
    if args.plant is not None:
        for name in args.plant or PLANTS:
            plant(name, args.seed)
        subprocess.run(['blood', 'build', '--release', 'inspect.main', '-o', 'teresis-agent'], cwd=HERE,
                       check=True, capture_output=True, timeout=900)
    else:
        seen = Counter()
        with tempfile.TemporaryDirectory() as folder:
            run(args.seed, Path(folder), 'teresis-agent', seen)
        missed = [n for n in NAMES if not seen['filled ' + n]]
        assert missed == ['wide'] or not missed, missed
        print('seed', args.seed, dict(sorted(seen.items())))
