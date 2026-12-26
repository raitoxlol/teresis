"""Compare Blood's recall with the real C++ Store, which has no reader model.

Usage: verify_recall.py [SEED COUNT]   (COUNT is the number of random queries)
       verify_recall.py --time
"""
import random
import sys
import tempfile
from collections import Counter

import realistic
from verify_replay import command, entry, journal
from verify_search import ALL, ask, check, floats, hits, measure, unit


def fixed(folder):
    seen = Counter()

    def known(data, queries, expected=None):
        answers = check(data, queries, folder, seen)
        if expected is not None:
            got = [line if line.startswith('refused') else [i for i, _ in hits(line)] for line in answers]
            assert got == expected, (got, expected)

    def look(text, **more):
        return ask(text=text, mode=2, **more)

    def records(pairs, vectors={}, model=b''):
        return journal(command(b'write', b'r', [entry(k.encode(), t.encode(), vector=vectors.get(k, b''))
                                                for k, t in pairs], target=model))

    data = records([('a', 'tea time')])
    # The order of the checks: text, vector, branch, revision, model, size.
    known(data, [look('', branch=b'nope', vector=floats(0.0)), look('tea', branch=b'nope', vector=floats(0.0)),
                 look('tea', branch=b'nope', as_of=9), look('tea', as_of=9), look('tea', k=0, as_of=9),
                 look('tea', k=0), look('zzz')],
          ['refused empty recall query', 'refused zero vector', 'refused unknown branch', 'refused future revision',
           'refused future revision', [], []])
    # Threads: the line after a match, padded numbers, number 0, and gaps of
    # up to 8 numbers and no more.
    filler = [('other%d' % i, 'tea ' * (i + 1)) for i in range(30)]
    for home, numbers in (('chat/1:', ['0', '1', '2']), ('doc#', ['007', '008', '016']), ('m/', ['1', '9', '18']),
                          ('n:', ['09', '10', '11']), ('t:', ['1', '17', '34'])):
        lines = [(home + n, text) for n, text in zip(numbers, ['where is the tea?', 'in the tin', 'tea tea tea'])]
        data = records(filler + lines)
        known(data, [look('where tea', k=k) for k in (1, 3, 5, 6, 10, 20, 21, 25, 50, 60, ALL)])
    # Meaning alone, all equally close, all but one, and vectors without words.
    for values in ([1, 1, 1], [1, 0, 0], [-1, -1, -1], [-1, -1, 0]):
        vectors = {'q:%d' % i: floats(1.0 * v, 1.0 - v * v) for i, v in enumerate(values)}
        data = records([('q:0', 'alpha'), ('q:1', 'beta'), ('q:2', 'gamma'), ('q:3', 'delta alpha')], vectors, b'm')
        known(data, [look(text, vector=floats(1.0, 0.0), model=b'm', k=k)
                     for text in ('alpha', 'zzz') for k in (1, 4, 100)])
    return seen


def compare(seed, count, folder):
    rng, seen, asked = random.Random(seed), Counter(), 0
    while asked < count:
        data, names, revisions, writer, chosen = realistic.journal(rng, folder, seen)
        queries = realistic.queries(rng, names, revisions, writer, chosen, min(25, count - asked), 2)
        if check(data, queries, folder, seen) not in (None, ['invalid']):
            asked += len(queries)
    assert seen['answers with hits'] > count // 2, seen
    return seen


def timing(folder):
    """The C++ Store scans vectors on a second thread here; Blood uses one. Run
    under `taskset -c 0` to give both one core."""
    for dimension in (0, 384):
        rng = random.Random(1)
        data, writer = realistic.big(rng, dimension)
        more = dict(model=b'm') if dimension else {}
        queries = [ask(text=writer.query() or 'x', mode=2, vector=unit(rng) if dimension else b'', **more)
                   for _ in range(200)]
        measure(folder, data, queries, f'20,000 records, recall, {dimension} dimensions', 9)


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
