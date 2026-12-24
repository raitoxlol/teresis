#!/usr/bin/env python3
"""Time the C++ teresis-agent against the Blood one over MCP stdin.

    python3 bench_engines.py --build                  # compile both sides from this tree
    python3 bench_engines.py CPP BLOOD [--quick]      # CPP and BLOOD are agent programs

Finished journals are saved beside --out as .partial.json. The same command
again, after a stop, skips them.

Every timed reply is compared byte for byte between the programs. Exit codes:
0 done, 1 replies differ or a program failed, 3 slower than --baseline.

The vector search and recall cases have no MCP path without --models, so they
run through the stdin search drivers (--search-cpp, --search-blood) and are
reported apart. See BENCHMARKS.md.
"""
import argparse
import ctypes
import json
import math
import os
import random
import shutil
import signal
import statistics
import struct
import subprocess
import sys
import time
from pathlib import Path

import bench_common as B
from realistic import ROOTS, SUFFIXES, TOPICS, Writer
from verify_search import ask

UNSUPPORTED = 'not supported by this program'
SECRET = 'my password is Zq9#vLm2xTr7q'  # Made up. Both programs must refuse it.
DIMENSION = 384
NPROC = os.cpu_count()


class Failure(Exception):
    pass


# ---------------------------------------------------------------- measuring

def cpu_ms(pid):
    """CPU time of all threads of a live process, finished ones included."""
    return time.clock_gettime(((~pid) << 3) | 2) * 1000


def peak_kb(pid):
    for line in open(f'/proc/{pid}/status'):
        if line.startswith('VmHWM'):
            return int(line.split()[1])
    return 0


class Instructions:
    """User-space instructions of a process through perf_event_open(2), for
    machines without the `perf` tool. None where the kernel refuses."""

    def __init__(self, pid, on_exec=False):
        attr = bytearray(128)
        bits = 1 << 1 | 1 << 5 | 1 << 6  # inherit, exclude_kernel, exclude_hv
        if on_exec:
            bits |= 1 << 0 | 1 << 12  # disabled, enable_on_exec
        struct.pack_into('<IIQ', attr, 0, 0, 128, 1)  # hardware, size, instructions
        struct.pack_into('<Q', attr, 40, bits)
        buf = (ctypes.c_char * 128).from_buffer(attr)
        self.fd = ctypes.CDLL(None, use_errno=True).syscall(298, buf, pid, -1, -1, 0)

    def read(self):
        return struct.unpack('<Q', os.read(self.fd, 8))[0] if self.fd >= 0 else None

    def close(self):
        if self.fd >= 0:
            os.close(self.fd)


def request(number, tool, **arguments):
    return (json.dumps({'jsonrpc': '2.0', 'id': number, 'method': 'tools/call',
                        'params': {'name': tool, 'arguments': arguments}}) + '\n').encode()


class Server:
    def __init__(self, program, journal, session='bench', count=False):
        command = [program, '--db', str(journal), '--session', session]
        self.counter = None
        if count:  # Stop before exec, so the counter sees the whole program.
            command = ['/bin/sh', '-c', 'kill -STOP $$; exec "$0" "$@"', *command]
        self.started = time.perf_counter()
        self.p = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if count:
            os.waitpid(self.p.pid, os.WUNTRACED)
            self.counter = Instructions(self.p.pid, on_exec=True)
            os.kill(self.p.pid, signal.SIGCONT)

    def ask(self, line):
        try:
            self.p.stdin.write(line)
            self.p.stdin.flush()
        except BrokenPipeError:
            pass
        reply = self.p.stdout.readline()
        if not reply.endswith(b'\n'):
            raise Failure(f'{self.p.args[0]} gave no reply: {self.p.stderr.read().decode(errors="replace")[:500]}')
        return reply

    def close(self):
        if self.counter:
            self.counter.close()
        self.p.stdin.close()
        errors = self.p.stderr.read()
        self.p.stdout.close()
        self.p.stderr.close()
        if self.p.wait():
            raise Failure(f'{self.p.args} exited {self.p.returncode}: {errors.decode(errors="replace")[:500]}')


def data_of(reply):
    return json.loads(reply)['result'].get('structuredContent')


def same(replies, what):
    """{arm: reply bytes} must all be equal."""
    first_arm, first = next(iter(replies.items()))
    for arm, reply in replies.items():
        if reply != first:
            at = next((i for i, (a, b) in enumerate(zip(first, reply)) if a != b), min(len(first), len(reply)))
            raise Failure(f'REPLIES DIFFER in {what}, at byte {at}\n  {first_arm}: {first[max(0, at - 80):at + 80]!r}'
                          f'\n  {arm}: {reply[max(0, at - 80):at + 80]!r}')


