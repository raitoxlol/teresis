"""Compare replay with the real C++ Store on synthetic journals.

Usage: verify_replay.py [SEED COUNT]
"""
import random
import struct
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from test_groups import field, frame, number

MAGIC = b'TRAG0001'


def entry(key, text=b'', erase=0, inputs=(), vector=b''):
    return (field(key) + field(text) + number(erase) + number(len(inputs)) +
            b''.join(map(number, inputs)) + number(len(vector) // 4) + vector)


def command(op, request, entries=(), agent=b'', expected=0, branch=b'main', target=b''):
    return (b''.join(map(field, (op, request, branch, agent, target))) +
            number(expected) + number(len(entries)) + b''.join(entries))


def journal(*bodies):
    return MAGIC + b''.join(frame(i, b) for i, b in enumerate(bodies, 1))


def group(*bodies):
    return b'GRUP0001' + number(len(bodies)) + b''.join(map(field, bodies))


def grouped(rng, bodies):
    """The same commands, some sharing a frame. A group uses one revision each."""
    data, at = MAGIC, 0
    while at < len(bodies):
        n = rng.randrange(2, 5) if rng.random() < .2 else 1
        part = bodies[at:at + n]
        data += frame(at + 1, part[0] if n == 1 else group(*part))
        at += len(part)
    return data


def blood(data):
    return subprocess.run(['./replay'], input=data, capture_output=True, check=True).stdout.decode()


def store(samples, folder):
    paths = []
    for i, data in enumerate(samples):
        path = Path(folder) / f'j{i}'
        path.write_bytes(data)
        paths.append(str(path))
    out = subprocess.run(['./store_reference', *paths], capture_output=True, check=True).stdout.decode()
    answers = out.split('end\n')
    assert len(answers) == len(samples) + 1 and not answers[-1]
    return answers[:-1]


def sample(rng, text=None, rate=.06):
    """Mostly valid histories. The engine, not this script, decides which hold."""
    keys = [b'a', b'b', b'ab', b'\xff', 'é'.encode(), b'k' * 40]
    built = {}  # The inputs of each record.
    high, bodies = 0, []
    model, dimension = rng.choice([b'', b'm']), rng.randrange(1, 4)

    def vector():
        if rng.random() > .3:
            return b''
        n = dimension + 1 if rng.random() < .01 else dimension
        values = [rng.choice([0.0, 1.0, -2.5]) for _ in range(n - 1)] + [rng.choice([1.0, -1e-45, 3e38])]
        if rng.random() < .01:
            values[0] = rng.choice([float('nan'), float('inf')])
        return struct.pack('<%df' % n, *values)

    class Branch:
        def __init__(self, parent=None, head=0):
            self.parent, self.head, self.merged = parent, head, False
            self.now = dict(parent.now) if parent else {}  # Visible record ID by key.
            self.raw = dict(parent.raw) if parent else {}  # The same, removed or not.
            self.forked = dict(self.raw)
            self.edited, self.agents = set(), {}

    branches = {b'main': Branch()}
    text = text or (lambda: rng.randbytes(rng.randrange(1, 30)))

    def retired(now, chosen):
        gone = {now[k] for k in chosen if k in now}
        # IDs only build on older IDs, so one pass in order reaches any depth.
        for record, inputs in built.items():
            if gone & set(inputs):
                gone.add(record)
        return gone

    for seq in range(1, rng.randrange(2, 16)):
        fault = rng.choice(FAULTS) if rng.random() < rate else ''
        open_ = [n for n, x in branches.items() if not x.merged]
        on = rng.choice(open_)
        branch = branches[on]
        if rng.random() < .2:
            children = [n for n, x in branches.items() if x.parent and not x.merged and not x.parent.merged]
            fitting = [n for n in children
                       if all(branches[n].parent.raw.get(k, 0) == branches[n].forked.get(k, 0) and
                              (not branches[n].raw[k] or k in branches[n].now) for k in branches[n].edited)]
            if children and rng.random() < .6:
                op = b'merge'
                target = rng.choice(fitting if fitting and rng.random() < .9 else children)
                if rng.random() < .97:
                    on = next(n for n, x in branches.items() if x is branches[target].parent)
            else:
                op = b'fork'
                target = rng.choice([b'side', b'a', b'\xfe', 'é'.encode()]) + b'%d' % seq
                if fault == 'op':
                    target = rng.choice(list(branches))
            branch = branches[on]
            bodies.append(command(op, b'r%d' % seq, branch=on, target=target))
            if op == b'fork':
                branches.setdefault(target, Branch(branch, seq))  # A refused fork changes nothing.
                continue
            child = branches[target]
            for k in [k for k, i in branch.now.items() if i in retired(branch.now, child.edited)]:
                del branch.now[k]
            for k in child.edited:
                branch.raw[k] = child.raw[k]
                branch.now.pop(k, None)
                if child.raw[k]:
                    branch.now[k] = child.raw[k]
            branch.edited |= child.edited
            child.merged, branch.head = True, seq
            continue
        agents, now, head = branch.agents, branch.now, branch.head
        agent = rng.choice([b'one', b'two'])
        receipt, seen = agents.get(agent, (0, {}))
        stale = any(now.get(k, 0) != v for k, v in seen.items())
        op = rng.choice([b'write', b'observe', b'publish', b'work', b'ack'])
        if op == b'ack' and not stale and rng.random() < .97:
            op = b'observe'
        if op == b'work' and (stale or not now) and rng.random() < .97:
            op = b'write'
        if op == b'publish' and (not seen or stale) and rng.random() < .97:
            op = b'write'
        if op == b'observe' and stale and rng.random() < .97:
            agent = b'fresh%d' % seq
            receipt, seen = 0, {}
        pool = sorted(seen) if op == b'publish' and seen else keys
        chosen = rng.sample(pool, rng.randrange(1, min(3, len(pool)) + 1))
        if fault == 'unread':
            chosen = [b'never read']
        if fault == 'twice':
            chosen.append(chosen[0])
        if op == b'work' and now and fault not in ('unread', 'twice'):
            chosen = rng.sample(sorted(now), rng.randrange(1, min(3, len(now)) + 1))
        uses = []
        if op == b'ack':
            entries, expected = [], max(head, receipt)
        elif op in (b'observe', b'work'):
            entries = [entry(k) for k in chosen]
            expected = max(head, receipt)
        else:
            gone = retired(now, chosen)
            usable = [i for k, i in now.items() if i not in gone and (op == b'write' or k in seen)]
            entries = []
            for k in chosen:
                if rng.random() < .15:
                    entries.append(entry(k, erase=1))
                    uses.append(None)
                    continue
                inputs = rng.choices(usable, k=rng.randrange(1, 3)) if usable and rng.random() < .6 else []
                entries.append(entry(k, text(), inputs=inputs, vector=vector()))
                uses.append(inputs)
            expected = receipt if op == b'publish' else 0
        if fault == 'expected':
            expected += rng.choice([1, 2**64 - 1]) if expected else 1
        if fault == 'entry' and entries:
            entries[0] = rng.choice([entry(b'', b'x'), entry(b'a\0', b'x'), entry(b'k' * 4097, b'x'),
                                     entry(b'k' * 4096, b'x'), entry(b'a'), entry(b'a', b'x', 1), entry(b'a', b'x', 2),
                                     entry(b'a', erase=1, inputs=[1])])
        if fault == 'input' and entries:
            # Zero, future, retired, replaced by this command, or not seen.
            bad = rng.choice([0, high + 1, 2**32 - 1, rng.randrange(1, high + 1) if high else 1])
            entries[0] = entry(chosen[0], b'x', inputs=[bad])
        if fault == 'none':
            entries = [] if entries else [entry(b'a')]
        request = b'r%d' % (rng.randrange(seq) if fault == 'request' else seq)
        body = command(rng.choice([b'', b'put', b'writes']) if fault == 'op' else op, request, entries,
                       b'' if op == b'write' and fault != 'agent' or op != b'write' and fault == 'agent' else agent,
                       expected % 2**64, rng.choice([b'nope', *branches]) if fault == 'branch' else on,
                       (b'other' if rng.random() < .01 else model) if op in (b'write', b'publish') else b'')
        if fault == 'cut':
            body = body[:rng.randrange(len(body))]
        if fault == 'extra':
            body += b'\0'
        if fault == 'flip':
            body = bytearray(body)
            body[rng.randrange(len(body))] ^= 1 << rng.randrange(8)
            body = bytes(body)
        bodies.append(body)
        if op == b'ack':
            agents[agent] = (seq, {k: now.get(k, 0) for k in seen})
            continue
        if op in (b'observe', b'work'):
            agents[agent] = (seq, seen | {k: now.get(k, 0) for k in chosen})
            branch.head = seq if op == b'work' else head
            continue
        branch.head = seq
        gone = retired(now, chosen)
        for k in [k for k, i in now.items() if i in gone]:
            del now[k]
        published = {}
        for k, inputs in zip(chosen, uses):
            published[k] = 0
            branch.raw[k] = 0
            branch.edited.add(k)
            if inputs is not None:
                high += 1
                now[k] = published[k] = branch.raw[k] = high
                built[high] = inputs
        if op == b'publish':
            agents[agent] = (seq, seen | published)
    data = grouped(rng, bodies)
    return data[:rng.randrange(8, len(data) + 1)] if rng.random() < .15 else data


FAULTS = ['unread', 'twice', 'expected', 'entry', 'none', 'request', 'op', 'agent', 'branch', 'cut', 'extra', 'flip', 'input']


def compare(seed, count):
    rng, seen = random.Random(seed), Counter()
    with tempfile.TemporaryDirectory(dir='.') as folder:
        for start in range(0, count, 500):
            samples = [sample(rng) for _ in range(min(500, count - start))]
            for data, want in zip(samples, store(samples, folder)):
                got = blood(data)
                # A flipped bit can name a feature replay does not support.
                if got == 'unsupported\n':
                    seen['unsupported'] += 1
                    continue
                assert got == want, (data, got, want)
                seen['invalid' if got == 'invalid\n' else 'values' if got.count('\n') > 1 else 'no values'] += 1
            for path in Path(folder).iterdir():
                path.unlink()
    assert seen['unsupported'] <= count // 50 and min(seen['invalid'], seen['values']) > count // 20, seen
    return seen


def main():
    write = command(b'write', b'r1', [entry(b'a', b'one'), entry(b'b', b'two')])
    replaced = journal(write, command(b'write', b'r2', [entry(b'a', b'new')]),
                       command(b'write', b'r3', [entry(b'b', erase=1)]))
    watch = command(b'observe', b'r2', [entry(b'a')], b'me', 1)
    stale = journal(write, watch, command(b'write', b'r3', [entry(b'a', b'x')]),
                    command(b'publish', b'r4', [entry(b'a', b'y')], b'me', 2))
    known = [(MAGIC, 'revision 0 tail 0\n'),
             (b'', 'invalid\n'),
             (replaced, 'revision 3 tail 0\n61 6e6577 3 2\n'),
             (stale, 'invalid\n'),
             (journal(write, write), 'invalid\n'),
             (journal(write, watch, command(b'publish', b'r3', [entry(b'a', b'y')], b'me', 1)), 'invalid\n'),
             (journal(write, watch, command(b'publish', b'r3', [entry(b'a', b'y')], b'me', 2)),
              'revision 3 tail 0\n61 79 3 3\n62 74776f 2 1\n'),
             (journal(command(b'write', b'r1', [entry(b'k' * 4096, b'x')])),
              'revision 1 tail 0\n' + '6b' * 4096 + ' 78 1 1\n'),
             (journal(command(b'write', b'r1', [entry(b'k' * 4097, b'x')])), 'invalid\n')]
    def put(request, key, *inputs, text=b'x'):
        return command(b'write', request, [entry(key, text, inputs=inputs)])

    # a <- b <- c <- d, with d also built straight from a.
    chain = [put(b'1', b'a'), put(b'2', b'b', 1), put(b'3', b'c', 2), put(b'4', b'd', 3, 1), put(b'5', b'other')]
    erase = command(b'write', b'6', [entry(b'a', erase=1)])
    look = command(b'observe', b'7', [entry(b'c')], b'me', 5)
    change = put(b'8', b'a', text=b'new')
    post = lambda expected, *inputs, key=b'c': command(
        b'publish', b'9', [entry(key, b'y', inputs=inputs)], b'me', expected)
    known += [
        (journal(*chain), 'revision 5 tail 0\n61 78 1 1\n62 78 2 2\n63 78 3 3\n64 78 4 4\n6f74686572 78 5 5\n'),
        (journal(*chain, change), 'revision 6 tail 0\n61 6e6577 6 6\n6f74686572 78 5 5\n'),
        (journal(*chain, erase), 'revision 6 tail 0\n6f74686572 78 5 5\n'),
        (journal(group(*chain[:2]), group(*chain[2:])) , None),
        (journal(*chain, look, change, post(7)), 'invalid\n'),
        (journal(*chain, look, post(6)), 'revision 7 tail 0\n61 78 1 1\n62 78 2 2\n63 79 6 7\n6f74686572 78 5 5\n'),
        (journal(*chain, look, post(6, 1)), 'invalid\n'),  # Not seen.
        (journal(*chain, look, post(6, 3)), 'invalid\n'),  # Retired by itself.
        (journal(*chain, put(b'6', b'e', 2), put(b'7', b'b'), put(b'8', b'f', 2)), 'invalid\n'),  # Removed.
        (journal(*chain, put(b'6', b'a', 1)), 'invalid\n'),  # Replaces its input.
        (journal(*chain, put(b'6', b'e', 6)), 'invalid\n'),
        (journal(*chain, command(b'write', b'6', [entry(b'e', erase=1, inputs=[1])])), 'invalid\n'),
        (journal(*chain, put(b'6', b'e', 0)), 'invalid\n'),
        (journal(group(write, write)), 'invalid\n'),
        (journal(group(group(write))), 'invalid\n'),
        (journal(group()), 'invalid\n'),
    ]
    # The group split must not change the answer of the same commands.
    at = next(i for i, (_, want) in enumerate(known) if want is None)
    split = frame(1, group(*chain[:2])) + frame(3, group(*chain[2:]))
    known[at] = (MAGIC + split, known[at - 3][1])
    def ask(op, request, expected, *keys, agent=b'me'):
        return command(op, request, [entry(k) for k in keys], agent, expected)

    both = [write, ask(b'observe', b'2', 1, b'a', b'b')]
    moved = [*both, put(b'3', b'a')]
    worked = [*both, ask(b'work', b'3', 2, b'a', b'b')]
    after = 'revision %d tail 0\n61 78 3 3\n62 74776f 2 1\n'
    same = 'revision %d tail 0\n61 6f6e65 1 1\n62 74776f 2 1\n'
    known += [
        (journal(*worked), same % 3),
        # work moved the head, so the old one no longer reads.
        (journal(*worked, ask(b'observe', b'4', 3, b'a', agent=b'you')), same % 4),
        (journal(*worked, ask(b'observe', b'4', 1, b'a', agent=b'you')), 'invalid\n'),
        (journal(*worked, ask(b'work', b'3', 3, b'a')), 'invalid\n'),
        (journal(*both, ask(b'work', b'3', 1, b'a')), 'invalid\n'),
        (journal(*both, ask(b'work', b'3', 2, b'a', b'a')), 'invalid\n'),
        (journal(*both, ask(b'work', b'3', 2, b'none')), 'invalid\n'),
        (journal(*both, ask(b'work', b'3', 2)), 'invalid\n'),
        (journal(*both, command(b'work', b'3', [entry(b'a', b'x')], b'me', 2)), 'invalid\n'),
        (journal(*moved, ask(b'work', b'4', 3, b'a')), 'invalid\n'),
        (journal(*moved, ask(b'ack', b'4', 3)), after % 4),
        (journal(*moved, ask(b'ack', b'4', 3), command(b'publish', b'5', [entry(b'b', b'y')], b'me', 4)),
         'revision 5 tail 0\n61 78 3 3\n62 79 4 5\n'),
        (journal(*moved, ask(b'ack', b'4', 2)), 'invalid\n'),
        (journal(*moved, ask(b'ack', b'4', 3, b'a')), 'invalid\n'),
        (journal(*moved, ask(b'ack', b'4', 3), ask(b'ack', b'5', 4)), 'invalid\n'),
        (journal(*both, ask(b'ack', b'3', 2)), 'invalid\n'),
    ]
    def fork(request, target=b'side', on=b'main'):
        return command(b'fork', request, branch=on, target=target)

    def merge(request, target=b'side', on=b'main'):
        return command(b'merge', request, branch=on, target=target)

    def on(branch, request, key, *inputs, text=b'y', erase=0):
        return command(b'write', request, [entry(key, b'' if erase else text, erase, inputs)], branch=branch)

    one = '61 6f6e65 1 1\n'
    two = '62 74776f 2 1\n'
    split = [write, fork(b'f'), on(b'side', b's', b'a')]
    side = 'branch 73696465\n'
    known += [
        (journal(write, fork(b'f')), 'revision 2 tail 0\n' + one + two + side + one + two),
        (journal(*split), 'revision 3 tail 0\n' + one + two + side + '61 79 3 3\n' + two),
        (journal(*split, merge(b'm')), 'revision 4 tail 0\n61 79 3 4\n' + two + side + '61 79 3 3\n' + two),
        (journal(*split, put(b'w', b'b'), merge(b'm')),
         'revision 5 tail 0\n61 79 3 5\n62 78 4 4\n' + side + '61 79 3 3\n' + two),
        (journal(*split, put(b'w', b'a'), merge(b'm')), 'invalid\n'),  # Both changed.
        (journal(*split, on(b'side', b't', b'b', 1), merge(b'm')), 'invalid\n'),  # Stale input.
        (journal(*split, on(b'side', b't', b'n', 2), put(b'w', b'b'), merge(b'm')), 'invalid\n'),  # Lost input.
        (journal(*split, merge(b'm'), merge(b'n')), 'invalid\n'),
        (journal(*split, merge(b'm'), on(b'side', b't', b'a')), 'invalid\n'),
        (journal(*split, merge(b'm'), fork(b'g', b'x', b'side')), 'invalid\n'),
        (journal(*split, fork(b'g')), 'invalid\n'),
        (journal(*split, fork(b'g', b'main')), 'invalid\n'),
        (journal(write, merge(b'm', b'main')), 'invalid\n'),
        (journal(write, merge(b'm')), 'invalid\n'),
        (journal(write, on(b'side', b's', b'a')), 'invalid\n'),
        (journal(*split, fork(b'g', b'x', b'side'), merge(b'm', b'x')), 'invalid\n'),  # Not its child.
        (journal(write, command(b'fork', b'f', [entry(b'a')], target=b'side')), 'invalid\n'),
        (journal(write, command(b'fork', b'f', agent=b'me', target=b'side')), 'invalid\n'),
        (journal(write, command(b'fork', b'f', expected=1, target=b'side')), 'invalid\n'),
        (journal(write, command(b'fork', b'f')), 'invalid\n'),
        # Inherited, then replaced on main: the child keeps the old value and its date.
        (journal(write, fork(b'f'), put(b'w', b'a')),
         'revision 3 tail 0\n61 78 3 3\n' + two + side + one + two),
    ]
    vector = b'\0\0\x80\x3f'
    def floats(*values):
        return struct.pack('<%df' % len(values), *values)

    def vec(request, key, *values, target=b'm', op=b'write', on=b'main', raw=None):
        data = floats(*values) if raw is None else raw
        return command(op, request, [entry(key, b'x', vector=data)], branch=on, target=target)

    c = vec(b'v', b'c', 1, 0)
    three = 'revision %d tail 0\n' + one + two + '63 78 3 2\n'
    nan, inf = float('nan'), float('inf')
    known += [
        (journal(write, c), three % 2),
        (journal(write, vec(b'v', b'c', 0, -1e-45, target=b'')), three % 2),
        (journal(write, command(b'write', b'v', [entry(b'c', b'x')], target=b'model')), three % 2),
        (journal(write, c, vec(b'u', b'd', 0, 2)), 'revision 3 tail 0\n' + one + two + '63 78 3 2\n64 78 4 3\n'),
        (journal(write, c, vec(b'u', b'd', 1)), 'invalid\n'),
        (journal(write, c, vec(b'u', b'd', 1, 0, target=b'n')), 'invalid\n'),
        (journal(write, c, vec(b'u', b'd', 1, 0, target=b'')), 'invalid\n'),
        # The dimension outlives its record and holds on every branch.
        (journal(write, c, on(b'main', b'e', b'c', erase=1), vec(b'u', b'd', 1)), 'invalid\n'),
        (journal(write, fork(b'f'), vec(b'v', b'c', 1, on=b'side'), vec(b'u', b'd', 1, 0)), 'invalid\n'),
        (journal(write, command(b'write', b'v', [entry(b'c', b'x', vector=floats(1)),
                                                 entry(b'd', b'x', vector=floats(1, 2))])), 'invalid\n'),
        (journal(write, vec(b'v', b'c', 0, -0.0)), 'invalid\n'),
        (journal(write, vec(b'v', b'c', 1, nan)), 'invalid\n'),
        (journal(write, vec(b'v', b'c', -inf)), 'invalid\n'),
        (journal(write, command(b'write', b'v', [entry(b'a', erase=1, vector=floats(1))])), 'invalid\n'),
        (journal(write, command(b'observe', b'v', [entry(b'a', vector=floats(1))], b'me', 1)), 'invalid\n'),
        (journal(write, command(b'observe', b'v', [entry(b'a')], b'me', 1, target=b'm')), 'invalid\n'),
        (journal(write, command(b'fork', b'f', target=b'side'), command(b'write', b'v', [entry(b'c', b'x')], target=b'x\0')),
         'invalid\n'),
    ]
    unsupported = []
    with tempfile.TemporaryDirectory(dir='.') as folder:
        real = Path(folder) / 'real'
        subprocess.run(['./store_reference', '--make', str(real)], check=True)
        known.append((real.read_bytes(), 'revision 4 tail 0\n61 7468726565 3 3\n6e6577 666f7572 4 3\n'))
        for (data, want), engine in zip(known, store([d for d, _ in known], folder)):
            # The Store initializes an empty file. Replay has no file to write.
            assert blood(data) == want and (engine == want or not data), (data, blood(data), engine)
    with tempfile.TemporaryDirectory(dir='.') as folder:
        for i, (data, engine) in enumerate(zip(unsupported, store(unsupported, folder))):
            assert blood(data) == 'unsupported\n' and (i == 0) <= (engine == 'invalid\n'), (i, blood(data), engine)
    print(len(known), 'known and', len(unsupported), 'unsupported journals passed')
    seed, count = map(int, sys.argv[1:] or (1, 2000))
    print(count, 'random journals match the C++ Store', dict(compare(seed, count)))


if __name__ == '__main__':
    main()
