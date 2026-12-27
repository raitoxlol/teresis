# Complete MCP sessions on Linux

Measured December 26, 2026. C++ and the reference Blood agent come from
`c4e0c0eb`. The candidate in the original tables is Blood at `02d6d3e0`.
The default engine remains C++.

At 100,000 keys the candidate took **123 ms** to open a checkpointed journal,
find and read three sources, publish three versions of a plan, check the
saved plan and exit. The same session took 262 ms on the reference Blood
build and 323 ms on C++. The candidate beat each reference in all 24 rounds.

**Reusing a large index still favors C++ in short sessions.** For threaded
keys, reusing an existing index took 81 ms on the candidate, down from
191 ms on the reference Blood build. C++ took 43 ms. The candidate's
faster searches and suggestions paid back this extra startup time in the
254-call trial. C++ still led at 74 calls. These two workloads sample
different numbers of generated queries, so they do not establish an exact
break-even point.

## Whole sessions

Numbers are median milliseconds from launch through shutdown. The two
percentage columns show the reduction in time versus each reference.
Positive is faster. Wins count rounds in which the candidate finished
sooner than that reference. Each workload has 14 calls unless labeled.

| 100,000 keys | C++ | Blood | Candidate | vs C++ | vs Blood | Wins vs C++ | Wins vs Blood |
|---|---:|---:|---:|---:|---:|---:|---:|
| Selective, checkpoint | 322.9 | 261.6 | 123.4 | +61.8% | +52.8% | 24/24 | 24/24 |
| Mixed, checkpoint | 327.2 | 279.4 | 137.1 | +58.1% | +50.9% | 24/24 | 24/24 |
| Build index | 763.7 | 600.5 | 373.7 | +51.1% | +37.8% | 23/24 | 22/24 |
| Reuse index | 30.4 | 166.3 | 64.6 | -112.7% | +61.2% | 2/24 | 24/24 |
| Threads, build | 806.5 | 716.5 | 545.7 | +32.3% | +23.8% | 24/24 | 22/24 |
| Threads, reuse | 42.6 | 191.0 | 80.6 | -89.1% | +57.8% | 4/24 | 23/24 |
| Threads, catch up | 39.2 | 191.6 | 82.3 | -109.9% | +57.1% | 0/24 | 24/24 |
| Threads, 74 calls | 171.2 | 314.2 | 197.8 | -15.5% | +37.1% | 6/24 | 23/24 |
| Compacted, build | 579.5 | 731.9 | 494.2 | +14.7% | +32.5% | 19/24 | 21/24 |
| Compacted, reuse | 36.9 | 185.1 | 75.5 | -104.5% | +59.2% | 0/24 | 22/24 |
| Threads, 254 calls | 511.1 | 651.7 | 450.4 | +11.9% | +30.9% | 17/18 | 17/18 |

The 254-call case won 17 of 18 rounds against each reference. Its worst
candidate session took 953 ms, including 551 ms in reads and publishes. The
same case was repeated separately for 60 rounds. The candidate won 56
against C++ and 59 against Blood. Median / nearest-rank p95 in that
repeat was **458 / 495 ms** for the candidate, 529 / 614 ms for C++ and
665 / 735 ms for Blood. Disk flushes can delay any of these programs.

### Smaller stores

The 1,000-key cases ran for 60 rounds and the 10,000-key cases for 30.

| Workload | 1k C++ | 1k Blood | 1k candidate | 10k C++ | 10k Blood | 10k candidate |
|---|---:|---:|---:|---:|---:|---:|
| Selective, checkpoint | 8.77 | 8.28 | 7.16 | 39.84 | 41.60 | 27.89 |
| Mixed, checkpoint | 9.46 | 8.37 | 7.51 | 39.12 | 39.32 | 26.78 |
| Build index | 14.17 | 13.33 | 10.55 | 76.50 | 69.04 | 54.21 |
| Reuse index | 8.68 | 8.80 | 7.83 | 22.41 | 32.29 | 27.18 |
| Threads, build | 27.58 | 27.34 | 21.36 | 92.70 | 90.10 | 70.14 |
| Threads, reuse | 18.82 | 19.36 | 15.87 | 26.73 | 35.75 | 31.39 |
| Threads, catch up | 19.59 | 18.04 | 18.82 | 27.52 | 37.29 | 28.95 |
| Threads, 74 calls | 51.77 | 56.64 | 51.71 | 47.76 | 62.51 | 50.25 |
| Compacted, build | 31.68 | 31.52 | 31.30 | 65.25 | 76.12 | 51.55 |
| Compacted, reuse | 26.09 | 23.70 | 22.74 | 13.59 | 23.26 | 13.62 |

