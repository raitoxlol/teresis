"""Compare Blood search with the real C++ Store on synthetic journals.

Usage: verify_search.py [SEED COUNT]   (COUNT is the number of random queries)
       verify_search.py --time
"""
import math
import random
import statistics
import struct
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from test_base import damaged, frames, journal as framed
from test_checkpoints import small, word
from test_groups import field, frame, number
from verify_replay import MAGIC, command, entry, journal, sample

ALL = 2**64 - 1


def floats(*values):
    return struct.pack('<%df' % len(values), *values)


def ask(branch=b'main', text=b'', k=10, as_of=0, vector=b'', model=b'', mode=0):
    return (number(mode) + field(branch) + number(as_of) + number(k) + field(text.encode() if isinstance(text, str) else text) +
            field(vector) + field(model))


def values(rng, dimension):
    """A vector the Store accepts. Few distinct values make equal scores, and
    halves of the peak sit where rounding to a byte can go either way."""
    kind = rng.random()
    if kind < .4:
        out = [rng.choice([-1.0, 0.0, 1.0]) for _ in range(dimension)]
    elif kind < .55:
        out = [rng.choice([-253.0, -3.0, -1.0, 0.0, 1.0, 3.0, 5.0]) for _ in range(dimension)]
        out[rng.randrange(dimension)] = 254.0
    elif kind < .6:
        out = [rng.choice([3e38, -3e38, 1e-45, -1e-45, 1.5e38]) for _ in range(dimension)]
    else:
        out = [rng.gauss(0, 1) for _ in range(dimension)]
    if not any(out):
        out[0] = 1.0
    return floats(*out)


def space(rng):
    """The dimension and model of one store's vectors."""
    return rng.choice([1, 2, 3, 3, 8, 31, 32, 33, 64, 97, 384]), rng.choice([b'', b'm'])


def query_vector(rng, dimension, model):
    """A query's vector and model: usually fitting, sometimes each way of not."""
    if rng.random() < .03:
        model = rng.choice([b'', b'm', b'other'])
    fault = rng.random()
    if fault < .006:
        return floats(*[0.0] * dimension), model
    if fault < .012:
        return floats(*[1.0] * (dimension - 1), rng.choice([math.nan, math.inf, -math.inf])), model
    if fault < .013:
        return floats(*[1.0] * 16385), model
    if fault < .04:
        dimension += rng.choice([1, 5, 40])
    return values(rng, dimension), model


def run(program, data, queries, *args):
    done = subprocess.run([program, *args], input=field(data) + b''.join(queries),
                          capture_output=True, check=True)
    return done.stdout.decode().splitlines(), done.stderr.decode()


def hits(line):
    words = line.split()
    return [(int(i), struct.unpack('<d', int(bits).to_bytes(8, 'little'))[0])
            for i, bits in zip(words[::2], words[1::2])]


def check(data, queries, folder, seen):
    """The Store decides every answer. Returns its answers."""
    path = Path(folder) / 'journal'
    want = run('./search_reference', data, queries, str(path))[0]
    got = run('./search', data, queries)[0]
    for extra in Path(folder).iterdir():
        extra.unlink()
    if got == ['unsupported']:  # A flipped bit can name a feature replay lacks.
        seen['unsupported'] += 1
        return None
    if want == ['invalid'] or got == ['invalid']:
        assert got == want, (data, got, want)
        seen['refused journals'] += 1
        return want
    assert len(got) == len(want) == len(queries), (data, len(got), len(want))
    for query, a, b in zip(queries, got, want):
        context = (data[:2000], query, a[:500], b[:500])
        if b.startswith('refused') or a.startswith('refused'):
            assert a == b, context
            seen[b] += 1
            continue
        ours, theirs = hits(a), hits(b)
        assert [i for i, _ in ours] == [i for i, _ in theirs], context
        for (_, x), (_, y) in zip(ours, theirs):
            # Exactly equal, not just close: a last bit can swap two tied records.
            assert x == y, context
        seen['answers with hits' if theirs else 'empty answers'] += 1
        seen['hits'] += len(theirs)
        seen['answers with tied scores'] += len({s for _, s in theirs}) < len(theirs)
    return want


