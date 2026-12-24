"""What a user waits for, C++ against Blood, at several journal sizes.

Usage: bench.py FOLDER [NAME=teresis-agent,search ...] [--sizes 1000,20000,100000] [--runs 9] [--cores 2]

Build agent_reference, search_reference and count.so first (see README).
FOLDER holds the generated journals between runs. Each NAME is a pair of Blood
programs; C++ is always measured. Programs take turns, and every one of them
must give the same answers. Times are min / median; minstr is millions of
user-space instructions of the whole process.

The alone load is what someone who runs only that program waits for: its journal
has a command per 5 records, so an image gets written. "first open" and "first
peak MB" are the session that finds none; the rest is the next session. For a
large size, run one --sizes and one --loads at a time.
"""
import argparse
import json
import os
import random
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

import realistic
from verify_replay import command, entry, journal
from verify_search import ask, field, floats

HERE = Path(__file__).resolve().parent


def unit(rng):
    return floats(*[rng.gauss(0, 1) for _ in range(384)])


def corpus(records, dimension):
    """Records in numbered threads, and questions about them. Under 256
    commands, so the Store saves no image and reads the whole journal."""
    rng = random.Random(1)
    writer = realistic.Writer(rng)
    writer.vocabulary = [r + s for r in realistic.ROOTS for s in realistic.SUFFIXES[:12]] + realistic.TOPICS
    writer.homes = ['chat/%d:' % i for i in range(200)]
    each = max(100, records // 200)
    bodies = []
    for c in range(records // each):
        entries = [entry(('%s%d' % (writer.homes[c % 200], i)).encode(), writer.text(),
                         vector=unit(rng) if dimension else b'') for i in range(each)]
        bodies.append(command(b'write', b'r%d' % c, entries, target=b'm' if dimension else b''))
    return journal(*bodies), [writer.query() or 'x' for _ in range(50)], rng


def prepare(folder, records):
    """The journals and requests of one size, made once."""
    made = folder / str(records)
    if (made / 'done').exists():
        return made
    made.mkdir(parents=True, exist_ok=True)
    data, queries, _ = corpus(records, 0)
    (made / 'queries.json').write_text(json.dumps(queries))
    finish(made, data, records // max(100, records // 200))
    (made / 'words.in').write_bytes(field(data) + b''.join(ask(text=q, mode=1) for q in queries))
    data, queries, rng = corpus(records, 384)
    head = field(data)
    (made / 'vector.in').write_bytes(head + b''.join(ask(vector=unit(rng), model=b'm') for _ in queries))
    (made / 'recall.in').write_bytes(head + b''.join(ask(text=q, mode=2, vector=unit(rng), model=b'm') for q in queries))
    (made / 'done').write_text('')
    return made


def prepare_alone(folder, records):
    """A journal of commands of 5 records each, and what is appended to it."""
    made = folder / f'{records}-alone'
    if (made / 'done').exists():
        return made
    made.mkdir(parents=True, exist_ok=True)
    rng = random.Random(1)
    writer = realistic.Writer(rng)
    writer.vocabulary = [r + s for r in realistic.ROOTS for s in realistic.SUFFIXES[:12]] + realistic.TOPICS
    writer.homes = ['chat/%d:' % i for i in range(200)]
    # At least 300 commands, so that a small journal gets an image too.
    size = min(5, records // 300)
    commands = records // size
    bodies = [command(b'write', b'r%d' % c, [entry(('%s%d' % (writer.homes[c % 200], c // 200 * size + i)).encode(),
                                                   writer.text()) for i in range(size)]) for c in range(commands)]
    (made / 'queries.json').write_text(json.dumps([writer.query() or 'x' for _ in range(50)]))
    finish(made, journal(*bodies), commands)
    (made / 'done').write_text('')
    return made


def finish(made, data, commands):
    """words.agent, and as delta one record another process appends to it."""
    (made / 'words.agent').write_bytes(data)
    (made / 'more.agent').write_bytes(data)
    lines = [call(1, 'memory_read', request='br', version=commands, keys=['chat/0:0']),
             call(2, 'memory_publish', request='bp', receipt=commands + 1,
                  key='bench/new', text='the deploy moved to Oslo', inputs=[])]
    subprocess.run([str(HERE / 'agent_reference'), '--db', str(made / 'more.agent'), '--session', 'writer'],
                   input=''.join(lines).encode(), capture_output=True, check=True)
    more = (made / 'more.agent').read_bytes()
    assert more.startswith(data) and len(more) > len(data)
    (made / 'delta').write_bytes(more[len(data):])
    (made / 'more.agent').unlink()
    (made / 'more.agent-index').unlink(missing_ok=True)


def call(number, name, **arguments):
    return json.dumps({'jsonrpc': '2.0', 'id': number, 'method': 'tools/call',
                       'params': {'name': name, 'arguments': arguments}}) + '\n'


def environment(folder, work):
    return {**os.environ, 'LD_PRELOAD': str(HERE / 'count.so'), 'INSTRUCTIONS': f'{work}/instructions'}


def used(work):
    """Millions of instructions and peak MB, as count.so wrote them."""
    n, peak = Path(f'{work}/instructions').read_text().split()
    return {'minstr': int(n) / 1e6, 'peak MB': int(peak) / 1024}


def serve(program, made, work, cores):
    """One server's life: open, search, suggest, another process writes, search."""
    db = Path(work) / 'j.agent'
    shutil.copy(made / 'words.agent', db)
    queries = json.loads((made / 'queries.json').read_text())
    seen, replies = {}, []
    start = time.perf_counter()
    server = subprocess.Popen(['taskset', '-c', cores, program, '--db', str(db), '--session', 'bench'],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=environment(made, work))

    def ask_server(line):
        began = time.perf_counter()
        server.stdin.write(line.encode())
        server.stdin.flush()
        replies.append(server.stdout.readline())
        return (time.perf_counter() - began) * 1000

    ask_server('{"jsonrpc":"2.0","id":0,"method":"ping"}\n')
    seen['open'] = (time.perf_counter() - start) * 1000
    seen['first find'] = ask_server(call(1, 'memory_find', query=queries[0]))
    seen['find'] = statistics.median(ask_server(call(i, 'memory_find', query=q)) for i, q in enumerate(queries, 2))
    seen['suggest'] = statistics.median(ask_server(call(90 + i, 'memory_suggest', key=f'chat/{i}:5')) for i in range(9))
    with open(db, 'ab') as out:
        out.write((made / 'delta').read_bytes())
    seen['catch up'] = ask_server(call(100, 'memory_find', query='where did the deploy move'))
    seen['find after'] = statistics.median(ask_server(call(101 + i, 'memory_find', query=q))
                                           for i, q in enumerate(queries[:9]))
    server.stdin.close()
    server.stdout.read()
    assert server.wait() == 0
    return {**seen, **used(work)}, b''.join(replies)


def alone(program, made, work, cores):
    first, _ = serve(program, made, work, cores)
    then, replies = serve(program, made, work, cores)
    image = Path(work) / 'j.agent-index'
    seen = {'first open': first['open'], 'first peak MB': first['peak MB'], **then,
            'image MB': image.stat().st_size / 1e6 if image.exists() else 0}
    return seen, replies


def reopen(program, made, work, cores):
    """To the first reply and the peak until then, over an image the same
    program left."""
    db = Path(work) / 'j.agent'
    shutil.copy(made / 'words.agent', db)
    for turn in range(2):
        start = time.perf_counter()
        server = subprocess.Popen(['taskset', '-c', cores, program, '--db', str(db), '--session', 'bench'],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=environment(made, work))
        server.stdin.write(b'{"jsonrpc":"2.0","id":0,"method":"ping"}\n')
        server.stdin.flush()
        reply = server.stdout.readline()
        seen = (time.perf_counter() - start) * 1000
        server.stdin.close()
        server.stdout.read()
        assert server.wait() == 0
    return {'reopen': seen, **used(work)}, reply


def search(program, made, work, cores, load):
    """One run of the search program over vectors: build, then 50 queries."""
    data = (made / f'{load}.in').read_bytes()
    extra = [f'{work}/journal'] if program.endswith('search_reference') else []
    done = subprocess.run(['taskset', '-c', cores, program, *extra], input=data,
                          capture_output=True, check=True, env=environment(made, work))
    words = done.stderr.split()
    seen = {'build': int(words[words.index(b'build') + 1]) / 1e6,
            'query': int(words[words.index(b'query') + 1]) / 1e6 / 50, **used(work)}
    return seen, done.stdout


def measure(what, programs, run, runs):
    times, answers = {name: [] for name in programs}, None
    for i in range(runs):
        for name in list(programs)[::1 if i % 2 else -1]:
            with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as work:
                seen, out = run(programs[name], work)
            answers = answers or out
            assert out == answers, (what, name, 'answers differ')
            times[name].append(seen)
    print(f'## {what} (load {os.getloadavg()[0]:.1f})')
    for key in times['cpp'][0]:
        row = []
        for name in programs:
            values = [s[key] for s in times[name]]
            low, mid = min(values), statistics.median(values)
            row.append(f'{name} {low:.3g}/{mid:.3g}')
        print(f'  {key:11} ' + ' | '.join(row), flush=True)


def main():
    options = argparse.ArgumentParser()
    options.add_argument('folder', type=Path)
    options.add_argument('builds', nargs='*')
    options.add_argument('--sizes', default='1000,20000,100000')
    options.add_argument('--runs', type=int, default=9)
    options.add_argument('--cores', default='2')
    options.add_argument('--loads', default='server,vector,recall')
    args = options.parse_args()
    builds = {'cpp': (str(HERE / 'agent_reference'), str(HERE / 'search_reference'))}
    for build in args.builds or [f'blood={HERE / "teresis-agent"},{HERE / "search"}']:
        name, pair = build.split('=', 1)
        builds[name] = tuple(str(Path(p).resolve()) for p in pair.split(','))
    for records in map(int, args.sizes.split(',')):
        loads = args.loads.split(',')
        made = prepare(args.folder, records) if set(loads) - {'alone', 'reopen'} else None
        for load in loads:
            if load == 'alone':
                apart = prepare_alone(args.folder, records)
                measure(f'{records} records, alone', {n: p[0] for n, p in builds.items()},
                        lambda p, work: alone(p, apart, work, args.cores), args.runs)
            elif load == 'reopen':
                apart = prepare_alone(args.folder, records)
                measure(f'{records} records, reopen', {n: p[0] for n, p in builds.items()},
                        lambda p, work: reopen(p, apart, work, args.cores), args.runs)
            elif load == 'server':
                measure(f'{records} records, server', {n: p[0] for n, p in builds.items()},
                        lambda p, work: serve(p, made, work, args.cores), args.runs)
            else:
                measure(f'{records} records, {load} with 384 dimensions, 50 queries',
                        {n: p[1] for n, p in builds.items()},
                        lambda p, work: search(p, made, work, args.cores, load), args.runs)


if __name__ == '__main__':
    main()
