"""Compare complete, durable MCP sessions on identical copies, including startup and EOF.

Run in experiments/blood after building the servers, maker and search_reference.
See SESSION_BENCHMARKS.md. Stdout is JSON Lines. Round -1 is an untimed warmup
for the summary. Explicit cache modes apply to every session, including warmup.
"""
import argparse
import ctypes
import hashlib
import itertools
import json
import mmap
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

import bench_common as B
from bench_engines import corpus
from verify_replay import command, entry, journal

CASES = ('checkpoint', 'mixed', 'first', 'reopen', 'chat-first', 'chat-reopen', 'chat-tail', 'chat-loop',
         'compact-first', 'compact-reopen')
QUERIES = ('cobalt launch', 'juniper rollout', 'saffron handoff')
PLANS = ('Preflight review is scheduled in Osaka.', 'The canary passed the initial health check.',
         'The platform team accepted the signed build.')
MISS = 'wisteria submarine'
clock = time.perf_counter_ns


def digest(path):
    if path.exists():
        value = hashlib.sha256()
        with path.open('rb') as data:
            while block := data.read(1024 * 1024):
                value.update(block)
        return value.hexdigest()


def sidecar(path):
    return path.with_name(path.name + '-index')


def stations(n, batch):
    """One target for each of the three specific queries. The rest share two common words."""
    targets = {n // 5: 'Cobalt launch uses the Osaka staging cluster.',
               n // 2: 'Juniper rollout requires a canary before production.',
               n - 1: 'Saffron handoff belongs to the platform team.'}
    writes, keys = [], []
    for i in range(n):
        body = targets.get(i, f'Station {i} finished inspection on runner {i % 31} for the monthly maintenance report.')
        keys.append(entry(f'station.{i}'.encode(), body.encode()))
        if len(keys) == batch or i + 1 == n:
            writes.append(command(b'write', f'seed-{i}'.encode(), keys))
            keys = []
    return journal(*writes)


