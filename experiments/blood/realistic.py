"""Synthetic journals and queries with text that reaches the ranking rules:
threads of numbered keys, near-copies, long and short passages, stop words,
inflected words, questions, Chinese and Japanese."""
from test_base import damaged
from verify_replay import MAGIC, command, entry, journal as framed
from verify_search import (ALL, appended, ask, covered, last, maintained, query_vector, sizes, space, values)

ROOTS = ('rat hop control relat condit val oper sens agre fe plaster motor sing conflat troubl siz hap sk electr hope '
         'good adjust depend adopt effect angul homolog prob ceas fil fall hiss tann cri di ti gener').split()
SUFFIXES = ['', 's', 'es', 'ed', 'ing', 'eed', 'y', 'ies', 'sses', 'ss', 'ational', 'tional', 'enci', 'anci', 'izer',
            'logi', 'bli', 'alli', 'entli', 'eli', 'ousli', 'ization', 'ation', 'ator', 'alism', 'iveness',
            'fulness', 'ousness', 'aliti', 'iviti', 'biliti', 'icate', 'ative', 'alize', 'iciti', 'ical', 'ful',
            'ness', 'al', 'ance', 'ence', 'er', 'ic', 'able', 'ible', 'ant', 'ement', 'ment', 'ent', 'ion', 'sion',
            'tion', 'ou', 'ism', 'ate', 'iti', 'ous', 'ive', 'ize', 'e', 'll', 'ated', 'bled', 'ized', 'ting',
            'pped', 'zzed', 'eds', 'ings', '2', '2s']
TOPICS = ('deploy database port editor server release branch merge review test build cache token login dinner '
          'garden bicycle printer camera invoice meeting Tokyo Berlin kitchen password schedule').split()
STOP = ('a an and are as at be but by can did do does for from had has have he her his how i if in into is it '
        'its just me my of on or our she so than that the their them then there these they this to too was we '
        'were what when where which who why will with would you your about after again all also not no').split()
ODD = ("recent late mention talk said told say tell ask happen way activity participate partake thing example "
       "it's don't we're can't Max's the server's children's James' e-mail v1.2.3 snake_case .env U.S. x2 2026 42 "
       "café Zoë naïve ＡＢＣ don’t O'Brien rock'n'roll end. -dash- under_ _lead a.b-c'd").split()
CJK = ('東京都は日本の首都です 京都に行きます 天气很好我们去公园 北京大学的学生 ひらがなとカタカナ 東京タワーは高い '
       '明日の会議は三時からです データベースを移行した 天 の 々〇 ｶﾀｶﾅ abc東京2024 𠮷野家').split()


def word(rng, vocabulary):
    r = rng.random()
    if r < .28:
        return rng.choice(STOP)
    if r < .33:
        return rng.choice(ODD)
    if r < .39:
        run = rng.choice(CJK)
        start = rng.randrange(len(run))
        return run[start:start + rng.randrange(1, 9)]
    return rng.choice(vocabulary)


def sentence(rng, vocabulary, n):
    out = ' '.join(word(rng, vocabulary) for _ in range(n))
    return out + rng.choice(['.', '.', '?', '?"', '', ' ?', '!', '\n'])


class Writer:
    """One corpus's words, keys and past passages."""

    def __init__(self, rng):
        self.rng = rng
        inflected = [r + s for r in rng.sample(ROOTS, rng.randrange(3, 12))
                     for s in rng.sample(SUFFIXES, rng.randrange(2, 9))]
        self.vocabulary = inflected + rng.sample(TOPICS, rng.randrange(3, len(TOPICS)))
        self.homes = [rng.choice(['chat/%d:', 'doc#%d#', 'mail/%d/', 'log:%d:', 'note%d:', 'a/b/c%d:']) % i
                      for i in range(rng.randrange(1, 8))]
        self.texts = []

    def text(self):
        rng = self.rng
        kind = rng.random()
        if kind < .15 and self.texts:  # A near-copy of an earlier passage.
            words = rng.choice(self.texts).split(' ')
            for _ in range(rng.randrange(0, 3)):
                words[rng.randrange(len(words))] = word(rng, self.vocabulary)
            out = ' '.join(words)
        elif kind < .2:
            out = ' '.join(sentence(rng, self.vocabulary, rng.randrange(8, 20)) for _ in range(rng.randrange(5, 20)))
        elif kind < .5:
            out = sentence(rng, self.vocabulary, rng.randrange(1, 4))
        else:
            out = sentence(rng, self.vocabulary, rng.randrange(4, 25))
        out = out or 'x'
        self.texts.append(out)
        return out.encode()

    def key(self, numbers):
        rng = self.rng
        r = rng.random()
        if r < .06:
            return rng.choice([b'plain', b'name/last', b'x:', b':5', b'7', b'a#b', b'chat/1:1234567890123456']) + \
                b'%d' % rng.randrange(3) * rng.randrange(2)
        number = rng.randrange(numbers)
        home = rng.choice(self.homes)
        if r < .12:
            return (home + '%03d' % number).encode()
        return (home + str(number)).encode()

    def query(self):
        rng = self.rng
        r = rng.random()
        if r < .02:
            return ''
        if r < .05:
            return rng.choice([' ', '...', 'the of and', "it's what we are", 'zzz qqq'])
        if r < .08:  # Many distinct words, so the term table grows.
            return sentence(rng, self.vocabulary + ROOTS + TOPICS, rng.randrange(20, 160))
        if r < .5 and self.texts:  # Part of a passage that was written.
            words = rng.choice(self.texts).split(' ')
            start = rng.randrange(len(words))
            out = words[start:start + rng.randrange(1, 9)]
            return ' '.join(out + [word(rng, self.vocabulary) for _ in range(rng.randrange(3))])
        return sentence(rng, self.vocabulary, rng.randrange(1, 10))