WORDS = [w.encode() for w in (
    'alpha Alpha ALPHA beta gamma delta run runs running cafe café CAFÉ cafe\u0301 E\u0301cole école '
    'naïve NAÏVE señor Zoë ÿ Ÿ straße STRASSE Ørsted øre Æble Łódź İstanbul ΑΒΓ αβγ Σίσυφος МОСКВА москва '
    'ＡＢＣ abc １２３ 123 v1.2.3 e-mail snake_case don\u2019t don\'t x² Ⅻ ǅ 한글 عربي हिन्दी ไทย '
    '東京 東京タワー 京都 天気 天气很好 北京大学 大学 の の。 ひらがな カタカナ ｶﾀｶﾅ 々 〇 東京tower2024 ab東cd 𠮷野家 🚀 a🚀b'
).split()]
# Broken UTF-8: cut short, overlong, surrogate, past the range, lone bytes.
ODD = [b'\xc3', b'\xe6\x9d', b'\xf0\x9f\x9a', b'\xe0\x81\x81', b'\xf0\x80\x81\x81', b'\xed\xa0\x80',
       b'\xf4\xbf\xbf\xbf', b'\x80', b'\xc0\xaf', b'\xf5', b'\xff', b'\0', b'\xcc\x81', b'\xef\xbc\xa1']
GAPS = [b' ', b' ', b' ', b'', b', ', b'. ', b'\n', b'-', b"'", b'_', '。'.encode(), '\u3000'.encode()]


def piece(rng, words):
    r = rng.random()
    if r < .04:
        return rng.choice(ODD)
    if r < .08:
        low, high = rng.choice([(0x20, 0x500), (0x2000, 0x3400), (0x3000, 0x3100), (0xf900, 0x10000),
                                (0x1d400, 0x1d800), (0x20000, 0x323b5), (0x80, 0x30000)])
        return chr(rng.randrange(low, high)).encode('utf-8', 'surrogatepass')
    return rng.choice(words)


def phrase(rng, words=WORDS, longest=12):
    return b''.join(piece(rng, words) + rng.choice(GAPS) for _ in range(rng.randrange(longest))) or b'x'


def maintained(data, folder, *ops):
    """The journal after the real Store's checkpoint and compact."""
    path = Path(folder) / 'journal'
    path.write_bytes(data)
    subprocess.run(['./search_reference', '--maintain', str(path), *map(str, ops)], check=True)
    out = path.read_bytes()
    for extra in Path(folder).iterdir():
        extra.unlink()
    return out


def last(data):
    """The last revision. These journals have no grouped commands."""
    return frames(data)[-1][0]


def appended(data, body):
    return data + frame(last(data) + 1 if len(data) > len(MAGIC) else 1, body)


def corpus(rng, commands, folder=None, space=None):
    """Many records, with replacements, deletions, dependents, forks and merges.
    Given a folder, the Store checkpoints and compacts the journal along the way."""
    # Few words and lengths make many equal scores.
    words = rng.sample(WORDS, rng.choice([3, 8, 30]))
    longest = rng.choice([3, 8, 30])
    live = {b'main': {}}  # Visible (record ID, inputs) by key, per open branch.
    names = [b'main']
    high, data, request = 0, MAGIC, 0

    def body(op, branch, entries=(), target=b''):
        nonlocal request, data
        if op == b'write' and space:
            target = space[1]
        request += 1
        data = appended(data, command(op, b'r%d' % request, entries, branch=branch, target=target))

    def write(branch, keys, depend):
        nonlocal high
        now = live[branch]
        gone = {now[k][0] for k in keys if k in now}
        for k, (i, inputs) in sorted(now.items(), key=lambda item: item[1][0]):
            if gone & set(inputs):
                gone.add(i)
        for k in [k for k, (i, _) in now.items() if i in gone]:
            del now[k]
        usable = [i for i, _ in now.values()]
        entries = []
        for key in keys:
            if rng.random() < .1:
                entries.append(entry(key, erase=1))
                continue
            inputs = rng.sample(usable, 1) if usable and rng.random() < depend else []
            vector = values(rng, space[0]) if space and rng.random() < .8 else b''
            entries.append(entry(key, phrase(rng, words, longest), inputs=inputs, vector=vector))
            high += 1
            now[key] = (high, inputs)
        body(b'write', branch, entries)

    def keys(n=200):
        # Not a set: its order changes from run to run.
        return list(dict.fromkeys(b'k%d' % rng.randrange(n) for _ in range(rng.randrange(1, 12))))

    for step in range(commands):
        r = rng.random()
        if r < .08:
            child, parent = b'side%d' % step, rng.choice(list(live))
            body(b'fork', parent, target=child)
            live[child] = dict(live[parent])
            names.append(child)
            if rng.random() < .5:  # New keys without inputs always merge.
                new = [b'new%d.%d' % (step, i) for i in range(rng.randrange(1, 4))]
                write(child, new, 0)
                body(b'merge', parent, target=child)
                live[parent].update((k, live[child][k]) for k in new if k in live[child])
                del live[child]  # A merged branch takes no more writes.
        else:
            write(rng.choice(list(live)), keys(), .4)
        if folder and data != MAGIC and rng.random() < .08:
            data = maintained(data, folder, *rng.choice([['c'], [1], [rng.randrange(1, 30)], ['c', 3], [5, 'c']]))
    return data, names, last(data), words