At 1,000 keys the gaps are often small compared with the variation in
write times. On catch-up the candidate trailed the reference Blood median
by 0.8 ms. In a separate 120-round repeat the medians were 30.6 ms for C++,
29.4 ms for Blood and 26.7 ms for the candidate. It beat Blood in 65 of
120 rounds. Treat this case as inconclusive.

## Individual operations

Median milliseconds per call or phase. The first three checkpoint finds
use the mixed workload. The rows from sync through shutdown come from the
14-call threaded reopen. The additional searches and suggestions come from
the original 254-call trial.

| 100,000 keys | C++ | Blood | Candidate | Samples per engine |
|---|---:|---:|---:|---:|
| Start, checkpoint | 225.984 | 220.104 | 95.655 | 24 |
| Start, build | 740.430 | 546.988 | 326.323 | 24 |
| Start, reuse | 8.356 | 133.516 | 42.430 | 24 |
| Selective find, checkpoint | 0.520 | 0.677 | 0.346 | 24 |
| Broad find, checkpoint | 2.817 | 3.449 | 3.493 | 24 |
| Miss, checkpoint | 0.099 | 0.611 | 0.114 | 24 |
| Start, threaded build | 773.474 | 647.290 | 502.768 | 24 |
| Start, threaded reuse | 7.206 | 141.007 | 49.278 | 24 |
| Sync | 0.051 | 0.056 | 0.057 | 96 |
| First find | 6.587 | 3.871 | 3.832 | 24 |
| Second find | 3.553 | 3.946 | 3.527 | 24 |
| Miss | 0.117 | 0.760 | 0.106 | 24 |
| Read | 2.453 | 2.202 | 1.861 | 96 |
| Publish | 1.858 | 1.896 | 1.798 | 72 |
| Shutdown | 1.157 | 12.995 | 6.064 | 24 |
| Additional find | 2.989 | 2.947 | 2.246 | 2160 |
| Suggest | 0.361 | 0.435 | 0.292 | 2160 |

The broad search hits nearly every station. C++ still led on that call.
A Blood profile of the repeated-query workload put most CPU time in
gathering postings, accumulating scores and counting matching documents.
The startup improvements do little for these costs. Read and publish
both commit to the journal, so the timing of individual flushes matters.

## Peak memory

Separate runs measured the median of six whole-process peak resident
sizes per engine with GNU time (`%M` in KiB divided by 1,024). The same
journal, index and reply checks passed. C++ still used the least memory
in every case.

| 100,000 keys | C++ MiB | Blood MiB | Candidate MiB |
|---|---:|---:|---:|
| Selective, checkpoint | 91.1 | 181.0 | 116.0 |
| Build index | 119.4 | 161.1 | 140.7 |
| Reuse index | 36.8 | 89.5 | 58.1 |
| Threads, build | 101.9 | 157.4 | 144.0 |
| Threads, reuse | 44.9 | 97.9 | 69.5 |
| Compacted, build | 95.0 | 163.8 | 144.7 |
| Compacted, reuse | 41.2 | 89.9 | 59.9 |

## Why the results differ

A profile of the reference Blood build showed substantial time in map
lookups during checkpoint startup. The reader now validates posting runs
once, keeps spans into the locked journal and fills term lists from those
spans. Split words still combine their counts. A write batch
resolves each key once. Document indexing streams tokens into the index,
and the image writer reuses term and stem data.

The image path stores keys once in first-seen order. It reads the active
version directly from a checked history span for a single main branch.
Multiple branches still walk their parents. After compaction the optional
inverse ID table costs at most eight bytes per retained record. Large gaps
still use binary search. Subsequent searches update visibility and counts
from branch changes, including invalidated dependents.

C++ can [attach mapped rows](../../native/agent/store.cpp) directly.
It [checks posting blocks on use](../../native/agent/index.h) and the
[CRC implementation](../../native/engine.cpp) can select hardware support at
runtime. Blood still checks every posting range at open and reconstructs
mutable state for records, keys, requests and branches. This work accounts
for much of the remaining startup and memory gap. It is paid once per process.

