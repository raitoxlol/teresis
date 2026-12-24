#!/usr/bin/env python3
"""Damaged compacted bases where a key lists another key's record, or nothing.

The C++ Store once opened these, and one crashed it. Both engines now refuse
them. The files in damaged/ are named cases kept from an earlier search. A
forged base with a valid checksum is needed for each of them.
Needs replay, store_reference and the objects of test_base.py.

    verify_shared_record.py        the named cases
    verify_shared_record.py 0|1|2  a third of the search for damaged bases
"""
import subprocess
import sys
import tempfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from test_base import frames, journal, real
from verify_replay import blood, store

HERE = Path(__file__).resolve().parent
# Forged bases that Blood still reads differently from the C++, per third. See README.md.
KNOWN = (24, 27, 24)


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
    """The kept cases. Returns those that either engine does not refuse."""
    names = ('value_missing', 'accepted_merge', 'cpp_crash')
    files = [(HERE / 'damaged' / f'{name}.agent').read_bytes() for name in names]
    with tempfile.TemporaryDirectory(dir='.') as folder:
        answers = batched(files, folder)
    failed = []
    for name, data, cpp in zip(names, files, answers):
        got = blood(data)
        print(name, 'Blood', got.splitlines()[0], '| C++', cpp and cpp.splitlines()[0])
        if got != 'unsupported\n' or cpp != 'invalid\n':
            failed.append(name)
    return failed


def sweep(part):
    """A third of every single-byte change to the made bases."""
    with tempfile.TemporaryDirectory(dir='.') as folder:
        changes = []
        for data in real(folder):
            (seq, body), *rest = frames(data)
            for at in range(8, len(body)):
                for value in {1, 2, 3, 4, body[at] ^ 1} - {body[at]}:
                    changes.append((seq, body, rest, at, value))
        bases = [journal([(seq, body[:at] + bytes([value]) + body[at + 1:]), *rest])
                 for seq, body, rest, at, value in changes[part::3]]
        answers = batched(bases, folder)
    with ThreadPoolExecutor(3) as pool:
        got = list(pool.map(blood, bases))
    crashed = answers.count(None)
    share = sum(bool(a and shared(a)) for a in answers)
    # Blood may refuse more than the C++. Otherwise a difference is a gap, and none may be added.
    differ = sum(g not in (w, 'unsupported\n') for g, w in zip(got, answers))
    opened = sum(w not in (None, 'invalid\n') for w in answers)
    assert 0 < opened < len(bases), 'the search must hold readable and refused bases'
    print(f'{len(bases)} damaged bases, {opened} opened by the C++ Store: {crashed} crashed it, '
          f'{share} opened with a shared record, {differ} differ in Blood, {KNOWN[part]} known')
    return crashed + share + max(0, differ - KNOWN[part])


def main():
    sys.exit(1 if (sweep(int(sys.argv[1])) if sys.argv[1:] else named()) else 0)


if __name__ == '__main__':
    main()
