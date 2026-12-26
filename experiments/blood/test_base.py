"""Compacted journals replay as the real C++ Store reads them.

Run by test_checkpoints.py, after replay, store_reference and the objects.
"""
import random
import subprocess
import sys
import tempfile
from pathlib import Path

from test_groups import checksum, number
from verify_replay import blood, command, entry, store

MAGIC = b'TRAG0002'


def frames(data):
    at, out = len(MAGIC), []
    while at < len(data):
        seq = int.from_bytes(data[at:at + 8], 'little')
        size = int.from_bytes(data[at + 8:at + 16], 'little')
        out.append((seq, data[at + 32:at + 32 + size]))
        at += 40 + size
    return out


def journal(parts, magic=MAGIC):
    data = magic
    for seq, body in parts:
        header = number(seq) + number(len(body)) + checksum(body)
        data += header + checksum(header) + body + b'COMMIT08'
    return data


def real(folder):
    build = ['clang++' if sys.platform == 'darwin' else 'g++', '-O1', '-std=c++20', '-pthread', 'test_compact_maker.cpp',
             'store.o', 'model.o', 'engine.o', '-o', f'{folder}/compactor']
    subprocess.run(build, check=True)
    out = []
    for i, (keep, kind) in enumerate([(100, 'plain'), (3, 'plain'), (1, 'plain'), (2, 'vectors'), (3, 'twice')]):
        path = Path(folder) / f'c{i}'
        subprocess.run([f'{folder}/compactor', str(path), str(keep), kind], check=True)
        out.append(path.read_bytes())
    return out


def appended(data, *bodies):
    parts = frames(data)
    seq = parts[-1][0]
    return journal(parts + [(seq + i, b) for i, b in enumerate(bodies, 1)])


def damaged(rng, data, count):
    """Change the base body, then make its checksum right again."""
    (seq, base), *rest = frames(data)
    out = []
    for _ in range(count):
        body = bytearray(base)
        at = rng.randrange(8, len(body))
        roll = rng.random()
        if roll < .7:
            body[at] = rng.choice((0, 1, 2, 3, 255, body[at] ^ 1, rng.randrange(256)))
        elif roll < .8:
            del body[at:]
        elif roll < .9:
            body[at:at] = bytes([rng.randrange(256)])
        else:
            del body[at]
        out.append(journal([(seq, bytes(body)), *rest]))
    return out


def main():
    rng = random.Random(2)
    with tempfile.TemporaryDirectory(dir='.') as folder:
        made = real(folder)
        samples = list(made)
        forged = set()
        for data in made:
            parts = frames(data)
            # Expired and retained request IDs are both refused when reused.
            for request in (b'r1', b'r5', b'r8', b'fresh'):
                samples.append(appended(data, command(b'write', request, [entry(b'z', b'z')])))
            samples += [journal(parts[1:]), journal(parts[:1] + parts),
                        journal(parts, b'TRAG0001'), journal([(7, parts[0][1])]),
                        journal([(0, parts[0][1])]), data[:-1], data[:len(data) // 2]]
            changed = damaged(rng, data, 500)
            forged.update(changed)
            samples += changed
        answers = store(samples, folder)
    for data, want in zip(made, answers):
        assert want.count('\n') > 3 and 'branch ' in want, want
    assert 30 < sum(a == 'invalid\n' for a in answers) < len(answers) - 30
    refused = 0
    for data, want in zip(samples, answers):
        got = blood(data)
        # Only a forged base may be refused where the C++ reads it.
        if got == 'unsupported\n' != want and data in forged:
            refused += 1
            continue
        assert got == want, (data, got, want)
    print(len(samples) - refused, 'compacted journals match the C++ Store,', refused, 'forged ones refused as unsupported')
    import test_base_size  # noqa: F401  runs on import


if __name__ == '__main__':
    main()
