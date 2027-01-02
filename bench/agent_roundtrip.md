# Standalone agent timing and compatibility

On a Linux x86-64 Boat VM, 21 paired rounds at 10,000 synthetic station
records plus one edited fact gave these times in milliseconds. Each cell
shows median / nearest-rank p95 / population standard deviation. The
[raw observations](results/agent-roundtrip.jsonl) also cover 1,000 stations.

| Operation | Before | Candidate |
|---|---:|---:|
| Whole MCP session, replay | 29.40 / 38.45 / 3.61 | 26.52 / 29.99 / 2.77 |
| Whole MCP session, existing index | 11.60 / 13.92 / 0.90 | 10.07 / 11.15 / 0.79 |
| Launch through sync, replay | 17.61 / 24.65 / 2.72 | 16.16 / 19.06 / 2.20 |
| Launch through sync, existing index | 2.62 / 3.56 / 0.44 | 2.67 / 2.94 / 0.31 |
| Selective find, existing index | 0.122 / 0.268 / 0.057 | 0.099 / 0.225 / 0.049 |
| Broad find, existing index | 0.201 / 0.363 / 0.058 | 0.181 / 0.259 / 0.034 |
| Context, existing index | 0.351 / 0.576 / 0.069 | 0.246 / 0.276 / 0.013 |
| Read 20 keys, existing index | 1.58 / 2.10 / 0.28 | 1.41 / 1.49 / 0.13 |
| Publish, existing index | 1.53 / 1.77 / 0.14 | 1.06 / 1.21 / 0.64 |
| Terminal key lookup, existing index | 53.45 / 61.71 / 3.66 | 3.97 / 5.30 / 0.69 |
| Terminal word search, existing index | 53.43 / 55.75 / 2.60 | 3.76 / 5.01 / 0.63 |
| Terminal recent entries, existing index | 52.70 / 57.71 / 4.18 | 3.57 / 4.77 / 0.86 |

The first eight rows compare C++ to C++. The baseline executable rejected
the terminal command as an unknown option. For the final three rows the
baseline is the Python CLI with its C++ extension. The candidate runs
`teresis-agent recall` directly. Each terminal measurement includes process
launch and exit. Indexed startup was slightly slower at the median and
publish had a larger outlier. This trial does not establish a speedup
for every workload or machine.

## Repeat with another engine

Use two standalone programs that accept the same MCP calls and journals.
Run in an isolated scratch environment with space for the fixtures. Use
the same compiler, architecture, optimization and durability settings
for both C++ builds. In each checkout the standalone build is equivalent to

```sh
g++ -std=c++20 -O3 -fPIC -pthread -static-libstdc++ -static-libgcc -s \
    native/agent/{main,store,model}.cpp native/engine.cpp -o agent
```

The harness uses a native Python extension to create fixtures and check
published records after each run. Build the extension in the checkout
running the harness and, for the optional terminal comparison, in the old
checkout too. Use an environment containing setuptools and pybind11.

```sh
TERESIS_BUILD_MMAP=1 python setup.py build_ext --inplace
export TMPDIR=/tmp PYTHONPATH=src
df -h "$TMPDIR"
uptime
taskset -c 1 python bench/agent_roundtrip.py /path/to/old/agent ./agent \
  --python-src /path/to/old/src --sizes 1000 10000 --rounds 21 --turns 5 > timings.jsonl
uptime
```

Omit `--python-src` for MCP-only comparisons such as C++ against Blood.
Keep each engine's original name and revision with the output. Side 0 is
the first program, side 1 the second. The strict comparison stops on
different reply bytes or journal bytes. Investigate the first difference
before comparing speed. A different wire encoding could require a
separate semantic comparison.

- Each round starts a fresh process on its own flushed copy. Replay
  omits the sidecar. Indexed copies include a sidecar followed by one
  journal edit. Alternate order after one discarded warm-up pair. No
  filesystem caches are dropped. Cold here means a fresh process.
- A session includes sync, five rounds of changing selective queries,
  broad queries, context and misses, a 20-key read, a durable dependent
  publish and shutdown. Individual calls time pipe write through reply,
  including the first query on a live handle. The session includes
  client JSON processing. Reopen and digest checks are outside the clock.
- The terminal trial compares byte-identical JSON on the indexed fixture.
  Each process receives an empty PATH. No models, networks or personal
  journals are involved. The tests also cover refusals, masks, recent
  entries, Unicode, checkpoint replay, edits, deletion and compaction.
- Run separate interoperability checks with each engine writing and
  reading the other's edits across restarts. The measured builds were
  checked from old C++ to new C++ and back on a Python-created journal.
  The Blood executable, real Hermes, model-assisted retrieval, power loss,
  ARM and macOS were outside this run.

## Recorded environment

January 2, 2027. Baseline `b646f59047e48b9c055a57084eaab5eb9ae8f4e5`,
candidate sources in this change. Ubuntu GCC 13.3, CPython 3.12.3,
pybind11 3.1.0. AMD EPYC, four virtual CPUs, benchmark pinned to CPU 1.
Disk-backed `/tmp` on `/dev/vda1`, 55 GiB free. Load averages were
0.90 / 0.53 / 0.28 at start and 0.92 / 0.55 / 0.29 at finish. Builds
and tests ran separately. Raw sample file SHA-256
`0ab56b21a0e063aea8c844e174de2a680f322084e7dbfaca9b6893a51c8a5566`.
