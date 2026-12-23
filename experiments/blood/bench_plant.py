#!/usr/bin/env python3
"""A program with a planted fault, to show that bench_engines.py catches it.

    PLANT_PROGRAM=path PLANT=none|wrong|slow:MS python3 bench_engines.py CPP bench_plant.py ...

It passes lines through to PLANT_PROGRAM. `wrong` changes one memory_find
reply; `slow:MS` holds every reply back. `none` is the baseline for `slow`, so
both runs pay for the same pass-through."""
import json
import os
import subprocess
import sys
import time

fault = os.environ.get('PLANT', 'none')
child = subprocess.Popen([os.environ['PLANT_PROGRAM'], *sys.argv[1:]], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
found = 0
for line in sys.stdin.buffer:
    child.stdin.write(line)
    child.stdin.flush()
    if json.loads(line).get('id') is None:
        continue
    reply = child.stdout.readline()
    if not reply:
        break
    if fault == 'wrong' and b'"memory_find"' in line and b'chat/' in reply:
        found += 1
        if found == 3:
            reply = reply.replace(b'chat/', b'chet/', 1)
    if fault.startswith('slow:'):
        time.sleep(float(fault[5:]) / 1000)
    sys.stdout.buffer.write(reply)
    sys.stdout.buffer.flush()
child.stdin.close()
sys.exit(child.wait())
