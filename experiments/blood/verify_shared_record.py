#!/usr/bin/env python3
"""Damaged compacted bases where two keys share one record, with commands after.

A command on either key then changes what the other lists, so replay has to keep
each appended row's own changes. The files in damaged/ are named cases kept from
this search. A forged base with a valid checksum is needed for each of them.
Needs replay, store_reference and the objects of test_base.py.

    verify_shared_record.py        the named cases
    verify_shared_record.py 0|1|2  a third of the search for damaged bases
"""
import subprocess
import sys
import tempfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from test_base import appended, frames, journal, real
from verify_replay import blood, command, entry, store

HERE = Path(__file__).resolve().parent


def shared(answer):
    """The keys of the first record that two keys of one branch list."""
    seen = {}
    for line in answer.splitlines()[1:]:
        words = line.split()
        if words[0] == 'branch':
            seen = {}
            continue
        first = seen.setdefault(words[2], words[0])
        if first != words[0]:
            return bytes.fromhex(first), bytes.fromhex(words[0])


def tails(a, b):
    put = lambda request, *entries, **more: command(b'write', request, list(entries), **more)
    yield [put(b'n1', entry(b'z', b'z'))]
    for one, two in ((a, b), (b, a)):
        yield [put(b'n1', entry(b'z', b'z')), put(b'n2', entry(one, b'x')), put(b'n3', entry(b'z', b'y'))]
        yield [put(b'n1', entry(one, erase=1)), put(b'n2', entry(b'z', b'z')), put(b'n3', entry(two, b'x'))]


def answers_of(part, folder):
    """store, or None where a damaged file crashes the C++ Store."""
    try:
        with tempfile.TemporaryDirectory(dir=folder) as own:
            return store(part, own)
    except subprocess.CalledProcessError:
        if len(part) == 1:
            return [None]
        half = len(part) // 2
        return answers_of(part[:half], folder) + answers_of(part[half:], folder)


def batched(samples, folder):
    """In parts, so the command line stays short enough, three at a time."""
    parts = [samples[at:at + 500] for at in range(0, len(samples), 500)]
    with ThreadPoolExecutor(3) as pool:
        return [a for part in pool.map(lambda p: answers_of(p, folder), parts) for a in part]


def named():
    """The kept cases. Blood refuses each as unsupported instead of reading it
    differently from the C++. Returns those it does not refuse."""
    failed = []
    # value_missing: C++ lists key "a", Blood did not. accepted_merge: C++
    # refuses a later merge, Blood accepted it. cpp_crash: the C++ Store dies,
    # history.back() of an empty history, native/agent/store.cpp:630.
    for name in ('value_missing', 'accepted_merge', 'cpp_crash'):
        got = blood((HERE / 'damaged' / f'{name}.agent').read_bytes())
        print(name, got.splitlines()[0])
        if got != 'unsupported\n':
            failed.append(name)
    return failed


def sweep(part):
    """A third of every single-byte change to the made bases."""
    with tempfile.TemporaryDirectory(dir='.') as folder:
        bases = []
        for data in real(folder):
            (seq, body), *rest = frames(data)
            for at in range(8, len(body)):
                for value in {1, 2, 3, 4, body[at] ^ 1} - {body[at]}:
                    changed = body[:at] + bytes([value]) + body[at + 1:]
                    bases.append(journal([(seq, changed), *rest]))
        bases = bases[part::3]
        pairs = [(data, shared(answer)) for data, answer in zip(bases, batched(bases, folder))
                 if answer and shared(answer)]
        assert pairs, 'no damaged base shares a record'
        samples = [appended(data, *tail) for data, pair in pairs for tail in tails(*pair)]
        answers = batched(samples, folder)
    got = [blood(data) for data in samples]
    refused = got.count('unsupported\n')
    differ = sum(w is not None and g not in (w, 'unsupported\n') for g, w in zip(got, answers))
    print(f'{len(pairs)} bases with a shared record, {len(samples)} journals: {differ} differ from the C++ Store, '
          f'{refused} refused as unsupported, '
          f'{answers.count(None)} crashed it')
    return differ


def main():
    sys.exit(1 if (sweep(int(sys.argv[1])) if sys.argv[1:] else named()) else 0)


if __name__ == '__main__':
    main()