The journal and image formats, lock and commit protocol, memory guards and
default C++ engine are unchanged. The image reader maps the same descriptor
it checked and rejects wrapping ranges for record text, model names and
stored request bodies. The tests compare image and replay state, verify
lookups through hash collisions after growth, and exercise catch-up across
bitmap boundaries and retired dependent records.

## What was timed

Each sample runs a new process from launch through EOF and exit. The client
initializes MCP, sends the initialized notification, lists tools, then repeats
sync, find, read and publish three times. It reads a known source and the
current plan, then publishes a replacement plan with that source as an input.
A final sync and read check the saved text. This makes 14 tool calls. The
follow-up reads use known keys even when the search deliberately misses.

The three engines take turns in all six possible orders. Each case and size
starts with one discarded round. Each timed process gets a separate directory
with a copy of the same journal and, for reuse cases, the same C++ index.
Copying, flushing the input copies and comparing results fall outside the
timer. The timed writes still include both durability flushes. The client
compares SHA-256 digests of the complete reply stream, resulting journal and
optional index across every engine and round. It also checks IDs, errors,
ordered hits via the reply comparison, target hits and the final saved text.

The trials use one Linux x86-64 Boat VM with four visible CPUs on an AMD EPYC
9355P host, Ubuntu 24.04, Python 3.12.3 and GCC 13.3. The client and server
share CPU 1. The scratch directory is on a disk-backed ext4 volume. The
OS page cache is warm, including on first use. Fixture setup can use shared
memory. No build or test suite runs alongside the timed processes. These
synthetic lexical workloads exclude real user data, model inference, remote
services, token generation and power-loss testing. Disk flush latency varies
between sessions.
One-minute guest load at the start of the primary groups ranged from 0.66
to 2.02. These numbers describe this VM, storage system and workload.

The main matrix contains 3,474 timed sessions and 82,116 tool calls, plus
93 excluded warmups. All input and output digests agreed across engines
within each case, size and call count. One 100,000-key process group was
interrupted after the two checkpoint cases. The incomplete third case was
discarded and restarted from warmup. The repeat runs above are separate.

## Journals

| Case | Starting state and queries |
|---|---|
| `checkpoint` | Station records in batches of 1,000 with a postings checkpoint in the journal. Three searches each have one target. No external index file. |
| `mixed` | The same file with one selective query, one matching nearly all records and one miss. |
| `first` and `reopen` | Smaller write batches trigger an external index. The same mixed queries run with the index absent or already present. |
| `chat-first` and `chat-reopen` | Threaded keys, four records per write, 10% rewritten, work events for suggestions, and multilingual text. Two searches hit and one misses. |
| `chat-tail` | The same saved index followed by seven commits from a previous session. The next session must catch up. |
| `chat-loop` | Reopen a threaded store, perform the same 14 calls, then alternate suggestions and searches. The extra requests are generated before timing. |
| `compact-first` and `compact-reopen` | Threaded store compacted by C++ retaining 100 revisions, without or with the corresponding index. |

Sizes count initial distinct keys. Rewrites add records. The word “first”
means no external index at the start. A journal checkpoint and a separate
`-index` file are different inputs.

## Reproduction

Run in an otherwise idle Linux x86-64 Boat VM at the root of the candidate
checkout, with Python 3.12, a C++20 compiler, Clang, LLD, curl and binutils.
Choose an available CPU if CPU 1 is unavailable. The packager verifies the
pinned Blood 0.0.19 release archive before compiling both Blood versions
with `BLOOD_CPU=generic`. The C++ server uses the Linux release flags
`-std=c++20 -O3 -pthread -static-libstdc++ -static-libgcc -s`.

