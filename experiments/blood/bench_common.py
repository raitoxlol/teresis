"""What bench_engines.py and bench_lme.py share: compiling the C++ side the way
the release does, writing journals through the real C++ Store, and the machine's
state."""
import hashlib
import os
import struct
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
# scripts/package_agent_program.py on Linux.
FLAGS = ['-std=c++20', '-O3', '-pthread', '-static-libstdc++', '-static-libgcc', '-s']
ENGINE = ['native/agent/store.cpp', 'native/agent/model.cpp', 'native/engine.cpp']


def scratch():
    """A folder on the big disk for builds and journals. Never /tmp."""
    out = Path(os.environ.get('TMPDIR') or Path.home() / '.cache' / 'trail-tmp') / 'blood-bench'
    if str(out.resolve()).startswith('/tmp/'):
        raise SystemExit('TMPDIR is under /tmp. Set it to ~/.cache/trail-tmp')
    out.mkdir(parents=True, exist_ok=True)
    return out


def compile_cpp(folder):
    """The C++ server, the search driver and the journal maker, all with the release flags."""
    folder.mkdir(parents=True, exist_ok=True)
    env_cxx = os.environ.get('CXX', 'c++')
    objects = []
    for source in ENGINE + ['native/agent/main.cpp']:
        made = folder / (Path(source).stem + '.o')
        subprocess.run([env_cxx, *FLAGS, '-c', source, '-o', str(made)], cwd=ROOT, check=True)
        objects.append(str(made))
    engine, main = objects[:-1], objects[-1]
    for name, extra in (('agent_cpp', [main]), ('search_cpp', [str(HERE / 'search_reference.cpp')]),
                        ('maker', [str(HERE / 'bench_maker.cpp')])):
        subprocess.run([env_cxx, *FLAGS, *extra, *engine, '-o', str(folder / name)], cwd=ROOT, check=True)


def build_blood(folder):
    """One at a time: parallel Blood builds fail."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, entry in (('agent_blood', 'inspect.server_main'), ('search_blood', 'inspect.search_main')):
        subprocess.run(['blood', 'build', '--release', entry, '-o', str(folder / name)], cwd=HERE, check=True)


def u64(n):
    return struct.pack('<Q', n)


def field(data):
    return u64(len(data)) + data


def write_op(entries, model=b''):
    """entries: (key, text, vector bytes)."""
    return b'W' + field(model) + u64(len(entries)) + b''.join(field(k) + field(t) + field(v) for k, t, v in entries)


def work_op(session, keys):
    return b'K' + field(session) + u64(len(keys)) + b''.join(map(field, keys))


def make_journal(maker, path, operations):
    """Write `path` with the real Store. It is built in memory-backed /dev/shm,
    where each commit's fsync is free, then copied."""
    shm = Path(f'/dev/shm/blood-bench-{os.getpid()}')
    shm.mkdir(exist_ok=True)
    made = shm / 'j.agent'
    try:
        subprocess.run([str(maker), str(made)], input=b''.join(operations), check=True)
        path.write_bytes(made.read_bytes())
    finally:
        for extra in shm.iterdir():
            extra.unlink()
        shm.rmdir()


def git_head():
    def run(*args):
        return subprocess.run(['git', *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = run('status', '--porcelain', '--untracked-files=no')
    return run('rev-parse', '--short', 'HEAD') + (' (with uncommitted changes)' if dirty else '')


def signature(paths, *settings):
    """Names a run, so saved parts are only reused by the same programs and settings."""
    out = hashlib.sha256(repr(settings).encode())
    for path in paths:
        out.update(Path(path).read_bytes())
    return out.hexdigest()


def load():
    return os.getloadavg()[0]
