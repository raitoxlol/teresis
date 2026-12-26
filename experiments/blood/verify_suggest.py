"""Compare Blood's suggest with the real C++ Store.

Usage: verify_suggest.py [SEED COUNT]   (COUNT is the number of random queries)
       verify_suggest.py --time
"""
import random
import sys
import tempfile
from collections import Counter
from pathlib import Path

from test_base import frames, journal
from verify_replay import MAGIC, command, entry, grouped
from verify_search import ALL, appended, ask, last, maintained, measure, run

DIRS = ['src', 'lib', 'docs', 'test', 'ui', 'src', '', '東京', 'a b']
NAMES = 'main util store index engine model view config readme x y z'.split() + ['天気', 'café', '']


def path(rng):
    parts = [rng.choice(DIRS) for _ in range(rng.choice([0, 1, 1, 2, 2, 3, 4]))]
    return ('/'.join(parts + [rng.choice(NAMES) + rng.choice(['', '', '.py', '.h', '1', '2'])]) or 'k').encode()


class History:
    """A journal under construction, with enough of the Store's state to name
    only live keys and the current head in `work`."""

    def __init__(self):
        self.data, self.request, self.written = MAGIC, 0, 0
        self.live = {b'main': {}}  # (record ID, inputs) by key, per open branch.
        self.head = {b'main': 0}
        self.names = [b'main']

    def add(self, op, branch, entries=(), target=b'', agent=b'', expected=0):
        self.request += 1
        self.data = appended(self.data, command(op, b'r%d' % self.request, entries, agent=agent, expected=expected,
                                                branch=branch, target=target))
        if op != b'fork':
            self.head[branch] = last(self.data)

    def drop(self, branch, keys):
        """Remove the records of these keys and all built from them."""
        now = self.live[branch]
        gone = {now[k][0] for k in keys if k in now}
        for k, (i, used) in sorted(now.items(), key=lambda item: item[1][0]):
            if gone & set(used):
                gone.add(i)
        for k in [k for k, (i, _) in now.items() if i in gone]:
            del now[k]
        return gone

    def write(self, branch, keys, erased=(), depend={}):
        """`depend` names a key whose record each dependent key is built from."""
        now = self.live[branch]
        inputs = {k: [now[v][0]] for k, v in depend.items() if v in now and v not in keys and v not in erased}
        gone = self.drop(branch, [*keys, *erased])
        inputs = {k: v for k, v in inputs.items() if v[0] not in gone}
        entries = [entry(k, erase=1) for k in erased]
        for k in keys:
            entries.append(entry(k, b'v', inputs=inputs.get(k, [])))
            self.written += 1
            now[k] = (self.written, inputs.get(k, []))
        self.add(b'write', branch, entries)

    def work(self, branch, keys):
        self.add(b'work', branch, [entry(k) for k in keys], agent=b'a%d' % self.request, expected=self.head[branch])

    def fork(self, parent, child):
        self.add(b'fork', parent, target=child)
        self.live[child], self.head[child] = dict(self.live[parent]), last(self.data)
        self.names.append(child)

    def merge(self, parent, child, keys):
        self.add(b'merge', parent, target=child)
        self.drop(parent, keys)
        self.live[parent].update((k, self.live[child][k]) for k in keys)
        del self.live[child]


def corpus(rng, commands, folder=None):
    """Writes, deletions, dependents, forks, merges and `work`. Given a folder,
    the Store checkpoints and compacts the journal along the way."""
    h = History()
    pool = list(dict.fromkeys(path(rng) for _ in range(rng.choice([4, 8, 20, 60, 200]))))
    habits = []  # Sets worked on together, repeated to build weight and ties.
    for step in range(commands):
        branch = rng.choice(list(h.live))
        now = h.live[branch]
        r = rng.random()
        if r < .05:
            child = b'side%d' % step
            h.fork(branch, child)
            if rng.random() < .5:  # Changed and merged at once, so it always merges.
                keys = list(dict.fromkeys(rng.choice(pool + [b'new%d/k' % step]) for _ in range(3)))
                users = {k for k, (_, used) in h.live[child].items() if used}
                keys = [k for k in keys if k not in users]
                if keys:
                    h.write(child, keys)
                    h.work(child, keys)
                    h.merge(branch, child, keys)
        elif r < .4 or len(now) < 2:
            keys = rng.sample(pool, rng.randrange(1, min(6, len(pool)) + 1))
            erased = [k for k in keys if k in now and rng.random() < .15]
            keys = [k for k in keys if k not in erased]
            depend = {k: rng.choice(pool) for k in keys if rng.random() < .15}
            h.write(branch, keys, erased, depend)
        else:
            if habits and rng.random() < .5:
                keys = [k for k in rng.choice(habits) if k in now]
                if rng.random() < .3:
                    keys = list(dict.fromkeys(keys + [rng.choice(list(now))]))
            else:
                keys = rng.sample(list(now), min(len(now), rng.choice([1, 2, 2, 3, 3, 5, 8, 30])))
                habits.append(keys)
            if keys:
                h.work(branch, keys)
        if folder and h.data != MAGIC and rng.random() < .05:
            h.data = maintained(h.data, folder, *rng.choice([['c'], [1], [rng.randrange(1, 40)], ['c', 3], [5, 'c']]))
    return h, pool