def corpus(rng, folder, maintain, vectors, records):
    """A journal of about `records` records with replacements, deletions, forks
    and merges. Returns it with its branches, last revision, writer and space."""
    writer = Writer(rng)
    chosen = space(rng) if vectors else None
    numbers = max(3, records // max(1, len(writer.homes)) + rng.randrange(1, 10))
    data, names, open_, request, written = MAGIC, [b'main'], [b'main'], 0, 0

    def body(op, branch, entries=(), target=b''):
        nonlocal data, request
        request += 1
        if op == b'write' and chosen:
            target = chosen[1]
        data = appended(data, command(op, b'r%d' % request, entries, branch=branch, target=target))

    def write(branch, keys):
        nonlocal written
        entries = []
        for key in keys:
            if rng.random() < .06:
                entries.append(entry(key, erase=1))
                continue
            vector = values(rng, chosen[0]) if chosen and rng.random() < .85 else b''
            entries.append(entry(key, writer.text(), vector=vector))
            written += 1
        body(b'write', branch, entries)

    def keys(n):
        return list(dict.fromkeys(writer.key(numbers) for _ in range(n)))

    step = 0
    while written < records:
        step += 1
        r = rng.random()
        if r < .06:
            child, parent = b'side%d' % step, rng.choice(open_)
            body(b'fork', parent, target=child)
            names.append(child)
            open_.append(child)
            if rng.random() < .5:  # New keys always merge.
                write(child, [b'new%d:%d' % (step, i) for i in range(rng.randrange(1, 4))])
                body(b'merge', parent, target=child)
                open_.remove(child)
        else:
            write(rng.choice(open_), keys(rng.choice([1, 2, 5, 15, 30])))
        if maintain and rng.random() < .1:
            data = maintained(data, folder, *rng.choice([['c'], [1], [rng.randrange(1, 30)], ['c', 3], [5, 'c']]))
    return data, names, last(data), writer, chosen


def big(rng, dimension=0):
    """20,000 records in threads, in few enough commands that the Store saves no
    image, and a writer of queries for them."""
    writer = Writer(rng)
    writer.vocabulary = [r + s for r in ROOTS for s in SUFFIXES[:12]] + TOPICS
    writer.homes = ['chat/%d:' % i for i in range(200)]
    bodies = []
    for c in range(200):
        entries = [entry(('%s%d' % (writer.homes[c], i)).encode(), writer.text(),
                         vector=values(rng, dimension) if dimension else b'') for i in range(100)]
        bodies.append(command(b'write', b'r%d' % c, entries, target=b'm' if dimension else b''))
    return framed(*bodies), writer


def journal(rng, folder, seen):
    """A corpus of any size and file shape."""
    shape = rng.random()
    records = rng.choice([rng.randrange(1, 20), rng.randrange(20, 100), rng.randrange(100, 180),
                          rng.randrange(100, 180), rng.randrange(180, 500)])
    vectors = rng.random() < .6
    maintain = .15 < shape < .55
    data, names, revisions, writer, chosen = corpus(rng, folder, maintain, vectors, records)
    seen['corpora over 100 records' if records >= 100 else 'corpora under 20 records' if records < 20
         else 'corpora of 20 to 99'] += 1
    if data.startswith(b'TRAG0002'):
        seen['compacted'] += 1
        if shape < .2:
            data = damaged(rng, data, 1)[0]
    elif shape < .15 and sizes(data):
        data = covered(rng, data, sizes(data), [w.encode() for w in writer.vocabulary])
        revisions += 1
    return data, names, revisions, writer, chosen


def queries(rng, names, revisions, writer, chosen, n, mode):
    out = []
    for _ in range(n):
        text = writer.query()
        vector, model = b'', b''
        kind = rng.random()
        if kind < (.55 if chosen else .08):
            vector, model = query_vector(rng, *(chosen or (3, b'')))
            if kind < (.1 if chosen else .01):
                text = ''
        out.append(ask(rng.choice(names) if rng.random() < .97 else b'nope', text,
                       rng.choice([0, 1, 3, 5, 5, 10, 10, 20, 21, 25, 60, 100, ALL]),
                       rng.randrange(revisions + 3) if rng.random() < .2 else 0, vector, model, mode))
    return out
