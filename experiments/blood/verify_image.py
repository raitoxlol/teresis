"""Blood reads the C++ index image as the C++ does, and refuses what it refuses.

Usage: verify_image.py [SEED]

Build image_dump, image_reference, agent_reference and write_reference first.
The Store writes synthetic journals and the C++ program saves their images.
Each image is then read whole, after the journal grew (stale but still its
prefix), and truncated, bit-flipped, or beside another or a shorter journal.
"""
import json
import random
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from test_groups import checksum, number
from verify_replay import command, entry, journal

HERE = Path(__file__).resolve().parent
PARTS = 32
WORDS = 'deploy deployed oslo lunch backup invoice api limit owner region 東京 会議 café Ünit a the'.split()


def dump(program, journal, *more):
    done = subprocess.run([HERE / program, journal, *more], capture_output=True, timeout=300)
    assert done.returncode == 0, (program, done.returncode, done.stderr[:500])
    return done.stdout


def both(journal, what, seen):
    want, got = dump('image_reference', journal), dump('image_dump', journal)
    if want != got:
        a, b = want.split(b'\n'), got.split(b'\n')
        at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        raise AssertionError((what, at, a[at:at + 1], b[at:at + 1]))
    seen[what + (' refused' if want == b'unusable\n' else ' read')] += 1
    return want


