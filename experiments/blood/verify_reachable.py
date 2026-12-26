#!/usr/bin/env python3
"""Can the real Store write a base that Blood refuses as unsupported?

Random fork, publish, observe, work, ack, merge, write, erase, compact,
checkpoint and reopen through the C++ Store only. After every compaction Blood
must list the file as the C++ does, so never "unsupported".

Usage: verify_reachable.py [FIRST_SEED SEEDS]   Needs replay, write_reference and
store_reference.
"""
import random
import sys
import tempfile
from collections import Counter
from pathlib import Path

from verify_replay import blood, store
from verify_serve import History, Server, line


def run(seed, folder, seen):
    rng = random.Random(seed)
    folder = folder / str(seed)  # The C++ keeps an index beside each file.
    folder.mkdir()
    history, path = History(rng), folder / 'live'
    server = Server(path, cpp=True)
    bases = []
    for step in range(600):
        roll = rng.random()
        if step > 20 and roll < .08:
            answer = server.ask(b'compact %d' % rng.choice([1, 2, 3, 10, 50]))
            assert answer == b'done\n', answer
            data = path.read_bytes()
            bases.append(data)
            seen['compactions'] += 1
        elif roll < .10:
            assert server.ask(b'checkpoint') == b'done\n'
            seen['checkpoints'] += 1
        elif roll < .12:
            server.close()
            server = Server(path, cpp=True)
            seen['reopens'] += 1
        else:
            c = history.next()
            answer = server.ask(line(**c))
            assert answer, c
            if answer.startswith(b'revision'):
                history.accepted(c, answer)
                seen[c['op']] += 1
                seen['erases'] += sum(c['op'] in ('write', 'publish') and not t for _, t, _ in c.get('entries', ()))
            else:
                seen['refused'] += 1
    server.close()
    bases.append(path.read_bytes())
    for data, want in zip(bases, store(bases, folder)):
        got = blood(data)
        assert got == want, (seed, got[:400], want[:400])
        sections, records = want.split('\nbranch '), []
        for section in sections:
            records.append({x.split()[2] for x in section.splitlines()[1:]})
        seen['bases with branches sharing a record'] += any(a & b for i, a in enumerate(records) for b in records[i + 1:])
        seen['journals compared'] += 1


def main():
    first, count = map(int, sys.argv[1:] or (1, 20))
    seen = Counter()
    with tempfile.TemporaryDirectory() as folder:
        for seed in range(first, first + count):
            run(seed, Path(folder), seen)
    assert seen['compactions'] and seen['merge'] and seen['bases with branches sharing a record']
    print(f'{count} histories, none unsupported:', dict(sorted(seen.items())))


if __name__ == '__main__':
    main()
