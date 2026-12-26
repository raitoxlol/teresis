"""A compacted file with thousands of keys replays in seconds, not minutes."""
import subprocess
import sys
import tempfile
from pathlib import Path

from verify_replay import command, entry, journal

MAKER = '''#include "../../native/agent/store.h"
int main(int, char** argv) { teresis::agent::Store s(argv[1]); s.compact(100000); }
'''

with tempfile.TemporaryDirectory(dir='.') as folder:
    maker, path = Path(folder) / 'maker.cpp', Path(folder) / 'journal'
    maker.write_text(MAKER.replace('../../native', str(Path('../../native').resolve())))
    subprocess.run(['clang++' if sys.platform == 'darwin' else 'g++', '-O1', '-std=c++20', '-pthread', str(maker), 'store.o', 'model.o',
                    'engine.o', '-o', f'{folder}/maker'], check=True)
    path.write_bytes(journal(*[command(b'write', b'r%d' % i, [entry(b'k%d' % i, b'v')])
                               for i in range(3000)]))
    subprocess.run([f'{folder}/maker', str(path)], check=True)
    out = subprocess.run(['./replay'], input=path.read_bytes(), capture_output=True,
                         check=True, timeout=5).stdout
    assert out.count(b'\n') == 3001, out[:200]
    print('large compacted journal replayed')
