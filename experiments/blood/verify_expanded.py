"""Compare Blood's expanded search with the real C++ Store.

Usage: verify_expanded.py [SEED COUNT]   (COUNT is the number of random queries)
       verify_expanded.py --time
"""
import random
import sys
import tempfile
from collections import Counter

import realistic
from realistic import ROOTS, SUFFIXES
from verify_replay import command, entry, journal
from verify_search import ALL, ask, check, hits, measure


def fixed(folder):
    seen = Counter()

    def known(data, queries, expected=None):
        answers = check(data, queries, folder, seen)
        if expected is not None:
            got = [line if line.startswith('refused') else [i for i, _ in hits(line)] for line in answers]
            assert got == expected, (got, expected)

    def look(text, **more):
        return ask(text=text, mode=1, **more)

    def records(*texts):
        return journal(command(b'write', b'r', [entry(b'k/%d' % i, t.encode()) for i, t in enumerate(texts, 1)]))

    # Stemming finds other forms, stop words and punctuation-joined forms.
    data = records('running fast', 'she runs', 'ran home', "Max's e-mail", '東京タワー', 'the of and')
    known(data, [look('run'), look("max email"), look('e-mail'), look('京タ'), look('the of'), look('...'), look(''),
                 look('running', k=0), ask(b'nope', 'run', mode=1), look('run', as_of=2)],
          [[1, 2], [4], [4], [5], [6], [], [], [], 'refused unknown branch', 'refused future revision'])
    # Equal scores across posting blocks. Include overlapping spellings,
    # repeated terms and absent stems in both narrow and unbounded results.
    tied = records(*(['launch launch run runs running'] * 145 + ['run', 'launch', 'launch runs'] * 11))
    known(tied, [look(query, k=k) for query in ('launch', 'run', 'launch running absent', 'absent run launch')
                 for k in (1, 5, 49, 50, 51, ALL)])
    known(records(*(['launch'] * 145)), [look('launch', k=5)], [[1, 2, 3, 4, 5]])
    # Every suffix of every root: the stemmer decides which words match which.
    words = sorted({r + s for r in ROOTS for s in SUFFIXES})
    data = journal(*[command(b'write', b'r%d' % c, [entry(b'w%d' % i, words[i].encode())
                                                    for i in range(c, min(c + 500, len(words)))])
                     for c in range(0, len(words), 500)])
    known(data, [look(w, k=100) for w in words])
    # The e that bl gains, and words too long to stem.
    stems = ['deliver', 'deliverabled', 'adjust', 'adjustabled', 'a' * 70, 'a' * 70 + 's', 'a' * 62, 'a' * 62 + 's']
    known(records(*stems), [look(w) for w in stems])
    # Records so long on average that the length weight stops rising.
    known(records(*['tea ' * n + 'pad ' * (900 - n * 7) for n in range(1, 60)]), [look('tea'), look('pad tea', k=60)])
    # Feedback, phrases and the term table past each of its sizes.
    rng = random.Random(11)
    data, names, revisions, writer, chosen = realistic.corpus(rng, folder, False, True, 600)
    known(data, [look(' '.join(rng.sample(words, n)) + ' ' + writer.query(), k=20)
                 for n in (1, 7, 8, 12, 13, 14, 28, 29, 30, 58, 59, 60, 126, 127, 128, 256, 257, 300, 600)])
    # More than 24 word pairs, and repeated words in a long query.
    known(data, [look(' '.join(rng.choices(writer.vocabulary, k=n)), k=50) for n in (10, 30, 80) for _ in range(10)])
    return seen


def compare(seed, count, folder):
    rng, seen, asked = random.Random(seed), Counter(), 0
    while asked < count:
        data, names, revisions, writer, chosen = realistic.journal(rng, folder, seen)
        queries = realistic.queries(rng, names, revisions, writer, chosen, min(25, count - asked), 1)
        if check(data, queries, folder, seen) not in (None, ['invalid']):
            asked += len(queries)
    assert seen['answers with hits'] > count // 2, seen
    return seen


def timing(folder):
    rng = random.Random(1)
    data, writer = realistic.big(rng)
    measure(folder, data, [ask(text=writer.query(), mode=1) for _ in range(200)], '20,000 records, expanded', 9)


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
