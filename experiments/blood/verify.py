import random
import statistics
import subprocess
import tempfile
import time
from pathlib import Path
from struct import pack


def crc(data):
    c = 0xffffffff
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ ((c & 1) * 0x82f63b78)
    return c ^ 0xffffffff


def number(n):
    return pack('<Q', n)


def field(s):
    return number(len(s)) + s


def frame(i, body):
    h = number(i) + number(len(body)) + number(crc(body))
    return h + number(crc(h)) + body + b'COMMIT08'


def command(i):
    return (field(b'put') + field(str(i).encode()) + field(b'main') +
            field(b'') * 2 + number(0) + number(1) + field(b'key') +
            field(b'x' * 128) + number(0) * 3)


def group(commands):
    return b'GRUP0001' + number(len(commands)) + b''.join(map(field, commands))


def damaged(rng):
    # Checksums stay valid for damaged group bodies, so the group rules decide.
    data, revision = magic, 1
    for _ in range(rng.randrange(1, 5)):
        commands = [rng.randbytes(rng.randrange(20)) for _ in range(rng.randrange(1, 5))]
        body, used = (group(commands), len(commands)) if rng.random() < .7 else (command(revision), 1)
        if body.startswith(b'GRUP') and rng.random() < .3:
            body = bytearray(body)
            at = rng.randrange(8, len(body))
            body[at] = rng.choice((0, 1, 255, body[at] ^ 1))
            body = bytes(body[:rng.randrange(8, len(body) + 1)] if rng.random() < .3 else body)
        data += frame(revision, body)
        revision += used + (rng.random() < .05)
    if rng.random() < .3:
        data = data[:rng.randrange(8, len(data))]
    return data


def run(tool):
    with path.open('rb') as stream:
        return subprocess.check_output(tool, stdin=stream).strip()


magic = b'TRAG0001'
first = frame(1, command(1))
tools = [['./inspect'], ['./reference', 'synthetic']]
with tempfile.TemporaryDirectory(dir='.') as directory:
    path = Path(directory) / 'synthetic'
    tools[1][1] = str(path)
    matched = Path(directory).resolve() / 'matched'
    subprocess.run(['g++', '-O3', '-std=c++20', 'matched.cpp', '-o', matched], check=True)
    tools.append([str(matched)])
    cases = [(magic, b'0 0'), (magic + first, b'1 0'),
             (b'badmagic', b'invalid'), (magic + frame(2, b''), b'invalid'),
             (magic + frame(1, b'BASE0001'), b'invalid')]
    for n in (1, 31, 32, 80, len(first) - 1):
        cases.append((magic + first[:n], f'0 {n}'.encode()))
    for i in (24, 40, -1):
        data = bytearray(first)
        data[i] ^= 1
        cases.append((magic + data, b'invalid'))
    for data, expected in cases:
        path.write_bytes(data)
        for tool in tools:
            actual = run(tool)
            assert actual == expected, (tool, actual, expected)
            assert path.read_bytes() == data
    print(len(cases), 'cases passed')
    data = magic + b''.join(frame(i, command(i)) for i in range(1, 10001))
    scanners = [tools[0], tools[2]]
    for data_case, expected in [(magic + frame(1, b'GRUP0001'), b'invalid'),
                                (magic + first + frame(2, b'')[:-1], b'1 39')]:
        path.write_bytes(data_case)
        for tool in scanners:
            assert run(tool) == expected
            assert path.read_bytes() == data_case

    rng, seen = random.Random(1), {}
    for _ in range(400):
        sample = damaged(rng)
        path.write_bytes(sample)
        answers = [run(tool) for tool in tools]
        assert answers[0] == answers[1] == answers[2], (sample, answers)
        assert path.read_bytes() == sample
        kind = 'invalid' if answers[0] == b'invalid' else 'accepted'
        seen[kind] = seen.get(kind, 0) + 1
    assert min(seen.get('invalid', 0), seen.get('accepted', 0)) > 50, seen
    print('400 random grouped journals match the C++ engine', seen)

    cold = [[], []]
    warm = [[], []]
    for trial in range(6):
        path = Path(directory) / f'fixture-{trial}'
        path.write_bytes(data)
        for repeat in range(4):
            first_index = (trial + repeat) % 2
            for i in (first_index, 1 - first_index):
                start = time.perf_counter()
                result = run(scanners[i])
                elapsed = time.perf_counter() - start
                assert result == b'10000 0', result
                assert path.read_bytes() == data
                (warm if repeat else cold)[i].append(elapsed * 1000)
    print(len(data), 'bytes')
    for i, name in enumerate(('Blood', 'C++')):
        print(name, 'cold median', statistics.median(cold[i]),
              'ms, warm median', statistics.median(warm[i]), 'ms')
