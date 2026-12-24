"""The server with its files changed under it, beside the C++ one, reply by reply.

The Blood server maps the journal, so a file that shrinks, moves or grows while
it is open must be refused or followed, never read past its end.
Run after verify_server's programs are built. Every value here is made up.
--plant builds the server with one bug at a time, which this must catch.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from verify_server import HERE, PROGRAMS, call, line_of, save, serving


class Server:
    def __init__(self, side, folder):
        self.child = subprocess.Popen([PROGRAMS[side], *serving()], cwd=folder,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def ask(self, message):
        self.child.stdin.write(line_of(message) + b'\n')
        self.child.stdin.flush()
        return self.child.stdout.readline()

    def close(self):
        self.child.stdin.close()
        self.child.stdout.close()
        return self.child.wait(timeout=60)


def other(folder, *messages):
    """A C++ server that comes and goes."""
    stdin = b''.join(line_of(m) + b'\n' for m in messages)
    subprocess.run([PROGRAMS['cpp'], *serving('two')], input=stdin, cwd=folder, capture_output=True, check=True,
                   timeout=600)


# The keys each session reads before it may publish them.
KEYS = ['region', 'deploy', 'after']
LATER = [f'later{i}' for i in range(19)] + ['later']
FIRST = [call(1, 'memory_read', request='r1', version=0, keys=KEYS), save(2, 'region', 'Oslo ' * 700, 1),
         save(3, 'deploy', 'Ship to Oslo', 2), call(4, 'memory_find', query='ship Oslo')]
# Publish receipts follow the journal: read at 1, then 2 and 3.
AFTER = [call(90, 'memory_find', query='ship Oslo'), call(91, 'memory_sync'),
         save(92, 'after', 'written after', 3), call(93, 'memory_find', query='written newest'),
         call(94, 'memory_sync')]


# Words the image holds.
SEARCHES = [call(80, 'memory_find', query='seeded harbour 3'), call(81, 'memory_find', query='fact 299'),
            call(82, 'memory_sync'), call(83, 'memory_suggest', key='seed3')]


def appended(folder):
    # Past any page the first mapping covered. The read is revision 4.
    other(folder, call(1, 'memory_read', request='r2', version=3, keys=LATER),
          *(save(10 + i, key, f'the newest fact {i} ' * 200, 4 + i) for i, key in enumerate(LATER)))


SEEDED = [f'seed{i}' for i in range(15)]


def seeded(folder):
    """Enough commands that the next open leaves an image, which it then does."""
    saves, receipt = [], 1
    for i in range(300):
        saves.append(save(10 + i, SEEDED[i % 15], f'seeded fact {i} about harbour {i % 7}', receipt))
        receipt = i + 2
    other(folder, call(1, 'memory_read', request='s1', version=0, keys=SEEDED), *saves)
    other(folder)
    assert (folder / 'j.agent-index').stat().st_size > 4096


def index_replaced(folder):
    (folder / 'junk').write_bytes(b'\x07' * 9000)
    os.replace(folder / 'junk', folder / 'j.agent-index')


def index_removed(folder):
    (folder / 'j.agent-index').unlink()


def replaced(folder):
    path = folder / 'j.agent'
    shutil.copy(path, folder / 'copy')
    os.replace(folder / 'copy', path)


def removed(folder):
    (folder / 'j.agent').unlink()


def shrunk(folder):
    os.truncate(folder / 'j.agent', 8)


def torn(folder):
    with open(folder / 'j.agent', 'ab') as out:
        out.write(b'\x07' * 9000)


# A bug in one file: text there and what replaces its first occurrence.
BUGS = {
    'a shorter file is taken as unchanged': ('writer.blood', 'if size == memory.log.end { return "" }',
                                             'if size <= memory.log.end { return "" }'),
    'appends by others are not mapped': ('write.blood', '        remap(mut j, size)?\n', ''),
    'the frame is not mapped before apply': ('write.blood', '        remap(mut j, to)?\n', ''),
}


def plant():
    for bug, (name, old, new) in BUGS.items():
        with tempfile.TemporaryDirectory() as top:
            for source in HERE.glob('*.blood'):
                if source.is_file():
                    shutil.copy(source, top)
            path = Path(top) / name
            text = path.read_text()
            assert old in text, bug
            path.write_text(text.replace(old, new, 1))
            subprocess.run(['blood', 'build', '--release', 'inspect.server_main', '-o', 'teresis-agent'], cwd=top,
                           capture_output=True, check=True)
            done = subprocess.run([sys.executable, __file__], capture_output=True, timeout=600,
                                  env=dict(os.environ, TERESIS_BLOOD=top + '/teresis-agent'))
            why = done.stderr.decode(errors='replace').strip().split('\n')[-1][:100]
            print(f'{bug}: ' + (f'caught: {why}' if done.returncode else 'NOT CAUGHT'), flush=True)


def main():
    if sys.argv[1:] == ['--plant']:
        return plant()
    PROGRAMS['blood'] = os.environ.get('TERESIS_BLOOD', PROGRAMS['blood'])
    cases = [(None, change) for change in (appended, replaced, removed, shrunk, torn)]
    cases += [(seeded, change) for change in (index_replaced, index_removed)]
    for before, change in cases:
        replies, journals = {}, {}
        for side in PROGRAMS:
            with tempfile.TemporaryDirectory(dir=HERE) as name:
                folder = Path(name)
                if before:
                    before(folder)
                server = Server(side, folder)
                got = [server.ask(m) for m in (SEARCHES if before else FIRST)]
                change(folder)
                got += [server.ask(m) for m in (SEARCHES if before else AFTER)]
                status = server.close()
                replies[side] = (status, got)
                path = folder / 'j.agent'
                journals[side] = path.read_bytes() if path.exists() else None
        want, got = replies['cpp'], replies['blood']
        for i, (a, b) in enumerate(zip(want[1], got[1])):
            assert a == b, (change.__name__, i, a[:600], b[:600])
        assert want[0] == got[0] and len(want[1]) == len(got[1]), (change.__name__, want[0], got[0])
        assert journals['cpp'] == journals['blood'], (change.__name__, 'journals differ')
        print('same replies with the journal', change.__name__)


if __name__ == '__main__':
    main()