def random_queries(rng, branches, revisions, words, n, space=None):
    out = []
    for _ in range(n):
        text = b'' if rng.random() < .02 else phrase(rng, words if rng.random() < .8 else WORDS, 7)
        vector, model = b'', b''
        kind = rng.random()
        # A store without vectors still takes them, and ranks by position.
        if kind < (.6 if space else .1):
            vector, model = query_vector(rng, *(space or (3, b'')))
            if kind < (.3 if space else .03):
                text = b''
        out.append(ask(rng.choice(branches) if rng.random() < .97 else b'nope', text,
                       rng.choice([0, 1, 2, 3, 10, 10, 10, 100, ALL]),
                       rng.randrange(revisions + 3) if rng.random() < .25 else 0, vector, model))
    return out


def covered(rng, data, sizes, words):
    """A checkpoint written by hand: postings that need not agree with the text,
    with Chinese and Japanese runs left whole as old builds saved them, and
    vector bytes that need not agree with the floats. `sizes` has each record's
    vector dimension."""
    through = rng.randrange(1, len(sizes) + 1)
    pool = sorted({w.decode() for w in words} | {'東京都', '天气很好', 'ab東cd', 'alpha', 'beta', 'cafe', '東京', '京都'})
    lists = []
    for text in rng.sample(pool, rng.randrange(1, min(8, len(pool)) + 1)):
        ids = sorted(rng.sample(range(1, through + 1), rng.randrange(1, min(5, through) + 1)))
        lists.append(word(text.encode(), *((i, rng.choice([1, 1, 2, 300])) for i in ids)))
    magic = rng.choice([b'POST0001', b'POST0002'])
    vectors = b''
    for size in sizes[:through] if magic == b'POST0002' else []:
        if not size or rng.random() < .3:
            vectors += small(0)
            continue
        packed = bytes(rng.choice([0, 1, 127, 129, 255, rng.randrange(129, 256), rng.randrange(128)])
                       for _ in range(size))
        vectors += small(size) + floats(rng.choice([1 / 127, 1e-3, .5, 3e38, 1e-45])) + packed
    return appended(data, magic + small(0) + small(through) + vectors + b''.join(lists))


def sizes(data):
    """The vector dimension of every record a corpus journal wrote."""
    total = []
    for _, body in frames(data):
        at = 0
        for _ in range(5):
            at += 8 + int.from_bytes(body[at:at + 8], 'little')
        count, at = int.from_bytes(body[at + 8:at + 16], 'little'), at + 16
        for _ in range(count):
            at += 8 + int.from_bytes(body[at:at + 8], 'little')
            size = int.from_bytes(body[at:at + 8], 'little')
            at += 8 + size
            inputs = int.from_bytes(body[at + 8:at + 16], 'little')
            at += 16 + 8 * inputs
            dimension = int.from_bytes(body[at:at + 8], 'little')
            at += 8 + 4 * dimension
            if size:
                total.append(dimension)
    return total