def percentile(values, q):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1)]


def summary(walls, cpus=None, peaks=None, instructions=None):
    out = {'n': len(walls), 'median': statistics.median(walls), 'p95': percentile(walls, .95), 'min': min(walls)}
    if cpus:
        out['cpu'] = statistics.median(cpus)
    if peaks:
        out['peak_kb'] = max(peaks)
    if instructions and None not in instructions:
        out['instructions'] = statistics.median(instructions)
    return out


class Results:
    def __init__(self):
        self.rows = []

    def add(self, table, journal, case, arms, load_before, note=''):
        load_after = B.load()
        busy = max(load_before, load_after) > NPROC / 2
        spread = any(isinstance(a, dict) and a['p95'] > 1.5 * a['median'] for a in arms.values())
        noisy = ', '.join(x for x, on in (('load', busy), ('spread', spread)) if on)
        self.rows.append({'table': table, 'journal': journal, 'case': case, 'arms': arms, 'note': note,
                          'load': [round(load_before, 1), round(load_after, 1)], 'noisy': noisy})
        shown = '  '.join(f'{k}={v["median"]:.3f}ms' if isinstance(v, dict) else f'{k}: {v}' for k, v in arms.items())
        print(f'  {table} {journal:16} {case:44} {shown}  load {load_before:.1f}>{load_after:.1f}'
              f'{" NOISY(" + noisy + ")" if noisy else ""}', flush=True)


def wait_quiet(limit=2.5, seconds=240):
    end = time.time() + seconds
    while B.load() > limit and time.time() < end:
        time.sleep(5)


def ordering(arms, i):
    """A B C then C B A."""
    return list(arms) if i % 2 == 0 else list(arms)[::-1]


# ---------------------------------------------------------------- journals

