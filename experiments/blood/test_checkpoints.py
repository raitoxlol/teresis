"""Checkpointed journals replay as the real C++ Store reads them.

Run from here after replay, store_reference and the engine objects are built.
"""
import random
import subprocess
import sys
import tempfile
from pathlib import Path

from test_groups import checksum, field, frame, number
from verify_replay import MAGIC, blood, command, entry, store


def small(n):
    return n.to_bytes(4, 'little')


def bodies(data):
    at, out = len(MAGIC), []
    while at < len(data):
        size = int.from_bytes(data[at + 8:at + 16], 'little')
        out.append(data[at + 32:at + 32 + size])
        at += 40 + size
    return out


def journal(parts):
    data, seq = MAGIC, 1
    for body in parts:
        data += frame(seq, body)
        seq += int.from_bytes(body[8:16], 'little') if body.startswith(b'GRUP0001') else 1
    return data


def real(folder):
    build = ['clang++' if sys.platform == 'darwin' else 'g++', '-O1', '-std=c++20', '-pthread', 'test_checkpoint_maker.cpp',
             'store.o', 'model.o', 'engine.o', '-o', f'{folder}/maker']
    subprocess.run(build, check=True)
    out = []
    for kind in ('plain', 'vectors'):
        path = Path(folder) / kind
        subprocess.run([f'{folder}/maker', str(path), kind], check=True)
        out.append(path.read_bytes())
    return out


def word(text, *postings):
    return field(text) + b''.join(small(i) + small(tf) for i, tf in postings) + small(0)


def by_hand():
    """One write of two records, then checkpoints the Store may or may not take."""
    write = command(b'write', b'r1', [entry(b'a', b'x'), entry(b'b', b'y')])
    later = command(b'write', b'r2', [entry(b'c', b'z')])
    big = 2**32 - 1
    out = []
    for magic in (b'POST0001', b'POST0002'):
        def post(after, through, *words, vectors=None, magic=magic):
            packed = small(0) * max(0, min(through - after, 8)) if vectors is None else vectors
            return magic + small(after) + small(through) + (packed if magic == b'POST0002' else b'') + b''.join(words)

        x = word(b'x', (1, 1))
        cjk = '東京都'.encode()
        pair = '東京'.encode()
        for marks in ([post(0, 2, x, word(b'y', (2, 1)))],
                      [post(0, 1, x), post(1, 2)],
                      [post(0, 2)],
                      [post(1, 2)],
                      [post(0, 0)],
                      [post(0, 3)],
                      [post(0, 65537)],
                      [post(0, 2), post(0, 2)],
                      [post(0, 2, word(b'x', (1, 0)))],
                      [post(0, 2, word(b'x', (3, 1)))],
                      [post(0, 2, word(b'x', (0, 1)))],
                      [post(0, 2, word(b'x', (2, 1), (1, 1)))],
                      [post(0, 2, word(b'x', (1, 1), (1, 1)))],
                      [post(0, 2, x, x)],
                      [post(0, 2, word(b'x', (2, 1)), word(b'y'), x)],
                      [post(0, 2, x, word(b'x'), word(b'x', (2, 5)))],
                      [post(0, 1, x), post(1, 2, word(b'x', (1, 5)))],
                      [post(0, 1, x), post(1, 2, word(b'x', (2, big)))],
                      [post(0, 2, word(pair, (1, 1)), word(cjk, (1, big // 2)))],
                      [post(0, 2, word(pair, (1, 2)), word(cjk, (1, big // 2)))],
                      [post(0, 2, word('東東東'.encode(), (2, big // 2 + 1)))],
                      [post(0, 2, word(b'x', (1, 1)), word(b'x', (2, 1)))],
                      [post(0, 2, word(b'', (1, 1)))],
                      [post(0, 2, x)[:-1]],
                      [post(0, 2, x) + b'\0'],
                      [post(0, 2, word(b'x', (1, big)), word(b'y', (1, 1)))],
                      [post(0, 2, word(cjk, (1, big)))],
                      [post(0, 2, word(cjk, (1, 1)), word(cjk, (2, 1)))]):
            out.append(journal([write, *marks, later]))
        # A checkpoint may come before the records it covers, never without them.
        out.append(journal([post(0, 2), write]))
        out.append(journal([post(0, 3), write, later]))
        out.append(journal([post(0, 3), write]))
    for vectors in (small(1) + small(0x3f800000) + b'\x7f' + small(0),
                    small(1) + small(0) + b'\x7f' + small(0),
                    small(1) + small(0x7f800000) + b'\x7f' + small(0),
                    small(16385) + small(0x3f800000) + bytes(16385) + small(0)):
        out.append(journal([write, b'POST0002' + small(0) + small(2) + vectors]))
    return out


def damaged(rng, data, count):
    """Change one checkpoint body, then make its checksum right again."""
    parts = bodies(data)
    marks = [i for i, p in enumerate(parts) if p.startswith(b'POST000')]
    assert len(marks) == 2
    out = []
    for _ in range(count):
        i = rng.choice(marks)
        body = bytearray(parts[i])
        at = rng.randrange(8, len(body))
        roll = rng.random()
        if roll < .6:
            body[at] = rng.choice((0, 1, 2, 3, 255, body[at] ^ 1, rng.randrange(256)))
        elif roll < .75:
            del body[at:]
        elif roll < .9:
            body[at:at] = bytes([rng.randrange(256)])
        else:
            del body[at]
        out.append(journal([*parts[:i], bytes(body), *parts[i + 1:]]))
    return out


def main():
    rng = random.Random(1)
    with tempfile.TemporaryDirectory(dir='.') as folder:
        made = real(folder)
        samples = list(made)
        samples += by_hand()
        for data in made:
            parts = bodies(data)
            first = next(i for i, p in enumerate(parts) if p.startswith(b'POST000'))
            samples += [journal(parts[:first] + parts[first + 1:]),
                        journal(parts[:first + 1] + parts[first:]),
                        data[:-1], data[:-45]]
            samples += damaged(rng, data, 600)
        answers = store(samples, folder)
    for data, want in zip(made, answers):
        assert want.count('\n') > 3 and 'branch ' in want, want
    assert 30 < sum(a == 'invalid\n' for a in answers) < len(answers) - 30
    for data, want in zip(samples, answers):
        got = blood(data)
        assert got == want, (data, got, want)
    print(len(samples), 'checkpointed journals match the C++ Store')


if __name__ == '__main__':
    main()
    import test_base
    test_base.main()