def queries(rng, h, pool, n):
    out = []
    revisions = last(h.data) if h.data != MAGIC else 0
    for _ in range(n):
        r = rng.random()
        key = rng.choice(pool)
        if r < .08:
            key = path(rng)
        elif r < .16:  # A directory, or a key below one that was worked on.
            key = key.rsplit(b'/', 1)[0] + rng.choice([b'', b'/', b'/other', b'/other/deep'])
        elif r < .175:
            key = rng.choice([b'', b'a\0b', b'x' * 4096, b'x' * 4097])
        out.append(ask(rng.choice(h.names) if rng.random() < .97 else b'nope', key,
                       rng.choice([0, 1, 2, 3, 5, 5, 10, 10, 100, ALL]),
                       rng.randrange(revisions + 3) if rng.random() < .25 else 0, mode=3))
    return out


def suggestions(line):
    words = line.split()
    return [words[i:i + 7] for i in range(0, len(words), 7)]


def check(data, asked, folder, seen):
    """The Store decides every answer. Each line holds the record ID, latest
    revision, support, depth, exactness, weight bits and key of each suggestion,
    and both programs must print the same one."""
    journal = Path(folder) / 'journal'
    want = run('./search_reference', data, asked, str(journal))[0]
    got = run('./search', data, asked)[0]
    for extra in Path(folder).iterdir():
        extra.unlink()
    if got == ['unsupported']:  # A flipped bit can name a feature replay lacks.
        seen['unsupported'] += 1
        return None
    if want == ['invalid'] or got == ['invalid']:
        assert got == want, (data, got, want)
        seen['refused journals'] += 1
        return want
    assert len(got) == len(want) == len(asked), (data, len(got), len(want))
    for query, a, b in zip(asked, got, want):
        assert a == b, (data[:3000], query, a[:500], b[:500])
        if b.startswith('refused'):
            seen[b] += 1
            continue
        found = suggestions(b)
        seen['answers with suggestions' if found else 'empty answers'] += 1
        seen['suggestions'] += len(found)
        seen['exact'] += sum(s[4] == '1' for s in found)
        seen['from a directory'] += sum(s[4] == '0' and s[3] != '0' for s in found)
        seen['answers with tied weights'] += len({s[5] for s in found}) < len(found)
    return want


def compare(seed, count, folder):
    rng, seen, asked = random.Random(seed), Counter(), 0
    while asked < count:
        commands = rng.choice([rng.randrange(1, 12), rng.randrange(12, 60), rng.randrange(60, 250), 600])
        maintain = rng.random() < .4
        h, pool = corpus(rng, commands if commands < 600 or not maintain else 150, folder if maintain else None)
        seen['compacted' if h.data.startswith(b'TRAG0002') else 'not compacted'] += 1
        part = queries(rng, h, pool, min(50, count - asked))
        if check(h.data, part, folder, seen) != ['invalid']:
            asked += len(part)
    assert seen['answers with suggestions'] > count // 2 and seen['refused journals'] == 0, seen
    return seen


def regrouped(seed, count, folder):
    """The same commands with some sharing a GRUP0001 frame, half of the
    journals with one byte of one frame changed."""
    rng, seen = random.Random(seed), Counter()
    for n in range(count):
        h, pool = corpus(rng, rng.randrange(5, 120))
        data = grouped(rng, [body for _, body in frames(h.data)])
        seen['grouped frames'] += sum(body.startswith(b'GRUP0001') for _, body in frames(data))
        if n % 2:
            parts = frames(data)
            at = rng.randrange(len(parts))
            body = bytearray(parts[at][1])
            i = rng.randrange(len(body))
            body[i] = rng.choice([0, 1, 2, 3, 255, body[i] ^ 1, rng.randrange(256)])
            parts[at] = (parts[at][0], bytes(body))
            data = journal(parts, MAGIC)
        check(data, queries(rng, h, pool, 40), folder, seen)
    assert seen['grouped frames'] > count and seen['answers with suggestions'] > count * 5, seen
    assert seen['unsupported'] <= seen['refused journals'] + 5, seen
    return seen