```sh
set -eu
export TMPDIR="$HOME/teresis-bench-tmp"
mkdir -p "$TMPDIR"
df -h "$TMPDIR"
cat /proc/loadavg
work=$(mktemp -d "$TMPDIR/run.XXXXXX")
mkdir "$work/main"
git archive c4e0c0eb76261c3147920b742341815b6dd1e3db \
  native experiments/blood scripts src LICENSE | tar -x -C "$work/main"
for version in base candidate
do
  source_dir=$PWD
  if [ "$version" = base ]; then source_dir="$work/main"; fi
  out="$work/$version-out"
  (cd "$source_dir" && python3 scripts/package_agent_blood.py --out "$out")
  (cd "$out" && sha256sum -c *.sha256 && tar -xzf *.tar.gz)
  cp "$out"/*/teresis-agent-blood "$work/$version"
done
cd experiments/blood
python3 -c 'import bench_common, sys; from pathlib import Path; bench_common.compile_cpp(Path(sys.argv[1]))' "$work"

compare_teresis_sessions() {
  taskset -c 1 python3 -u bench_sessions.py \
    "$work/agent_cpp" "$work/base" "$work/candidate" \
    --driver "$work/search_cpp" --maker "$work/maker" "$@"
}
compare_teresis_sessions --sizes 1000 --rounds 60 > "$work/small.jsonl"
compare_teresis_sessions --sizes 10000 --rounds 30 > "$work/medium.jsonl"
compare_teresis_sessions --sizes 100000 --rounds 24 > "$work/large.jsonl"
compare_teresis_sessions --sizes 100000 --cases chat-loop --turns 120 --rounds 18 > "$work/long.jsonl"
cat /proc/loadavg
```

Each JSON line records one process, with round `-1` reserved for warmup.
`ms.total` includes startup, the entire exchange and shutdown. `ms.start`
ends after the tool list. Operation arrays contain individual wall times
including transport and JSON parsing. The first three finds are the session
queries. The remaining finds are the extra searches in the loop.
For the two follow-up runs, use `--sizes 1000 --cases chat-tail --rounds 120`
and `--sizes 100000 --cases chat-loop --turns 120 --rounds 60`.
Percentages compare medians. Individual phase medians need not add up to
the median total.

## v0.9.0 candidate · reopening a saved index

On Linux x86-64 with SSE4.2, Blood now checks large index chunks with the
CPU's CRC32C instruction. Other CPUs and chunks under 256 bytes keep the
standard Blood checksum. Every chunk still gets checked. The on-disk format
and rules for rejecting a damaged image are unchanged.

At 100,000 keys, **startup with a threaded history took 15% less time**
than the preceding Blood build. C++ still opened these stores faster.
Each number is the median time in milliseconds from launch through the
MCP tool list. Each session used an existing index.

| Store | C++ | Earlier Blood | New Blood | New Blood faster than earlier |
|---|---:|---:|---:|---:|
| Station | 8.90 | 44.13 | 40.98 | 16/24 |
| Threaded | 7.28 | 48.69 | 41.21 | 19/24 |
| Compacted | 5.79 | 41.68 | 36.92 | 16/24 |

An earlier run of the same optimization, before splitting the platform
and size checks into separate conditions, timed complete 14-call sessions.
All three programs produced identical replies, journal bytes and index
bytes. With writes included, results varied more. Catch-up was slower by
3.1 ms at the median and split the rounds evenly.

| Store | C++ | Earlier Blood | New Blood | New Blood faster than earlier |
|---|---:|---:|---:|---:|
| Station | 28.33 | 64.34 | 63.65 | 5/12 |
| Threaded | 39.59 | 83.56 | 71.13 | 10/12 |
| Compacted | 42.42 | 93.91 | 75.43 | 10/12 |
| Threaded with seven later commits | 42.46 | 79.10 | 82.20 | 6/12 |

### Repeating the index comparison

Use the release flags above and Blood 0.0.19 with a generic CPU target.
Use the same version strings on both Blood builds and C++, using the
v0.9.0 sources before the checksum change as the reference. On Linux
x86-64 in Boat, pin the harness to CPU 2. Use a disk-backed scratch
directory. The one-minute load average was 2.58 before the full sessions
and 3.77 before the separate startup run on a four-CPU machine.

Run `compare_teresis_sessions --sizes 100000 --cases reopen chat-reopen compact-reopen chat-tail --rounds 12`.
For startup alone, reuse the station, chat and compact fixtures generated
by `bench_sessions.seed`. Start a fresh process with `--session planner`,
send initialize, initialized and tools/list together, then stop the clock
after reading both replies. Check that all replies match and each process
exits successfully. Warm each program once and cycle through the six launch
orders four times. Leave the OS page cache warm.