def seed(args, folder, n, kind, fixtures):
    path = folder / (kind + '.agent')
    extra = []
    if kind == 'compact':
        if 'chat' not in fixtures:
            fixtures['chat'] = seed(args, folder, n, 'chat', fixtures)
        copy(fixtures['chat'][0], path)
        subprocess.run([args.driver, '--maintain', path, '100'], check=True)
    elif kind == 'chat':
        operations, writer, used, _ = corpus(n, 0, 20261226 + n)
        B.make_journal(args.maker, path, operations)
        for i in range(args.turns):
            extra.append(('suggest', dict(key=used[i % len(used)].decode())))
            extra.append(('find', dict(query=writer.query().strip() or 'deploy')))
    elif kind == 'station':
        path.write_bytes(stations(n, min(100, n // 500)))
    else:
        path.write_bytes(stations(n, 1000))
        subprocess.run([args.driver, '--maintain', path, 'c'], check=True)
        # The maker can save an image before checkpointing a large import.
        # Both timed servers must start with just the checkpointed journal.
        sidecar(path).unlink(missing_ok=True)
        return path, extra
    subprocess.run([args.cpp, '--db', path, '--session', 'saver'], input=b'', check=True)
    assert sidecar(path).stat().st_size > 4096
    return path, extra


def copy(source, dest):
    shutil.copyfile(source, dest)
    with dest.open('rb') as f:
        os.fsync(f.fileno())


def prepare_cache(path, cache):
    """Linux only. Check every data page of the private fixture before launch."""
    if cache == 'default':
        return
    with path.open('rb') as source:
        if cache == 'cold':
            os.posix_fadvise(source.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        else:
            while source.read(1024 * 1024):
                pass
        with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_COPY) as data:
            pages = (len(data) + mmap.PAGESIZE - 1) // mmap.PAGESIZE
            resident = (ctypes.c_ubyte * pages)()
            addr = ctypes.addressof(ctypes.c_char.from_buffer(data))
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.mincore(ctypes.c_void_p(addr), ctypes.c_size_t(len(data)), resident):
                raise OSError(ctypes.get_errno(), 'mincore failed')
            count = sum(flag & 1 for flag in resident)
            if count != (pages if cache == 'warm' else 0):
                raise RuntimeError(f'{cache} setup failed for {path}: {count}/{pages} pages resident')


def session(program, path, n, case, extra, prior=False, cache='default'):
    """Copy and fsync before the clock. Hash replies and both files after process exit."""
    chat = case.startswith(('chat', 'compact'))
    queries = ('deploy database', 'garden Tokyo', MISS) if chat else QUERIES
    if case in ('mixed', 'first', 'reopen'):
        queries = (QUERIES[0], 'monthly maintenance', MISS)
    keys = [f'station.{i}' for i in (n // 5, n // 2, n - 1)]
    if chat:
        keys = [f'chat/{i % (n // 100)}:{i // (n // 100)}' for i in (n // 5, n // 2, n - 1)]
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        db = Path(tmp) / 'j.agent'
        copy(path, db)
        prepare_cache(db, cache)
        if case.endswith('reopen') or case in ('chat-tail', 'chat-loop'):
            copy(sidecar(path), sidecar(db))
            prepare_cache(sidecar(db), cache)
        cmd = [program, '--db', db, '--session', 'previous' if prior else 'planner']
        env = dict(os.environ, HOME=tmp, PYTHONHASHSEED='17')
        replies, times, hits = [], {}, []
        seq = 0

        def rpc(method, params, reply=True):
            nonlocal seq
            seq += 1
            packet = dict(jsonrpc='2.0', method=method, params=params)
            if reply:
                packet['id'] = seq
            process.stdin.write((json.dumps(packet) + '\n').encode())
            process.stdin.flush()
            if reply:
                line = process.stdout.readline()
                replies.append(line)
                answer = json.loads(line)
                assert answer['id'] == seq and not answer['result'].get('isError'), (packet, answer)
                return answer['result']

        def call(name, **arguments):
            before = clock()
            answer = rpc('tools/call', dict(name='memory_' + name, arguments=arguments))
            times.setdefault(name, []).append((clock() - before) / 1e6)
            return answer['structuredContent']

        start = clock()
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env) as process:
            rpc('initialize', dict(protocolVersion='2025-03-26', capabilities={},
                                   clientInfo=dict(name='local-bench', version='1')))
            rpc('notifications/initialized', {}, False)
            assert rpc('tools/list', {})['tools']
            times['start'] = (clock() - start) / 1e6
            begin = clock()
            prefix = 'previous-' if prior else 'planner-'
            for i, query in enumerate(queries):
                version = call('sync')['version']
                hits.append(call('find', query=query)['keys'])
                read = call('read', version=version, request=f'{prefix}read-{i}', keys=[keys[i], 'plan'])
                source = read['records'][0]
                assert source['id'] and source['key'] == keys[i]
                call('publish', receipt=read['receipt'], request=f'{prefix}write-{i}', key='plan',
                     text=PLANS[i], inputs=[source['id']])
            check = call('read', version=call('sync')['version'], request=prefix + 'check', keys=['plan'])
            if case == 'chat-loop':
                for name, arguments in extra:
                    call(name, **arguments)
            stop = clock()
            times['work'] = (stop - begin) / 1e6
            process.stdin.close()
            status = process.wait()
            ended = clock()
            assert status == 0 and process.stdout.read() == b''
        times['shutdown'] = (ended - stop) / 1e6
        times['total'] = (ended - start) / 1e6
        assert check['records'][0]['text'] == PLANS[-1]
        if case == 'checkpoint':
            assert all(k in result for k, result in zip(keys, hits)), hits
        else:
            assert hits[0] and hits[1] and not hits[2], hits
            assert chat or keys[0] in hits[0]
        if prior:
            assert digest(sidecar(db)) == digest(sidecar(path))
            copy(db, path)
        assert sidecar(db).exists() == (case not in ('checkpoint', 'mixed') or n >= 16384)
        return times, (hashlib.sha256(b''.join(replies)).hexdigest(), digest(db), digest(sidecar(db)))


def compare(args, folder, n):
    programs = dict(cpp=args.cpp)
    if args.blood:
        programs['blood'] = args.blood
    programs['candidate'] = args.candidate
    orders = list(itertools.permutations(programs))
    fixtures = {}
    for case in args.cases:
        kind = case.split('-')[0] if '-' in case else 'batch' if case in ('checkpoint', 'mixed') else 'station'
        if kind not in fixtures:
            fixtures[kind] = seed(args, folder, n, kind, fixtures)
        path, extra = fixtures[kind]
        if case == 'chat-tail':
            tail = folder / 'tail.agent'
            copy(path, tail)
            copy(sidecar(path), sidecar(tail))
            path = tail
            session(args.cpp, path, n, case, extra, prior=True)
        inputs = (digest(path), None if case.endswith('first') else digest(sidecar(path)))
        expected, totals = None, {name: [] for name in programs}
        for i in range(-1, args.rounds):
            for name in orders[i % len(orders)]:
                times, result = session(programs[name], path, n, case, extra, cache=args.cache)
                if expected is None:
                    expected = result
                assert result == expected, (n, case, i, name, result, expected)
                if i >= 0:
                    totals[name].append(times['total'])
                print(json.dumps(dict(n=n, case=case, calls=sum(len(v) for v in times.values() if isinstance(v, list)),
                                      round=i, engine=name, ms=times, cache=args.cache,
                                      inputs=inputs, outputs=result)), flush=True)
        summary = ' '.join(f'{name}={statistics.median(values):.3f}/{statistics.pstdev(values):.3f}'
                           for name, values in totals.items())
        wins = sum(t < ref for t, ref in zip(totals['candidate'], totals['cpp']))
        print(f'{n} {args.cache} {case} median/SD ms {summary} wins vs C++ {wins}/{args.rounds}',
              file=sys.stderr, flush=True)


def main():
    if not __debug__:
        raise SystemExit('Run without -O so every comparison runs')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cpp', type=Path)
    parser.add_argument('blood', type=Path, nargs='?', help='Optional earlier Blood build with matching index policy')
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--driver', type=Path, default=Path('search_reference'))
    parser.add_argument('--maker', type=Path, default=Path('maker'))
    parser.add_argument('--sizes', type=int, nargs='+', default=[1000, 10000, 100000])
    parser.add_argument('--cases', choices=CASES, nargs='+', default=CASES)
    parser.add_argument('--rounds', type=int, default=18)
    parser.add_argument('--cache', choices=('default', 'cold', 'warm'), default='default',
                        help='Linux data page cache for the copied journal and index (default leaves it alone)')
    parser.add_argument('--turns', type=int, default=30, help='Additional suggest/find pairs in chat-loop')
    args = parser.parse_args()
    if args.cache != 'default' and sys.platform != 'linux':
        parser.error('Explicit page cache control requires Linux')
    if args.rounds < 1 or args.turns < 1 or min(args.sizes) < 1000 or max(args.sizes) > 250000:
        parser.error('Use positive rounds and turns and 1000 to 250000 keys')
    for name in ('cpp', 'blood', 'candidate', 'driver', 'maker'):
        if getattr(args, name):
            setattr(args, name, getattr(args, name).resolve())
    for n in args.sizes:
        with tempfile.TemporaryDirectory(dir=B.scratch()) as folder:
            print(f'{n} scratch={folder} load={os.getloadavg()}', file=sys.stderr, flush=True)
            compare(args, Path(folder), n)


if __name__ == '__main__':
    main()