def fixed(folder):
    seen = Counter()

    def known(h, asked, expected=None):
        answers = check(h.data, asked, folder, seen)
        if expected is not None:
            got = [line if line.startswith('refused') else
                   [bytes.fromhex(s[6]).decode() for s in suggestions(line)] for line in answers]
            assert got == expected, (got, expected)

    def look(key, **more):
        return ask(text=key, mode=3, **more)

    def build(*keys):
        h = History()
        h.write(b'main', [k.encode() for k in keys])
        return h

    # The key's own events first, then its directory, then everything.
    h = build('src/a', 'src/b', 'src/c', 'docs/d', 'e')
    for keys in (['src/a', 'docs/d'], ['src/b', 'src/c'], ['e', 'docs/d']):
        h.work(b'main', [k.encode() for k in keys])
    known(h, [look('src/a'), look('src/z'), look('nothing'), look('src/a', k=2), look('src/a', k=0),
              look(''), look('a', branch=b'nope'), look('a', as_of=99), look('a', branch=b'nope', as_of=99),
              look('', branch=b'nope')],
          [['docs/d', 'src/b', 'src/c', 'e'], ['src/b', 'src/c', 'src/a', 'docs/d', 'e'],
           ['docs/d', 'e', 'src/b', 'src/c', 'src/a'], ['docs/d', 'src/b'], [], 'refused invalid name',
           'refused unknown branch', 'refused future revision', 'refused unknown branch', 'refused invalid name'])
    # A replaced value keeps its history; a deleted or retired one starts anew.
    for change in ('replace', 'delete', 'retire', 'both'):
        h = build('a', 'b', 'base')
        h.write(b'main', [b'derived'], depend={b'derived': b'base'})
        h.work(b'main', [b'a', b'b', b'derived'])
        if change == 'replace':
            h.write(b'main', [b'b'])
        elif change == 'delete':
            h.write(b'main', [], erased=[b'b'])
            h.write(b'main', [b'b'])
        elif change == 'retire':
            h.write(b'main', [b'base'])
        else:  # Replaced by the command that retires it: the identity stays.
            h.write(b'main', [b'base', b'derived'])
        known(h, [look('a'), look('b'), look('derived'), look('base')])
        for keep in (100, 2, 1):
            small = History()
            small.data, small.names = maintained(h.data, folder, 'c', keep), h.names
            known(small, [look(k, as_of=r) for k in ('a', 'b', 'derived') for r in range(9)])
    # A branch has its parent's events up to the fork and its own.
    h = build('a', 'b', 'c', 'd', 'e')
    h.work(b'main', [b'a', b'b'])
    h.fork(b'main', b'side')
    h.work(b'side', [b'a', b'c'])
    h.work(b'main', [b'a', b'd'])
    h.fork(b'side', b'grand')
    h.work(b'grand', [b'a', b'e'])
    h.work(b'side', [b'a', b'd'])
    asked = [look('a', branch=b, as_of=r) for b in (b'main', b'side', b'grand') for r in range(10)]
    known(h, asked)
    for keep in (100, 4, 1):
        small = History()
        small.data, small.names = maintained(h.data, folder, keep), h.names
        known(small, asked)
    # Past 256 commands the Store saves an image and reads events from it.
    rng = random.Random(7)
    h, pool = corpus(rng, 700)
    known(h, queries(rng, h, pool, 200))
    h.data = maintained(h.data, folder, 'c', 300)
    known(h, queries(rng, h, pool, 200))
    return seen


def timing(folder):
    """20,000 records and 200 `work` commands, in under 256 commands so the
    Store saves no image."""
    rng = random.Random(1)
    h = History()
    keys = [b'src/m%d/f%d' % (c, i) for c in range(40) for i in range(500)]
    for c in range(40):
        h.write(b'main', keys[c * 500:(c + 1) * 500])
    for _ in range(200):
        at = rng.randrange(40) * 500
        h.work(b'main', rng.sample(keys[at:at + 30], rng.randrange(2, 8)) + rng.sample(keys, 1))
    asked = [ask(text=rng.choice([keys[rng.randrange(40) * 500 + rng.randrange(30)], rng.choice(keys)]), mode=3)
             for _ in range(1000)]
    measure(folder, h.data, asked, '20,000 records and 200 work commands, suggest', 9)


def main():
    if sys.argv[1:] == ['--time']:
        with tempfile.TemporaryDirectory(dir='.') as folder:
            return timing(folder)
    seed, count = map(int, sys.argv[1:] or (1, 5000))
    with tempfile.TemporaryDirectory(dir='.') as folder:
        print('fixed cases match the C++ Store', dict(fixed(folder)))
        print('random queries match the C++ Store, seed', seed, dict(compare(seed, count, folder)))
        print('grouped and damaged journals match the C++ Store', dict(regrouped(seed, 200, folder)))


if __name__ == '__main__':
    main()