def compare(seed, count, folder):
    rng, seen, asked = random.Random(seed), Counter(), 0
    while asked < count:
        kind = rng.random()
        chosen = space(rng) if kind < .65 and rng.random() < .75 else None
        if kind < .2:
            data, branches, revisions, words = corpus(rng, rng.randrange(1, 60), space=chosen)
        elif kind < .5:
            data, branches, revisions, words = corpus(rng, rng.randrange(1, 60), folder, chosen)
            seen['compacted' if data.startswith(b'TRAG0002') else 'not compacted'] += 1
        elif kind < .6:
            data, branches, revisions, words = corpus(rng, rng.randrange(1, 30), space=chosen)
            if sizes(data):
                data = covered(rng, data, sizes(data), words)
                revisions += 1
        elif kind < .65:
            data, branches, revisions, words = corpus(rng, rng.randrange(5, 30), folder, chosen)
            if data.startswith(b'TRAG0002'):
                data = damaged(rng, data, 1)[0]
        else:
            # The histories of verify_replay, with text that splits into words.
            data = sample(rng, lambda: phrase(rng), rate=.01)
            branches = [b'main'] + [name + b'%d' % i for i in range(1, 16)
                                    for name in (b'side', b'a', b'\xfe', 'é'.encode()) if name + b'%d' % i in data]
            revisions, words = 16, WORDS
            chosen = (rng.randrange(1, 4), rng.choice([b'', b'm'])) if rng.random() < .7 else None
        queries = random_queries(rng, branches, revisions, words, min(25, count - asked), chosen)
        if check(data, queries, folder, seen) not in (None, ['invalid']):
            asked += len(queries)
    assert seen['answers with hits'] > count // 3 and seen['answers with tied scores'] > count // 20, seen
    assert seen['unsupported'] <= seen['refused journals'] + 5, seen
    return seen