def build(path, rng, commands):
    """Writes, forks, merges, reads and publishes, then one more open to save the image."""
    store = subprocess.Popen([HERE / 'write_reference', path, '--serve'], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
    number, branches, receipts = 0, ['main'], {}

    def hexed(text):
        return text.encode().hex() or '-'

    def tell(op, branch='main', session='', expected=0, target='', entries=()):
        nonlocal number
        number += 1
        words = [op, hexed(f'r{number}'), hexed(session), str(expected), hexed(target), hexed(branch)]
        for key, text, inputs in entries:
            words += [hexed(key), hexed(text), inputs]
        store.stdin.write(' '.join(words) + '\n')
        store.stdin.flush()
        reply = store.stdout.readline().split()
        return (int(reply[1]), [int(x) for x in reply[3:]]) if reply[0] == 'revision' else None

    keys = [f'area/{i}' for i in range(rng.choice([5, 40, 200]))] + ['a/b/c', 'plain', 'é']
    written = []

    def text():
        long = rng.random() < .01
        return ('deploy ' * 300) if long else ' '.join(rng.choice(WORDS) for _ in range(rng.randrange(1, 14)))

    for _ in range(commands):
        branch, roll = rng.choice(branches), rng.random()
        if roll < .7:
            entries = [(k, '' if rng.random() < .08 else text(),
                        str(rng.choice(written)) if written and rng.random() < .1 else '-')
                       for k in rng.sample(keys, rng.randrange(1, 4))]
            entries = [(k, t, i if t else '-') for k, t, i in entries]
            done = tell('write', branch, entries=entries)
            if done:
                written += [x for x in done[1] if x]
        elif roll < .73 and len(branches) < 6:
            if tell('fork', branch, target=f'b{number}'):
                branches.append(f'b{number - 1}')
        elif roll < .75 and len(branches) > 1:
            child = rng.choice(branches[1:])
            if tell('merge', 'main', target=child):
                branches.remove(child)  # A merged branch takes no more writes.
        else:
            who = (branch, rng.choice(['one', 'two']))
            done = tell(rng.choice(['observe', 'work']), branch, who[1], receipts.get(who, 0),
                        entries=[(k, '', '-') for k in rng.sample(keys, 2)])
            if done:
                receipts[who] = done[0]
    store.stdin.close()
    assert store.wait() == 0
    opened = subprocess.run([HERE / 'agent_reference', '--db', path, '--session', 'saver'], input=b'',
                            capture_output=True, timeout=300)
    assert opened.returncode == 0, opened.stderr
    return number


def flips(image, rng):
    """Places to damage: each header field and each part that holds anything."""
    places = [0, 8, 16, 24, 32, 40, 56, 72, 80, 352, 360, 368, 1120]
    for p in range(PARTS):
        offset = int.from_bytes(image[352 + p * 24:360 + p * 24], 'little')
        length = int.from_bytes(image[360 + p * 24:368 + p * 24], 'little')
        if length:
            places += [offset, offset + rng.randrange(length), offset + length - 1]
    return places


def answers(program, folder, journal, image, branch, rng_seed, seen):
    """What a server says about a copy of this journal and image."""
    home = folder / program
    home.mkdir(exist_ok=True)
    (home / 'j.agent').write_bytes(journal)
    (home / 'j.agent-index').write_bytes(image)
    rng = random.Random(rng_seed)
    lines = []
    for n in range(60):
        name, args = rng.choice([
            ('memory_find', {'query': ' '.join(rng.choice(WORDS) for _ in range(rng.randrange(1, 9)))}),
            ('memory_find', {'query': 'newer deploying backups ' + rng.choice(WORDS)}),
            ('memory_suggest', {'key': rng.choice(['area/1', 'area/', 'a/b/c', 'plain', 'area/3'])}),
            ('memory_sync', {})])
        lines.append(json.dumps({'jsonrpc': '2.0', 'id': n, 'method': 'tools/call',
                                 'params': {'name': name, 'arguments': args}}))
    done = subprocess.run([HERE / program, '--db', home / 'j.agent', '--session', 'one', '--branch', branch],
                          input=('\n'.join(lines) + '\n').encode(), capture_output=True, timeout=300)
    return done.returncode, done.stdout, done.stderr


def serve(folder, journal, image, what, seen, theirs=None):
    """theirs is the image the C++ gets. A damaged one it would refuse one call
    over, so it gets none, and its answers are the ones a rebuild gives."""
    for branch in ['main', 'b']:
        name = branch
        if branch == 'b':
            # The first fork that happened; its number is in its name.
            name = next((n for n in (f'b{i}' for i in range(1, 2000)) if n.encode() in journal), 'main')
        want = answers('agent_reference', folder, journal, image if theirs is None else theirs, name, 7, seen)
        got = answers('teresis-agent', folder, journal, image, name, 7, seen)
        assert want == got, (what, name, next(((a, b) for a, b in zip(want[1].split(b'\n'), got[1].split(b'\n'))
                                               if a != b), (want[2], got[2])))
        seen[what + ' server replies'] += want[1].count(b'\n')


def states(journal, image, folder, what, seen):
    """The state loaded from the image must be the one a full replay gives."""
    path = folder / 's.agent'
    path.write_bytes(journal)
    Path(str(path) + '-index').write_bytes(image)
    want, got = dump('image_dump', path, 'replay'), dump('image_dump', path, 'image')
    a, b = want.split(b'\n'), got.split(b'\n')
    assert want == got, (what, len(a), len(b), [x[:300] for x in a if x not in set(b)][:3],
                         [x[:300] for x in b if x not in set(a)][:3])
    assert want != b'unusable\n'
    seen[what + ' state lines'] += len(a)


def main_only(folder, seen):
    """One branch, erased keys, retired dependents, then more keys and a fork after the image."""
    path = folder / 'one.agent'
    index = Path(str(path) + '-index')
    # All these image hashes end in eleven one bits. Their probes wrap
    # around the table, including after the 300 added keys grow it.
    colliding = [543, 1172, 1224, 2605, 2878, 7876, 9558, 10413,
                 11588, 13817, 22113, 23086, 32825, 39040, 39461, 42756]
    keys = [f'area/{i}' for i in colliding]
    writes = [command(b'write', b'r%d' % i, [entry(b'area/%d' % i, b'Oslo deploy %d' % i)])
              for i in range(256)]
    writes += [command(b'write', b'derived', [entry(b'plain', b'backup', inputs=[64, 128])]),
               command(b'write', b'edit', [entry(b'area/63', b'owner'), entry(b'area/127', erase=1)]),
               command(b'write', b'probes', [entry(k.encode(), k.encode()) for k in keys[:-1]]),
               command(b'write', b'gone', [entry(b'never-set', erase=1)])]
    data = journal(*writes)
    path.write_bytes(data)
    subprocess.run([HERE / 'agent_reference', '--db', path, '--session', 'saver'], input=b'', check=True)
    image = index.read_bytes()
    states(data, image, folder, 'one branch', seen)
    serve(folder, data, image, 'one branch', seen)
    writes += [command(b'fork', b'f', target=b'b1'),
               command(b'write', b'more', [entry(b'next/%d' % i, b'newer deploying backups')
                                            for i in range(300)], branch=b'b1'),
               command(b'merge', b'm', target=b'b1')]
    grown = journal(*writes)
    states(grown, image, folder, 'fork after image', seen)
    serve(folder, grown, image, 'fork after image', seen)

    request = dict(jsonrpc='2.0', id=1, method='tools/call', params=dict(
        name='memory_read', arguments=dict(request='read-probes', version=len(writes), keys=keys)))
    for program in ('agent_reference', 'teresis-agent'):
        db = folder / 'probes.agent'
        db.write_bytes(grown)
        Path(str(db) + '-index').write_bytes(image)
        answer = subprocess.check_output([HERE / program, '--db', db, '--session', 'reader'],
                                         input=(json.dumps(request) + '\n').encode(), timeout=30)
        records = json.loads(answer)['result']['structuredContent']['records']
        assert [record['text'] for record in records[:-1]] == keys[:-1]
        assert records[-1]['id'] == 0
        seen['colliding lookups'] += len(records)

    # Keep the checksums valid so the range checks themselves must reject
    # an addition that would wrap a document or the model back into bounds.
    for what, part, field in [('text', 1, 0), ('model', None, 56), ('request', 22, 24)]:
        bad = bytearray(image)
        start = 0
        if part is not None:
            row = 352 + 24 * part
            start = int.from_bytes(image[row:row + 8], 'little')
            length = int.from_bytes(image[row + 8:row + 16], 'little')
            assert 0 < length < 1048576
        bad[start + field:start + field + 8] = number(2**64 - 1)
        if part is None:
            bad[64:68] = number(2)[:4]
        else:
            bad[row + 16:row + 24] = checksum(checksum(bad[start:start + length])[:4])
        bad[1120:1128] = number(0)
        bad[1120:1128] = checksum(bad[:1128])
        index.write_bytes(bad)
        assert dump('image_dump', path, 'image') == b'unusable\n', what
        serve(folder, data, bytes(bad), 'overflow ' + what, seen, theirs=b'')
        seen[what + ' overflow refused'] += 1


def run(seed, folder, seen):
    rng = random.Random(seed)
    journals = []
    for n in range(2):
        path = folder / f'j{n}.agent'
        build(path, rng, rng.choice([900, 2000]))
        image = Path(str(path) + '-index')
        assert image.exists(), 'the C++ saved no image'
        journals.append((path, path.read_bytes(), image.read_bytes()))
    test = folder / 't.agent'
    beside = Path(str(test) + '-index')

    def put(journal, image, what):
        test.write_bytes(journal)
        if image is None:
            beside.unlink(missing_ok=True)
        else:
            beside.write_bytes(image)
        return both(test, what, seen)

    for what in ['vectors', 'compacted']:
        path = folder / f'{what}.agent'
        if what == 'vectors':
            subprocess.run([HERE / 'image_reference', '--vectors', path, '700'], check=True)
        else:
            build(path, rng, 1500)
            subprocess.run([HERE / 'write_reference', path, '--compact', str(rng.choice([40, 100000]))], check=True,
                           capture_output=True)
            # Enough after the compacted base that the next open saves an image.
            for i in range(400):
                subprocess.run([HERE / 'write_reference', path, 'write', f'after{i}', '', '0', '', 'main',
                                f'area/{i % 9}', f'deploy after {i}', '-'], check=True, capture_output=True)
        subprocess.run([HERE / 'agent_reference', '--db', path, '--session', 'saver'], input=b'', check=True,
                       capture_output=True)
        data, image = path.read_bytes(), Path(str(path) + '-index').read_bytes()
        if what == 'vectors':
            assert int.from_bytes(image[44:48], 'little') == 8, 'the image holds no vectors'
        test = folder / 't.agent'
        test.write_bytes(data)
        Path(str(test) + '-index').write_bytes(image)
        assert both(test, what, seen) != b'unusable\n'
        states(data, image, folder, what, seen)
        serve(folder, data, image, what, seen)

    (path, data, image), (_, other, other_image) = journals
    assert put(data, image, 'fresh') != b'unusable\n'
    assert put(data, None, 'missing') == b'unusable\n'
    assert put(data, b'', 'empty') == b'unusable\n'
    # The journal grows past the image: still its prefix.
    store = folder / 'grown.agent'
    shutil.copy(path, store)
    subprocess.run([HERE / 'write_reference', store, 'write', 'more', '', '0', '', 'main', 'area/0', 'newer', '-'],
                   check=True, capture_output=True)
    assert put(store.read_bytes(), image, 'stale') != b'unusable\n'
    states(data, image, folder, 'fresh', seen)
    states(store.read_bytes(), image, folder, 'stale', seen)
    serve(folder, data, image, 'fresh', seen)
    serve(folder, store.read_bytes(), image, 'stale', seen)
    for at in rng.sample(flips(image, rng), 8):
        damaged = bytearray(image)
        damaged[at] ^= 1 << rng.randrange(8)
        serve(folder, data, bytes(damaged), 'flipped', seen, theirs=b'')
    assert put(data[:len(data) - 9], image, 'shorter journal') == b'unusable\n'
    assert put(other, image, 'foreign journal') == b'unusable\n'
    assert put(data, other_image, 'foreign image') == b'unusable\n'
    for length in [1, 4095, 4096, 5000, len(image) - 1, len(image) // 2]:
        assert put(data, image[:length], 'truncated') == b'unusable\n'
    assert put(data, image + b'\0', 'extended') == b'unusable\n'
    for at in flips(image, rng):
        damaged = bytearray(image)
        damaged[at] ^= 1 << rng.randrange(8)
        put(data, bytes(damaged), 'flipped')


if __name__ == '__main__':
    seed, seen = int(sys.argv[1]) if len(sys.argv) > 1 else 1, Counter()
    with tempfile.TemporaryDirectory() as folder:
        main_only(Path(folder), seen)
    for offset in range(3):
        with tempfile.TemporaryDirectory() as folder:
            run(seed + offset, Path(folder), seen)
    assert seen['flipped refused'] and seen['stale read'], seen
    print('seed', seed, dict(sorted(seen.items())))
