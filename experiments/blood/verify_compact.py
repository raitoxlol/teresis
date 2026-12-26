"""Exercise Blood compaction on disposable journals against the C++ Store.

Run from experiments/blood after building the programs listed in README.md.
"""
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path

from test_base import real
from verify_replay import MAGIC, command, entry, journal, sample, store
from verify_suggest import corpus


def compact(program, path, keep, **env):
    return subprocess.run([program, 'compact', '--db', path, '--keep-revisions', str(keep)],
                          env={**os.environ, **env}, timeout=30, capture_output=True)


def compare(root, data, count):
    ref, actual = root / 'ref.agent', root / 'blood.agent'
    for path in ref, actual:
        path.write_bytes(data)
        Path(str(path) + '-index').unlink(missing_ok=True)
    want = compact('./agent_reference', ref, count)
    got = compact('./teresis-agent', actual, count)
    assert (want.returncode, want.stdout) == (got.returncode, got.stdout), (want, got)
    if want.returncode:
        assert actual.read_bytes() == data
        return False
    # Map iteration order may differ. Reopen both files in the C++ engine.
    a, b = store([ref.read_bytes(), actual.read_bytes()], root)
    assert a == b and a != 'invalid\n', (count, a, b)
    if actual.read_bytes().startswith(b'TRAG0002'):
        assert compact('./agent_reference', actual, count + 10).stdout == want.stdout
    return True


def failures(root, data):
    path = root / 'journal.agent'
    path.write_bytes(data)
    cache = root / 'journal.agent-index'
    cache.write_bytes(b'stale')
    env = {'DYLD_INSERT_LIBRARIES' if sys.platform == 'darwin' else 'LD_PRELOAD':
           str(Path('write_shim.so').resolve())}
    log = root / 'calls'
    assert compact('./teresis-agent', path, 1, **env, SHIM_LOG=str(log)).returncode == 0
    after = path.read_bytes()
    assert after != data and not cache.exists()
    disturbed = 0
    for call in log.read_text().splitlines():
        at, name, *_ = call.split()
        if name not in ('pwrite', 'fsync', 'pread', 'flock'):
            continue
        for action in ('fail', 'kill', 'after'):
            path.write_bytes(data)
            cache.write_bytes(b'stale')
            result = compact('./teresis-agent', path, 1, **env, SHIM_AT=at, SHIM_DO=action)
            assert result.returncode != 0, (call, action)
            assert path.read_bytes() in (data, after), (call, action)
            if path.read_bytes() == after:
                assert not cache.exists()
            disturbed += 1
    assert disturbed >= 18
    # Compaction must never replace the target of an alias or damage another link.
    path.write_bytes(data)
    for method in (os.link, os.symlink):
        alias = root / 'alias.agent'
        method(path, alias)
        assert compact('./teresis-agent', alias, 1).returncode != 0
        assert path.read_bytes() == alias.read_bytes() == data
        alias.unlink()
    return disturbed


def main():
    rng = random.Random(32519)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        passed = refused = 0
        for data in real(root):
            for count in (1, 3, 100):
                assert compare(root, data, count)
                passed += 1
        for _ in range(50):
            data = corpus(rng, 60)[0].data
            assert compare(root, data, rng.choice([1, 5, 100]))
            passed += 1
        for _ in range(200):
            if compare(root, sample(rng), rng.choice([1, 2, 8, 100])):
                passed += 1
            else:
                refused += 1
        original = journal(*(command(b'write', str(i).encode(), [entry(b'k', str(i).encode())])
                             for i in range(25)))
        disturbed = failures(root, original)
        assert compare(root, MAGIC, 1)
        assert compare(root, b'', 1)
        assert compare(root, MAGIC + b'partial', 1)
        assert compare(root, original + b'partial', 3)
        print(passed, 'matched,', refused, 'refused,', disturbed, 'interrupted or failed calls')


if __name__ == '__main__':
    main()