def fixed(folder):
    seen = Counter()

    def known(data, queries, expected=None):
        answers = check(data, queries, folder, seen)
        if expected is not None:
            got = [line if line.startswith(('refused', 'invalid')) else [i for i, _ in hits(line)]
                   for line in answers]
            assert len(got) == len(expected), (got, expected)
            assert all(w is None or g == w for g, w in zip(got, expected)), (got, expected)
        return answers

    def put(request, key, text, *inputs, branch=b'main'):
        return command(b'write', request, [entry(key, text.encode(), inputs=inputs)], branch=branch)

    def erase(request, key):
        return command(b'write', request, [entry(key, erase=1)])

    # ASCII documents count the same words on either side of the byte
    # scanner's 64-byte boundary. One high byte switches the entire path.
    split = journal(put(b'1', b'a', "A9_beta-gamma.It's\0END"),
                    put(b'2', b'b', 'D' * 64 + ' Z9'),
                    put(b'3', b'c', 'D' * 64 + ' Z9 café 東京'),
                    put(b'4', b'd', 'ACCENT e\u0301d １２３'))
    known(split, [ask(text=t) for t in ('a9', 'beta', 'gamma', 'it', 's', 'end', 'D' * 64, 'z9', 'ed', '123')],
          [[1], [1], [1], [1], [1], [1], [2, 3], [2, 3], [4], [4]])
    # Equal scores keep the older record first. A shorter document wins.
    docs = [put(b'%d' % i, b'k%d' % i, t) for i, t in enumerate(
        ['apple', 'apple', 'apple pie with a long list of other words', 'apple apple', 'pear', 'plum'], 1)]
    known(journal(*docs), [ask(text='apple'), ask(text='APPLE apple', k=2), ask(text='pear plum'),
                           ask(text='apple', k=0), ask(text='none'), ask(text=''), ask(text=' .,'),
                           ask(text='apple', k=ALL)],
          [[4, 1, 2, 3], [4, 1], [5, 6], [], [], [], [], [4, 1, 2, 3]])
    # A word in most documents still counts a little.
    known(journal(*docs[:3]), [ask(text='apple')], [[1, 2, 3]])
    # Accents, case, width, and pairs for Chinese and Japanese.
    mixed = ['Café au lait', 'CAFE\u0301', 'ｃａｆｅ', '東京タワーに行く', '京都', '天', 'don\u2019t stop', 'ΣΟΦΙΑ']
    data = journal(*(put(b'%d' % i, b'k%d' % i, t) for i, t in enumerate(mixed, 1)))
    known(data, [ask(text=t) for t in ['cafe', 'CAFÉ', '東京', '京', '京都', '天', 'don t', 'σοφια', 'タワー']],
          [[2, 3, 1], [2, 3, 1], [4], [], [5], [6], [7], [8], [4]])
    # Nothing but punctuation: records exist but have no length.
    known(journal(put(b'1', b'a', '...')), [ask(text='a'), ask(text='...')], [[], []])
    known(journal(), [ask(text='a'), ask(b'side', 'a'), ask(text='a', as_of=1)],
          [[], 'refused unknown branch', 'refused future revision'])
    # Replacing and deleting remove dependents, on one branch only.
    chain = [put(b'1', b'a', 'red'), put(b'2', b'b', 'red two', 1), put(b'3', b'c', 'red three', 2),
             put(b'4', b'd', 'red four')]
    fork = command(b'fork', b'f', target=b'side')
    for change, main in [(put(b'5', b'a', 'blue'), [4]), (erase(b'5', b'a'), [4]),
                         (put(b'5', b'b', 'blue'), [1, 4])]:
        data = journal(*chain, fork, change)
        known(data, [ask(text='red'), ask(b'side', 'red'), ask(text='red', as_of=4),
                     ask(text='red', as_of=1), ask(b'side', 'red', as_of=4), ask(b'side', 'red', as_of=5),
                     ask(text='red', as_of=6), ask(text='red', as_of=7), ask(b'nope', 'red'),
                     ask(b'nope', 'red', as_of=9)],
              [main, [1, 2, 3, 4], [1, 2, 3, 4], [1], 'refused revision predates branch',
               [1, 2, 3, 4], main, 'refused future revision', 'refused unknown branch',
               'refused unknown branch' if sys.platform == 'darwin' else 'refused future revision'])
    # A merge brings the child's values and removes what the old ones built.
    data = journal(*chain, fork, put(b'w', b'a', 'red red', branch=b'side'), command(b'merge', b'm', target=b'side'))
    known(data, [ask(text='red'), ask(b'side', 'red'), ask(text='red', as_of=6)], [[5, 4], [5, 4], [1, 2, 3, 4]])
    # A damaged journal is refused, not searched.
    known(data[:100] + b'!' + data[101:], [ask(text='red')], ['invalid'])
    known(data[:-3], [ask(text='red', as_of=0)])
    # Compacted: revisions below the floor are gone, later commands still count.
    data = journal(*chain, fork, put(b'5', b'a', 'blue'))
    for keep, floor in [(100, 1), (3, 5), (1, 7)]:
        small_ = maintained(data, folder, 'c', keep)
        assert small_.startswith(b'TRAG0002') and last(small_) == 7   # The checkpoint counts as one.
        small_ = appended(small_, put(b'x', b'd', 'red again'))
        known(small_, [ask(text='red'), ask(b'side', 'red'), ask(text='red', as_of=max(floor - 1, 1)),
                       ask(text='red', as_of=floor), ask(text='red', as_of=9),
                       ask(b'nope', 'red', as_of=1)],
              [[6], [1, 2, 3, 4], None, None, 'refused future revision', None])
        known(small_, [ask(b, 'red blue', as_of=r) for b in (b'main', b'side') for r in range(10)])
    # A checkpoint holds the postings, whatever the text says.
    two = journal(put(b'1', b'a', '東京都'), put(b'2', b'b', 'plain words'))
    old = appended(two, b'POST0001' + small(0) + small(2) + word('東京都'.encode(), (1, 1)) + word(b'made', (2, 3)))
    known(appended(old, put(b'3', b'c', 'words made')),
          [ask(text=t) for t in ['東京', '京都', 'made', 'words', 'plain', '東京都']],
          [[1], [1], [2, 3], [3], [], [1]])
    # A later run can turn an earlier word into a shared piece. Combine
    # frequencies by ID even when the pieces arrive out of record order.
    merged = (b'POST0001' + small(0) + small(2) + word('東京'.encode(), (1, 2)) +
              word('東京都'.encode(), (2, 4)) + word('東京'.encode(), (2, 1)) +
              word(b'plain', (1, 1)) + word(b'plain') + word(b'plain', (2, 3)))
    combined = appended(appended(two, merged), put(b'3', b'c', 'plain 東京'))
    known(combined, [ask(text=t) for t in ['東京', '京都', 'plain', '東京都 plain']])
    real = maintained(two, folder, 'c')
    assert b'POST0002' in real
    known(real, [ask(text=t) for t in ['東京', 'plain']], [[1], [2]])
    known(maintained(real, folder, 1), [ask(text=t) for t in ['東京', 'plain']], [[1], [2]])
    # Past 256 commands the Store saves an image and searches from it.
    rng = random.Random(7)
    data, branches, revisions, words = corpus(rng, 700)
    assert known(data, random_queries(rng, branches, revisions, words, 200)) != ['invalid']
    known(maintained(data, folder, 'c', 300), random_queries(rng, branches, revisions, words, 200))
    data, branches, revisions, words = corpus(rng, 700, space=(384, b'm'))
    queries = random_queries(rng, branches, revisions, words, 200, (384, b'm'))
    assert known(data, queries) != ['invalid']
    known(maintained(data, folder, 'c', 300), queries)
    # Vectors: nearest first, equal scores keep the older record, and a query
    # with text adds up places in both lists.
    def vec(request, key, text, *numbers, target=b'm'):
        return command(b'write', request, [entry(key, text.encode(), vector=floats(*numbers))], target=target)

    data = journal(vec(b'1', b'a', 'red', 1, 0), vec(b'2', b'b', 'blue', 0, 1), vec(b'3', b'c', 'red red', 1, 0),
                   put(b'4', b'd', 'red'), vec(b'5', b'e', 'green', -1, 0))
    near = dict(vector=floats(1, 0), model=b'm')
    known(data, [ask(**near), ask(k=2, **near), ask(text='red', **near), ask(text='nothing', **near),
                 ask(text='...', **near), ask(k=0, **near), ask(text='red', k=1, **near)],
          [[1, 3, 2, 5], [1, 3], [1, 3, 2, 4, 5], [1, 3, 2, 5], [1, 3, 2, 5], [], [1]])
    # Refusals, in the Store's order: the vector, the revision, the branch, the
    # model and then the dimension, even when nothing is asked for.
    wrong = dict(vector=floats(1, 0, 0), model=b'x')
    known(data, [ask(b'nope', as_of=99, vector=floats(0, 0)), ask(b'nope', vector=floats(math.nan, 1)),
                 ask(b'nope', vector=floats(*[1] * 16385)), ask(b'nope', vector=floats(*[0] * 16385)),
                 ask(b'nope', vector=floats(0, math.inf)), ask(as_of=99, **wrong), ask(b'nope', **wrong),
                 ask(**wrong), ask(k=0, **wrong), ask(vector=floats(1, 0, 0), model=b'm'),
                 ask(vector=floats(1, 0), model=b''), ask(vector=floats(*[1] * 16384), model=b'm')],
          ['refused zero vector', 'refused non-finite vector', 'refused vector too large',
           'refused vector too large', 'refused non-finite vector', 'refused future revision',
           'refused unknown branch', 'refused embedding model mismatch', 'refused embedding model mismatch',
           'refused vector dimension mismatch', 'refused embedding model mismatch',
           'refused vector dimension mismatch'])
    # Without vectors any model and dimension pass, and word scores become ranks.
    known(journal(put(b'1', b'a', 'red')), [ask(**near), ask(text='red', **wrong)], [[], [1]])
    # Replaced and deleted records leave the scan, on their branch only.
    changed = journal(vec(b'1', b'a', 'one', 1, 0), vec(b'2', b'b', 'two', 1, 1), command(b'fork', b'f', target=b'side'),
                      vec(b'3', b'a', 'new', 0, 1), erase(b'4', b'b'))
    old = [ask(as_of=r, **near) for r in range(6)] + [ask(b'side', **near)]
    known(changed, old, [[3], [1], [1, 2], [1, 2], [2, 3], [3], [1, 2]])
    for keep in (100, 3, 1):
        known(maintained(changed, folder, 'c', keep), old)
    known(maintained(changed, folder, 'c'), old)
    # Bytes only a hand-made checkpoint holds: the AVX2 kernel would saturate on
    # -128, so search refuses the file that the Store reads.
    low = appended(journal(vec(b'1', b'a', 'x', 1, 0)), b'POST0002' + small(0) + small(1) +
                   small(2) + floats(1 / 127) + b'\x80\x01')
    assert run('./search', low, [ask(**near)])[0] == ['unsupported']
    # Every dimension up to past two kernel blocks.
    rng = random.Random(3)
    for dimension in range(1, 131):
        data = journal(*[vec(b'%d' % i, b'k%d' % i, 't', *struct.unpack('<%df' % dimension, values(rng, dimension)))
                         for i in range(12)])
        known(data, [ask(vector=values(rng, dimension), model=b'm', k=ALL) for _ in range(3)])
    # Every character of the first plane, inside a word.
    chars = [chr(c) for c in range(1, 0x10000) if not 0xd800 <= c < 0xe000]
    data = journal(command(b'write', b'1', [entry(b'k%d' % i, ('q%sr' % c).encode())
                                             for i, c in enumerate(chars)]))
    known(data, [ask(text='q r', k=ALL)] +
          [ask(text=' '.join('q%sr' % c.upper() for c in chars[i:i + 4096]), k=ALL)
           for i in range(0, len(chars), 4096)])
    return seen