def corpus(records, dimension, seed):
    """Operations for the maker: `records` distinct keys in threads, four to a
    write, a tenth of them written again, then work commands for suggest."""
    rng = random.Random(seed)
    writer = Writer(rng)
    writer.vocabulary = [r + s for r in ROOTS for s in SUFFIXES[:12]] + TOPICS
    threads = max(1, records // 100)
    pool = struct.pack('<65536f', *[rng.gauss(0, 1) for _ in range(65536)]) if dimension else b''

    def vector():
        if not dimension:
            return b''
        at = 4 * rng.randrange(65536 - dimension)
        return pool[at:at + 4 * dimension]

    keys = [b'chat/%d:%d' % (i % threads, i // threads) for i in range(records)]
    entries = [(k, writer.text(), vector()) for k in keys]
    entries += [(keys[i], writer.text(), vector()) for i in sorted(rng.sample(range(records), records // 10))]
    model = b'bench' if dimension else b''
    operations = [B.write_op(entries[i:i + 4], model) for i in range(0, len(entries), 4)]
    groups = [rng.sample(keys, rng.randrange(2, 6)) for _ in range(max(10, records // 200))]
    used = []
    for _ in range(max(20, records // 100)):
        group = rng.choice(groups)
        chosen = rng.sample(group, rng.randrange(2, len(group) + 1))
        used += chosen
        operations.append(B.work_op(b'bench', chosen))
    return operations, writer, used, vector


class Journal:
    """One file shape. Each engine gets its own copy in its own folder, so an
    index image there is one it wrote itself. ro/ holds a hard link to the
    original in a folder nothing can write to, so no image ever exists there."""

    def __init__(self, folder, name):
        self.name = name
        master, self.ro = folder / name / 'master', folder / name / 'ro'
        self.own = {e: folder / name / e / 'j.agent' for e in ('cpp', 'blood')}
        for part in (master, self.ro, *(p.parent for p in self.own.values())):
            part.mkdir(parents=True)
        self.path, self.alias = master / 'j.agent', self.ro / 'j.agent'

    def seal(self):
        for path in self.own.values():
            shutil.copy(self.path, path)
        os.link(self.path, self.alias)
        self.ro.chmod(0o500)

    def image(self, engine):
        return self.own[engine].with_name('j.agent-index')

    def facts(self):
        images = {e: self.image(e).read_bytes() if self.image(e).exists() else None for e in self.own}
        return {'name': self.name, 'bytes': self.path.stat().st_size,
                'images': {e: len(x) if x is not None else 0 for e, x in images.items()},
                'same_image': images['cpp'] == images['blood']}


def make_journals(args, work, size, dimension):
    operations, writer, used, vector = corpus(size, dimension, size + dimension)
    tag = f'{size // 1000}k' + ('-vec' if dimension else '')
    plain, compacted = Journal(work, tag), Journal(work, tag + '-compacted')
    B.make_journal(args.maker, plain.path, operations)
    shutil.copy(plain.path, compacted.path)
    subprocess.run([args.cpp, 'compact', '--db', str(compacted.path), '--keep-revisions', '100'],
                   check=True, capture_output=True)
    for j in (plain, compacted):
        j.seal()
    return [plain, compacted], writer, used, vector


# ---------------------------------------------------------------- MCP cases

def arms_of(args, journal):
    return {'cpp': (args.cpp, journal.own['cpp']), 'blood': (args.blood, journal.own['blood']),
            'cpp-noindex': (args.cpp, journal.alias), 'blood-noindex': (args.blood, journal.alias)}


def open_case(args, results, journal, case, line, fresh=False):
    """fresh: the engine finds no image beside its journal, and may write one."""
    arms = arms_of(args, journal)
    if fresh:
        arms = {a: arms[a] for a in ('cpp', 'blood')}

    def forget(arm):
        if fresh:
            journal.image(arm).unlink(missing_ok=True)

    for arm, (program, path) in arms.items():  # Warm the file cache; each writes its own image.
        forget(arm)
        server = Server(program, path)
        server.ask(line)
        server.close()
    walls, cpus, peaks, counts = ({a: [] for a in arms} for _ in range(4))
    before = B.load()
    wanted, i = args.samples, 0
    while i < wanted:
        replies = {}
        for arm in ordering(arms, i):
            forget(arm)
            server = Server(*arms[arm])
            replies[arm] = server.ask(line)
            walls[arm].append((time.perf_counter() - server.started) * 1000)
            cpus[arm].append(cpu_ms(server.p.pid))
            peaks[arm].append(peak_kb(server.p.pid))
            server.close()
        same(replies, f'{case} on {journal.name}')
        if i == 0 and max(walls[a][0] for a in arms) > 500:
            wanted = args.long_samples  # Not a short case.
        i += 1
    for i in range(args.counted):
        for arm in ordering(arms, i):
            forget(arm)
            server = Server(*arms[arm], count=True)
            server.ask(line)
            counts[arm].append(server.counter.read())
            server.close()
    results.add('mcp', journal.name, case,
                {a: summary(walls[a], cpus[a], peaks[a], counts[a]) for a in arms}, before)


def warm_case(args, results, journal, case, lines, expect_error=False):
    arms = arms_of(args, journal)
    servers = {a: Server(*arms[a]) for a in arms}
    for i, line in enumerate(lines):  # Check every reply before timing any.
        replies = {a: servers[a].ask(line) for a in ordering(arms, i)}
        same(replies, f'{case} on {journal.name}, query {i}')
        if (b'"isError": true' in replies['cpp']) != expect_error:
            raise Failure(f'{case} on {journal.name}: unexpected reply {replies["cpp"][:300]!r}')
    walls, cpus, counts = ({a: [] for a in arms} for _ in range(3))
    before = B.load()
    for i, line in enumerate(lines):
        replies = {}
        for arm in ordering(arms, i):
            server = servers[arm]
            cpu = cpu_ms(server.p.pid)
            start = time.perf_counter()
            replies[arm] = server.ask(line)
            walls[arm].append((time.perf_counter() - start) * 1000)
            cpus[arm].append(cpu_ms(server.p.pid) - cpu)
        same(replies, f'{case} on {journal.name}, query {i}')
    peaks = {a: [peak_kb(servers[a].p.pid)] for a in arms}
    if args.counted:
        counters = {a: Instructions(servers[a].p.pid) for a in arms}
        for i, line in enumerate(lines[:10]):
            for arm in ordering(arms, i):
                start = counters[arm].read()
                servers[arm].ask(line)
                end = counters[arm].read()
                counts[arm].append(None if start is None else end - start)
        for counter in counters.values():
            counter.close()
    for server in servers.values():
        server.close()
    results.add('mcp', journal.name, case,
                {a: summary(walls[a], cpus[a], peaks[a], counts[a]) for a in arms}, before)


# ---------------------------------------------------------------- cases that write

class Publisher:
    """memory_read then memory_publish, as an agent saves a memory."""

    def __init__(self, server):
        self.server, self.number = server, 0

    def version(self):
        return data_of(self.server.ask(request(0, 'memory_sync')))['version']

    def publish(self, text):
        """Returns (seconds of the publish, both replies), or None if unsupported."""
        self.number += 1
        n, version = self.number, self.version()
        read = self.server.ask(request(2 * n, 'memory_read', request=f'read-{n}', version=version, keys=[f'bench/{n}']))
        if b'not supported' in read:
            return None
        receipt = data_of(read)['receipt']
        line = request(2 * n + 1, 'memory_publish', request=f'publish-{n}', receipt=receipt, key=f'bench/{n}',
                       text=text, inputs=[])
        start = time.perf_counter()
        reply = self.server.ask(line)
        elapsed = time.perf_counter() - start
        if b'"isError": false' not in reply:
            raise Failure(f'publish was refused: {reply[:300]!r}')
        return elapsed, read + reply


def copies(work, journal, names):
    """A private copy of the journal for each name."""
    out = {}
    for name in names:
        folder = work / 'copy' / name
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        out[name] = folder / 'j.agent'
        shutil.copy(journal.path, out[name])
    return out


def write_cases(args, results, work, journal):
    programs = {'cpp': args.cpp, 'blood': args.blood}
    paths = copies(work, journal, programs)
    servers = {a: Server(programs[a], paths[a]) for a in programs}
    publishers = {a: Publisher(servers[a]) for a in programs}
    probe = {a: publishers[a].publish('probe of the write path') for a in programs}
    able = [a for a in programs if probe[a]]
    if 'cpp' not in able:
        raise Failure('the C++ program cannot write')
    if len(able) == 2:
        same({a: probe[a][1] for a in able}, f'first publish on {journal.name}')
    note = 'each engine on its own copy, with only the image it wrote'

    before, walls, cpus = B.load(), {a: [] for a in able}, {a: [] for a in able}
    for i in range(args.samples):
        replies = {}
        for arm in ordering(able, i):
            cpu = cpu_ms(servers[arm].p.pid)
            elapsed, replies[arm] = publishers[arm].publish(f'saved note {i} about the release port and the database')
            walls[arm].append(elapsed * 1000)
            cpus[arm].append(cpu_ms(servers[arm].p.pid) - cpu)  # Includes the sync and read before it.
        same(replies, f'publish {i} on {journal.name}')
    peaks = {a: [peak_kb(servers[a].p.pid)] for a in programs}
    results.add('mcp', journal.name, 'write (memory_publish)',
                {a: summary(walls[a], cpus[a], peaks[a]) if a in able else UNSUPPORTED for a in programs}, before, note)
    if len(able) == 2 and paths['cpp'].read_bytes() != paths['blood'].read_bytes():
        raise Failure(f'the journals differ after the same writes on {journal.name}')

    before, walls = B.load(), {a: [] for a in able}
    for i in range(args.samples):
        replies = {}
        for arm in ordering(able, i):
            line = request(90000 + i, 'memory_publish', request=f'stale-{i}', receipt=1, key='bench/1',
                           text='too late', inputs=[])
            start = time.perf_counter()
            replies[arm] = servers[arm].ask(line)
            walls[arm].append((time.perf_counter() - start) * 1000)
            if b'"isError": true' not in replies[arm]:
                raise Failure(f'a stale publish was accepted: {replies[arm][:300]!r}')
        same(replies, f'stale publish {i} on {journal.name}')
    results.add('mcp', journal.name, 'refusal of a stale write',
                {a: summary(walls[a]) if a in able else UNSUPPORTED for a in programs}, before)
    for server in servers.values():
        server.close()


def catch_up_case(args, results, work, journal, case, writer_of):
    """Another process saves a memory; the measured one must find it. writer_of
    names the writing program for each measured arm."""
    programs = {'cpp': args.cpp, 'blood': args.blood}
    paths = copies(work, journal, programs)
    readers = {a: Server(programs[a], paths[a]) for a in programs}
    for reader in readers.values():  # Open, and write its own image, before the writer exists.
        reader.ask(request(0, 'memory_sync'))
    writers = {a: Server(writer_of[a], paths[a], session='writer') for a in programs}
    publishers = {a: Publisher(writers[a]) for a in programs}
    able = [a for a in programs if publishers[a].publish('probe of the write path')]
    before, walls, cpus = B.load(), {a: [] for a in able}, {a: [] for a in able}
    wanted, i = args.samples, 0
    while i < wanted:
        replies = {}
        for arm in ordering(able, i):
            publishers[arm].publish(f'catchword{i} moved the printer to the kitchen')
            line = request(i, 'memory_find', query=f'catchword{i} printer')
            cpu = cpu_ms(readers[arm].p.pid)
            start = time.perf_counter()
            replies[arm] = readers[arm].ask(line)
            walls[arm].append((time.perf_counter() - start) * 1000)
            cpus[arm].append(cpu_ms(readers[arm].p.pid) - cpu)
            if f'bench/{publishers[arm].number}'.encode() not in replies[arm]:
                raise Failure(f'{arm} did not see the new memory: {replies[arm][:300]!r}')
        same(replies, f'{case} {i} on {journal.name}')
        if i == 0 and able and max(walls[a][0] for a in able) > 500:
            wanted = args.long_samples
        i += 1
    peaks = {a: [peak_kb(readers[a].p.pid)] for a in able}
    results.add('mcp', journal.name, case,
                {a: summary(walls[a], cpus[a], peaks[a]) if a in able else UNSUPPORTED for a in programs}, before)
    for server in [*readers.values(), *writers.values()]:
        server.close()


# ---------------------------------------------------------------- engine only

def run_driver(command, stdin, work):
    """One run of a search driver: its answers and its own index-build and query
    times. Its memory, CPU time and instructions are not reported: the two
    drivers take their input differently, so those would not compare engines."""
    out, err = work / 'driver.out', work / 'driver.err'
    with open(stdin, 'rb') as i, open(out, 'wb') as o, open(err, 'wb') as e:
        status = subprocess.run(command, stdin=i, stdout=o, stderr=e).returncode
    if status:
        raise Failure(f'{command} exited {status}: {err.read_bytes()[:500]!r}')
    words = err.read_bytes().split()
    return out.read_bytes(), int(words[1]) / 1e6, int(words[3]) / 1e6


def engine_cases(args, results, work, journal, writer, vector):
    data = journal.path.read_bytes()
    target = work / 'driver.agent'
    target.write_bytes(b'')
    sealed = work / 'sealed'  # The C++ driver writes the journal here and can add no index.
    sealed.mkdir(exist_ok=True)
    sealed.chmod(0o700)
    (sealed / 'j.agent').write_bytes(b'')
    sealed.chmod(0o500)
    commands = {'cpp-noindex': [args.search_cpp, str(sealed / 'j.agent')], 'blood': [args.search_blood]}
    texts = []
    while len(texts) < args.engine_queries:
        t = writer.query()
        if t.strip():
            texts.append(t)
    vectors = [vector() for _ in texts]
    for case, mode, words, semantic in (('vector search', 0, False, True), ('words + vector search', 1, True, True),
                                        ('recall', 2, True, True)):
        stdin = work / 'driver.in'
        stdin.write_bytes(B.field(data) + b''.join(
            ask(b'main', t if words else '', 10, 0, v if semantic else b'', b'bench', mode)
            for t, v in zip(texts, vectors)))
        for command in commands.values():
            run_driver(command, stdin, work)
        builds, queries = ({a: [] for a in commands} for _ in range(2))
        before = B.load()
        wanted, i = args.samples, 0
        while i < wanted:
            replies = {}
            for arm in ordering(commands, i):
                replies[arm], build, query = run_driver(commands[arm], stdin, work)
                builds[arm].append(build)
                queries[arm].append(query / len(texts))
            same(replies, f'{case} on {journal.name}')
            lines = replies['blood'].split(b'\n')
            if len(lines) != len(texts) + 1 or any(x.startswith((b'refused', b'invalid')) for x in lines):
                raise Failure(f'{case} on {journal.name}: the drivers refused: {lines[:2]}')
            if i == 0 and max(builds[a][0] for a in commands) > 400:
                wanted = args.long_samples
            i += 1
        results.add('engine', journal.name, f'{case}: per query',
                    {a: summary(queries[a]) for a in commands}, before,
                    f'{len(texts)} queries a run')
        results.add('engine', journal.name, f'{case}: open and index',
                    {a: summary(builds[a]) for a in commands}, before)
    sealed.chmod(0o700)


# ---------------------------------------------------------------- report

def cell(a):
    if not isinstance(a, dict):
        return a
    return f'{a["median"]:.3g} / {a["p95"]:.3g} / {a["min"]:.3g}'


def ratio(arms, base, key='median', top='blood'):
    a, b = arms.get(top), arms.get(base)
    if not isinstance(a, dict) or not isinstance(b, dict) or not b.get(key):
        return '—'
    return f'{a[key] / b[key]:.2f}×'


def markdown(report):
    for r in report['rows']:  # An earlier version of this script recorded driver memory and CPU.
        if r['table'] == 'engine':
            r['arms'] = {a: {k: v for k, v in x.items() if k not in ('cpu', 'peak_kb', 'instructions')}
                         for a, x in r['arms'].items()}
    out = [f'Commit {report["commit"]}. {report["mode"]} mode, {report["date"]}, {report["seconds"]:.0f} s. '
           f'Load at start {report["load"][0]:.1f}, at end {report["load"][1]:.1f} on {NPROC} threads.', '']
    names = {'cpp': 'C++', 'blood': 'Blood', 'cpp-noindex': 'C++ no image', 'blood-noindex': 'Blood no image'}
    for table, arms, pairs, title in (
            ('mcp', ('blood', 'cpp', 'blood-noindex', 'cpp-noindex'),
             (('blood', 'cpp'), ('blood-noindex', 'cpp-noindex')), 'Over MCP stdin'),
            ('engine', ('blood', 'cpp-noindex'), (('blood', 'cpp-noindex'),),
             'Engine only, through the stdin search drivers')):
        rows = [r for r in report['rows'] if r['table'] == table]
        if not rows:
            continue
        heads = ' | '.join(names[a] for a in arms) + ' | ' + ' | '.join(f'{names[a]} ÷ {names[b]}' for a, b in pairs)
        out += [f'### {title}: wall time, ms (median / p95 / min)', '',
                f'| journal | case | n | {heads} | noisy |',
                '|---|---|---:|' + '---:|' * (len(arms) + len(pairs)) + '---|']
        for r in rows:
            n = next((a['n'] for a in r['arms'].values() if isinstance(a, dict)), 0)
            out.append(f'| {r["journal"]} | {r["case"]} | {n} | ' + ' | '.join(cell(r['arms'].get(a, '—')) for a in arms)
                       + ' | ' + ' | '.join(ratio(r['arms'], b, top=a) for a, b in pairs)
                       + f' | {(r["noisy"] or "no") if n else "—"} |')
        out.append('')
        for key, head, scale in (('cpu', 'CPU time, ms (median)', 1), ('peak_kb', 'Peak resident memory, MB', 1 / 1024),
                                 ('instructions', 'User-space instructions, millions (median)', 1e-6)):
            having = [r for r in rows if any(isinstance(a, dict) and key in a for a in r['arms'].values())]
            if not having:
                continue
            out += [f'### {title}: {head}', '', f'| journal | case | {heads} |',
                    '|---|---|' + '---:|' * (len(arms) + len(pairs))]
            for r in having:
                values = [r['arms'].get(a) for a in arms]
                out.append(f'| {r["journal"]} | {r["case"]} | '
                           + ' | '.join(f'{v[key] * scale:.3g}' if isinstance(v, dict) and key in v else '—'
                                        for v in values)
                           + ' | ' + ' | '.join(ratio(r['arms'], b, key, a) for a, b in pairs) + ' |')
            out.append('')
    if report.get('parts'):
        out += ['### Load for each part', '', '| part | before | after | worst | attempts |', '|---|---:|---:|---:|---:|']
        out += [f'| {p["name"]} | {p["load"][0]} | {p["load"][1]} | {p["worst"]} | {p["attempts"]} |'
                for p in report['parts']]
        out.append('')
    out += ['### Journals and programs', '', '| journal | bytes | C++ image bytes | Blood image bytes | images identical |',
            '|---|---:|---:|---:|---|']
    for j in report['journals']:
        image = j.get('images')
        out.append(f'| {j["name"]} | {j["bytes"]:,} | ' + (f'{image["cpp"]:,} | {image["blood"]:,} | '
                   f'{("yes" if j["same_image"] else "no") if image["cpp"] else "none written"} |' if image
                   else '— | — | — |'))
    out += ['', '| program | bytes as built | bytes stripped |', '|---|---:|---:|']
    out += [f'| {p["name"]} | {p["bytes"]:,} | {p["stripped"]:,} |' for p in report['programs']]
    return '\n'.join(out) + '\n'


def slower(report, baseline, limit=1.3):
    """Cases where Blood lost ground against C++ since the baseline run. Minima,
    and a ratio within one run, so a busier machine does not count."""
    def ratios(rep):
        out = {}
        for r in rep['rows']:
            a = r['arms'].get('blood-noindex') or r['arms'].get('blood')
            b = r['arms'].get('cpp-noindex') or r['arms'].get('cpp')
            if isinstance(a, dict) and isinstance(b, dict):
                out[r['table'], r['journal'], r['case']] = (a['min'] / b['min'], a['min'])
        return out

    old, new = ratios(baseline), ratios(report)
    return [(k, old[k][0], new[k][0]) for k in new
            if k in old and new[k][0] > limit * old[k][0] and new[k][1] - old[k][1] > .3]


def stripped_size(path, work):
    out = work / 'stripped'
    done = subprocess.run(['strip', '-o', str(out), path], capture_output=True)
    return out.stat().st_size if not done.returncode else Path(path).stat().st_size


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('cpp', nargs='?')
    ap.add_argument('blood', nargs='?')
    ap.add_argument('--build', action='store_true', help='compile both sides into the scratch bin folder')
    for name in ('search-cpp', 'search-blood', 'maker'):
        ap.add_argument('--' + name, help='default: the one --build made')
    ap.add_argument('--quick', action='store_true', help='about a minute: 1k and 20k, fewer samples, vectors at 1k only')
    ap.add_argument('--sizes', help='comma-separated record counts')
    ap.add_argument('--samples', type=int)
    ap.add_argument('--no-engine', action='store_true', help='skip the vector search and recall drivers')
    ap.add_argument('--no-write', action='store_true', help='skip the write and catch-up cases')
    ap.add_argument('--out', help='JSON results (a .md file is written beside it)')
    ap.add_argument('--baseline', help='JSON of an earlier run to compare with')
    args = ap.parse_args()

    scratch = B.scratch()
    bin_ = scratch / 'bin'
    if args.build:
        B.compile_cpp(bin_)
        B.build_blood(bin_)
        print(f'built in {bin_}')
        if not args.cpp:
            return 0
    if not args.blood:
        ap.error('give the C++ and the Blood program, or --build')
    args.cpp, args.blood = (str(Path(p).resolve()) for p in (args.cpp, args.blood))
    args.maker = args.maker or str(bin_ / 'maker')
    args.search_cpp = args.search_cpp or str(bin_ / 'search_cpp')
    args.search_blood = args.search_blood or str(bin_ / 'search_blood')
    sizes = [int(s) for s in args.sizes.split(',')] if args.sizes else [1000, 20000] if args.quick \
        else [1000, 20000, 100000]
    args.samples = args.samples or (8 if args.quick else 30)
    args.long_samples = min(args.samples, 3 if args.quick else 15)
    args.counted = 1 if args.quick else 3
    args.engine_queries = 20
    queries = 30 if args.quick else 60
    probe = Instructions(os.getpid())
    if probe.fd < 0:
        print('instruction counts are not allowed here')
        args.counted = 0
    probe.close()

    out = Path(args.out) if args.out else scratch / 'engines.json'
    partial = out.with_suffix('.partial.json')  # Rewritten after each finished journal.
    run = B.signature([args.cpp, args.blood, args.maker, args.search_cpp, args.search_blood], sizes, args.samples,
                      args.quick, args.no_engine, args.no_write, os.environ.get('PLANT'),
                      sorted(os.sched_getaffinity(0)))
    saved = json.loads(partial.read_text()) if partial.exists() else {}
    if saved.get('run') != run:
        saved = {'run': run, 'rows': [], 'journals': [], 'parts': [], 'seconds': 0}
    elif saved['journals']:
        print('resuming, done: ' + ', '.join(j['name'] for j in saved['journals']))
    work = scratch / f'run-{os.getpid()}'
    work.mkdir()
    results, journals, load = Results(), saved['journals'], B.load()
    results.rows = saved['rows']
    start = time.time() - saved['seconds']
    finished = {j['name'] for j in journals}

    def part(name, work_of):
        """Run one part; if load passed 4 during it, run it once more."""
        for attempt in (1, 2):
            if not args.quick:
                wait_quiet()
            mark, before = len(results.rows), B.load()
            work_of()
            after = B.load()
            worst = max([before, after] + [x for r in results.rows[mark:] for x in r['load']])
            if args.quick or worst <= 4 or attempt == 2:
                break
            print(f'  load reached {worst:.1f} in {name}: running it again')
            del results.rows[mark:]
        saved['parts'].append({'name': name, 'load': [round(before, 1), round(after, 1)], 'worst': round(worst, 1),
                               'attempts': attempt})

    def keep():
        saved.update(rows=results.rows, journals=journals, seconds=time.time() - start)
        partial.with_suffix('.new').write_text(json.dumps(saved))
        partial.with_suffix('.new').replace(partial)

    try:
        for size in sizes:
            tag = f'{size // 1000}k'
            vectors = not args.no_engine and not (args.quick and size > 1000)
            made, writer, used, _ = ([], None, None, None) if {tag, tag + '-compacted'} <= finished \
                else make_journals(args, work, size, 0)
            rng = random.Random(size)
            for journal in made:
                if journal.name in finished:
                    continue
                def mcp(journal=journal):
                    rng = random.Random(size)
                    texts = []
                    probe = Server(args.cpp, journal.alias)
                    while len(texts) < queries:
                        t = writer.query()
                        if t.strip() and len(t) <= 4000 and b'"isError": false' in probe.ask(request(1, 'memory_find', query=t)):
                            texts.append(t)
                    probe.close()
                    finds = [request(i, 'memory_find', query=t) for i, t in enumerate(texts)]
                    suggests = [request(i, 'memory_suggest', key=rng.choice(used).decode()) for i in range(queries)]
                    open_case(args, results, journal, 'first open, no image (may write one)',
                              request(1, 'memory_sync'), fresh=True)
                    open_case(args, results, journal, 'open to first reply (memory_sync)', request(1, 'memory_sync'))
                    open_case(args, results, journal, 'open to first word search', finds[0])
                    warm_case(args, results, journal, 'word search', finds)
                    warm_case(args, results, journal, 'suggest', suggests)
                    warm_case(args, results, journal, 'refusal of a secret',
                              [request(i, 'memory_find', query=f'{SECRET} {i}') for i in range(queries)], expect_error=True)
                    if not args.no_write:
                        write_cases(args, results, work, journal)
                        catch_up_case(args, results, work, journal, 'catch up after a C++ process writes',
                                      {'cpp': args.cpp, 'blood': args.cpp})
                        catch_up_case(args, results, work, journal, 'catch up, same program writes and reads',
                                      {'cpp': args.cpp, 'blood': args.blood})

                part(journal.name, mcp)
                journals.append(journal.facts())
                keep()
            if vectors and not {tag + '-vec', tag + '-vec-compacted'} <= finished:
                made, writer, _, vector = make_journals(args, work, size, DIMENSION)
                for journal in made:
                    if journal.name in finished:
                        continue
                    part(journal.name, lambda: engine_cases(args, results, work, journal, writer, vector))
                    journals.append({**journal.facts(), 'images': None})
                    keep()
            for folder in work.glob(f'{size // 1000}k*'):  # Keep the disk use to one size.
                (folder / 'ro').chmod(0o700)
                shutil.rmtree(folder)
        programs = [{'name': n, 'path': p, 'bytes': Path(p).stat().st_size, 'stripped': stripped_size(p, work)}
                    for n, p in (('C++ agent', args.cpp), ('Blood agent', args.blood))]
    except Failure as failure:
        print(f'\nFAILED: {failure}', file=sys.stderr)
        return 1
    finally:
        for folder in work.glob('**/*'):
            if folder.is_dir():
                folder.chmod(0o700)
        shutil.rmtree(work, ignore_errors=True)

    report = {'commit': B.git_head(), 'mode': 'quick' if args.quick else 'full', 'date': time.strftime('%Y-%m-%d %H:%M'),
              'seconds': time.time() - start, 'load': [load, B.load()], 'argv': sys.argv[1:], 'rows': results.rows,
              'journals': journals, 'programs': programs, 'parts': saved['parts'],
              'cpus': sorted(os.sched_getaffinity(0))}
    out.write_text(json.dumps(report, indent=1))
    out.with_suffix('.md').write_text(markdown(report))
    partial.unlink(missing_ok=True)
    print(f'\nwrote {out} and {out.with_suffix(".md")} in {report["seconds"]:.0f} s')
    if args.baseline:
        worse = slower(report, json.loads(Path(args.baseline).read_text()))
        for key, was, now in worse:
            print(f'SLOWER: {" / ".join(key)}: Blood ÷ C++ was {was:.2f}, now {now:.2f}')
        if worse:
            return 3
        print('no case is slower than the baseline')
    return 0


if __name__ == '__main__':
    sys.exit(main())