def timing(folder, runs=9):
    """Two corpora, each in under 256 commands: the Store saves an image after
    that, so both programs replay the whole journal."""
    rng = random.Random(1)
    words = [b''.join(rng.choice([b'ka', b'lo', b'mi', b'nu', b're', b'sa', b'ti', b'vo']) for _ in range(5))
             for _ in range(5000)] + WORDS
    weights = [1 / n for n in range(1, len(words) + 1)]
    rng.shuffle(words)

    def text(n):
        return b' '.join(rng.choices(words, weights, k=n))

    bodies = [command(b'write', b'r%d' % c, [entry(b'k%d' % rng.randrange(10**9), text(rng.randrange(5, 40)))
                                             for _ in range(100)]) for c in range(220)]
    data = journal(*bodies)
    queries = [ask(text=text(rng.randrange(1, 6))) for _ in range(1000)]
    measure(folder, data, queries, '22,000 records', runs)
    data = journal(*[command(b'write', b'r%d' % c, [entry(b'k%d.%d' % (c, i), b'x', vector=unit(rng))
                                                    for i in range(100)], target=b'm') for c in range(200)])
    measure(folder, data, [ask(vector=unit(rng), model=b'm') for _ in range(200)],
            '20,000 vectors of 384 dimensions', runs)


def unit(rng):
    return floats(*[rng.gauss(0, 1) for _ in range(384)])


def measure(folder, data, queries, what, runs):
    times = {'./search': [], './search_reference': []}
    answers = {}
    for i in range(runs):
        for program in list(times)[::1 if i % 2 else -1]:
            path = Path(folder) / 'journal'
            out, err = run(program, data, queries, *([str(path)] if 'reference' in program else []))
            times[program].append([int(x) / 1e6 for x in err.split()[1::2]])
            assert answers.setdefault('all', out) == out and len(out) == len(queries)
            for extra in Path(folder).iterdir():
                assert extra.name == 'journal', extra  # No image was saved.
                extra.unlink()
    print(f'{what}, {len(data)} journal bytes, {len(queries)} queries, k=10, medians of {runs} runs')
    for program, samples in times.items():
        build, query = (statistics.median(column) for column in zip(*samples))
        print(f'{program}: build {build:.1f} ms, queries {query:.1f} ms ({query / len(queries) * 1000:.0f} us each)')


def main():
    if sys.argv[1:] == ['--time']:
        with tempfile.TemporaryDirectory(dir='.') as folder:
            return timing(folder)
    seed, count = map(int, sys.argv[1:] or (1, 5000))
    with tempfile.TemporaryDirectory(dir='.') as folder:
        print('fixed cases match the C++ Store', dict(fixed(folder)))
        print('random queries match the C++ Store, seed', seed, dict(compare(seed, count, folder)))


if __name__ == '__main__':
    main()
