# Blood against C++ (December 24–25, 2026)

For the newer three-way comparison, see [complete MCP sessions on first use
and reopen](SESSION_BENCHMARKS.md). The historical numbers below use different
hardware, journals and timing boundaries.

Measured 2026-12-24 on a Linux x86-64 machine (4 cores, 8 threads), with the joined Blood program (`0ac4d64`), which reads,
writes, catches up and uses and writes the C++ index image. Load stayed at 3.0 or below in every part kept.
Times are medians, with p95 in brackets, in milliseconds. Ratios are Blood ÷ C++: above 1 Blood is slower.

## Where Blood loses

**Since these tables:** the server now maps its journal and image instead of reading them. On the same machine,
before, after and C++, best of 9: reopening 100,000 records 159, 118 and 5.9 ms, with a peak of 111, 93 and
22 MB; 20,000 records 29, 21.9 and 4.6 ms; 1,000 records 3.5, 3.1 and 3.0 ms. Suggest at 100,000 fell from 0.49 to
0.22 ms (C++ 0.04). Catching up after another writer is 2% slower at 100,000 and 11% (0.06 ms) at 1,000.
The median publish was 10% slower at 20,000 records and 3% at 100,000. Disk flushes dominate it, so whether that is
real is not settled. The tables below were not measured again.

**Reopening is Blood's big loss.** With its own index image already there, Blood takes **1.7 times as long as
C++ at 1,000 records, 9 times at 20,000 and 21 times at 100,000** (138 ms against 6.6 ms), and uses 130 MB
against 22 MB. On compacted journals: 1.7, 8.3 and 24 times. The image helps Blood (138 ms against 545 ms with
none) but it still does 616 million instructions to C++'s 12 million.

| case | records | Blood | C++ | ratio |
|---|---:|---:|---:|---:|
| Reopen, to first reply | 100,000 | 138 (140) | 6.56 (7.26) | 21× |
| Reopen, to first word search | 100,000 | 142 (190) | 12.8 (16.0) | 11× |
| Reopen, to first reply | 20,000 | 28.3 (33.7) | 3.06 (3.55) | 9.2× |
| Peak memory after reopening | 100,000 | 130 MB | 22 MB | 5.8× |
| Suggest | 100,000 | 1.00 (1.10) | 0.43 (0.54) | 2.3× |
| Suggest | 20,000 | 0.29 (0.37) | 0.18 (0.23) | 1.6× |
| Recall per query, drivers only | 100,000 | 7.82 (10.1) | 4.60 (5.37) | 1.7× |
| Open and index a compacted vector journal, drivers only | 1,000 to 100,000 | | | 1.3 to 1.6× |
| First open of a compacted journal | 100,000 | 769 (851) | 545 (585) | 1.4× |
| Open a compacted journal with no image | 100,000 | 522 (531) | 350 (380) | 1.5× |
| Catch up after a write | 100,000 | 4.26 to 4.33 | 3.15 to 3.16 | 1.35× |
| Word search | 100,000 | 4.55 (6.52) | 3.46 (5.55) | 1.3× |
| Peak memory after first open | 100,000 | 167 MB | 105 MB | 1.6× |
| Peak memory after publishing | 100,000 | 166 MB | 104 MB | 1.6× |
| LongMemEval, time per question | about 250 | 23.9 to 27.6 | 18.9 to 22.9 | 1.2 to 1.3× |

Blood lacked both `compact` and `--models` when these tables were made.

## With the built-in models

Measured 2026-12-25 over MCP with the downloaded models and 300 short messages. Medians in milliseconds with p95 in
brackets: 300 publishes, 9 opens and 30 queries of each kind. The programs took turns.

| | Mac, C++ | Mac, Blood | Linux, C++ | Linux, Blood |
|---|---:|---:|---:|---:|
| Publish | 22.0 (38.6) | 21.2 (36.6) | 30.1 (48.5) | 34.1 (54.9) |
| Open to first reply | 97.7 (109) | 112 (117) | 232 (265) | 267 (294) |
| `memory_find` | 160 (182) | 150 (171) | 214 (266) | 228 (301) |
| `memory_context` | 157 (185) | 153 (168) | 259 (283) | 275 (322) |
| Memory | 237 MB | 281 MB | 239 MB | 240 MB |

The Linux C++ is a GCC `-O3` build and the Mac one Clang `-O2`. The Linux load average was 5 to 6, so read those
columns as "within about 15%". Every answer was the same on the Mac and, on Linux, against C++ whose `model.cpp` was
built with Clang. Against the GCC build 57 of 60 were: GCC rounds differently, which can swap near ties.

## Where Blood wins or ties

- **Publish:** 0.90 to 0.95 times C++ (100,000 records: 6.72 against 7.32 ms; disk flushes dominate).
- **Refusing a stale write:** 0.12 ms against 0.19 to 0.37 ms. **Refusing a secret:** about 0.06 against 0.07 to 0.11 ms.
- **First open of a plain journal**, writing the image: 0.99 to 1.06 times C++. With no image possible: 0.97 to 1.08.
- **Suggest at 1,000 records:** 0.08 against 0.11 ms.
- **Open and index a plain vector journal** (drivers only): 0.85 to 0.93 times.
- **Program size:** 817 KB against 2.74 MB. Not like for like: C++ also compacts and ran models.
- **Same results:** every compared reply was byte-identical, the journals were identical after the same writes,
  both engines wrote byte-identical images, and all 470 LongMemEval questions ranked alike.

## Opening, with and without an image

Time to the first `memory_sync` reply. Each engine has its own copy of the journal, so the only image it finds is
one it wrote. "none, and none can be written" uses one journal in a read-only folder for both. An image is deleted
before every "first open" sample.

| records | state of the journal folder | Blood ms | C++ ms | ratio | Blood peak MB | C++ peak MB | ratio |
|---|---|---:|---:|---:|---:|---:|---:|
| 1k | first open: none there, writes one | 15.8 (17.8) | 15.8 (18.5) | 1.00× | 8 | 8 | 1.03× |
| 1k | **reopen: its own image there** | 2.95 (3.16) | 1.73 (2.11) | 1.70× | 7 | 5 | 1.30× |
| 1k | none, and none can be written | 7.32 (8.75) | 6.84 (8.39) | 1.07× | 7 | 7 | 1.06× |
| 20k | first open: none there, writes one | 153 (235) | 145 (204) | 1.06× | 40 | 28 | 1.43× |
| 20k | **reopen: its own image there** | 28.3 (33.7) | 3.06 (3.55) | 9.22× | 32 | 9 | 3.59× |
| 20k | none, and none can be written | 108 (118) | 99.6 (118) | 1.08× | 32 | 27 | 1.19× |
| 100k | first open: none there, writes one | 768 (818) | 775 (816) | 0.99× | 167 | 105 | 1.58× |
| 100k | **reopen: its own image there** | 138 (140) | 6.56 (7.26) | 21.10× | 130 | 22 | 5.79× |
| 100k | none, and none can be written | 545 (584) | 562 (595) | 0.97× | 129 | 104 | 1.23× |
| 1k-compacted | first open: none there, writes one | 16.0 (17.6) | 15.0 (16.2) | 1.07× | 8 | 7 | 1.08× |
| 1k-compacted | **reopen: its own image there** | 2.93 (3.21) | 1.75 (1.98) | 1.67× | 7 | 5 | 1.29× |
| 1k-compacted | none, and none can be written | 7.63 (8.73) | 6.16 (6.62) | 1.24× | 8 | 7 | 1.11× |
| 20k-compacted | first open: none there, writes one | 153 (163) | 119 (149) | 1.29× | 42 | 24 | 1.79× |
| 20k-compacted | **reopen: its own image there** | 28.5 (31.1) | 3.43 (3.94) | 8.31× | 31 | 9 | 3.51× |
| 20k-compacted | none, and none can be written | 110 (134) | 75.8 (81.7) | 1.45× | 34 | 23 | 1.50× |
| 100k-compacted | first open: none there, writes one | 769 (851) | 545 (585) | 1.41× | 178 | 95 | 1.86× |
| 100k-compacted | **reopen: its own image there** | 141 (145) | 5.97 (6.36) | 23.61× | 121 | 20 | 5.99× |
| 100k-compacted | none, and none can be written | 522 (531) | 350 (380) | 1.49× | 141 | 95 | 1.48× |

## 1,000, 20,000 and 100,000 records, plain journals

Median ms, Blood / C++, then Blood ÷ C++. Each engine has its own image.

| case | 1k: Blood / C++ ms, ratio | 20k: Blood / C++ ms, ratio | 100k: Blood / C++ ms, ratio |
|---|---|---|---|
| first open | 15.8 / 15.8, 1.00× | 153 / 145, 1.06× | 768 / 775, 0.99× |
| reopen | 2.95 / 1.73, 1.70× | 28.3 / 3.06, 9.22× | 138 / 6.56, 21.10× |
| reopen + first word search | 6.69 / 5.90, 1.13× | 30.6 / 5.68, 5.39× | 142 / 12.8, 11.10× |
| word search | 1.03 / 0.80, 1.29× | 1.51 / 1.19, 1.27× | 4.55 / 3.46, 1.31× |
| suggest | 0.08 / 0.11, 0.78× | 0.29 / 0.18, 1.63× | 1.00 / 0.43, 2.33× |
| publish | 6.21 / 6.87, 0.90× | 6.31 / 6.64, 0.95× | 6.72 / 7.32, 0.92× |
| stale-write refusal | 0.12 / 0.19, 0.63× | 0.12 / 0.19, 0.62× | 0.12 / 0.37, 0.32× |
| catch-up after C++ write | 0.86 / 0.66, 1.31× | 0.90 / 0.64, 1.40× | 4.26 / 3.16, 1.35× |
| catch-up after own write | 0.86 / 0.68, 1.25× | 0.87 / 0.64, 1.36× | 4.33 / 3.15, 1.37× |

## LongMemEval_s retrieval, 470 answerable questions

This set was used in earlier Teresis tuning, so it is not held out. Units are user/assistant rounds of at most
2,000 characters; the drivers return 50 records, scored per session as `bench/compare.py` does; MCP
`memory_find` returns 5. Do not compare with scores that used other units or limits. Vectors are all-minilm from
local Ollama, all cached from the earlier run. No model writes answers. These journals are too short for an image.
Load 1.8 before and after, at most 2.3. Exit 0, no refusals.

| ask | engine | recall_any@5 | recall_all@5 | recall_all@10 | NDCG@10 | ms/question median (p95) | questions that differ |
|---|---|---:|---:|---:|---:|---:|---:|
| mcp memory_find | C++ | 95.32 | 78.72 | — | — | 22.9 (26.4) | 0 |
| mcp memory_find | Blood | 95.32 | 78.72 | — | — | 27.6 (31.0) | 0 |
| words | C++ | 97.02 | 86.17 | 92.77 | 90.95 | 18.9 (22.5) | 0 |
| words | Blood | 97.02 | 86.17 | 92.77 | 90.95 | 23.9 (27.0) | 0 |
| words + vector | C++ | 97.66 | 89.36 | 94.89 | 93.16 | 19.1 (23.3) | 0 |
| words + vector | Blood | 97.66 | 89.36 | 94.89 | 93.16 | 24.0 (28.0) | 0 |
| recall | C++ | 98.09 | 90.21 | 96.17 | 93.86 | 19.2 (23.2) | 0 |
| recall | Blood | 98.09 | 90.21 | 96.17 | 93.86 | 24.1 (27.8) | 0 |

MCP time is the whole process (open, one search, exit); driver time is its own index build plus query.

## Commands, commits, exit codes

```sh
export PATH=$HOME/.local/bin:$HOME/.cache/trblood19:$HOME/.local/share/mise/shims:$PATH TMPDIR=$HOME/.cache/trail-tmp
cd experiments/blood; W=$TMPDIR/blood-bench
python3 bench_engines.py --build      # C++ with scripts/package_agent_program.py's flags, Blood with --release
python3 bench_engines.py $W/bin/agent_cpp $W/bin/agent_blood --out $W/final/full.json --baseline $W/preliminary/full.json
python3 bench_lme.py $W/bin/agent_cpp $W/bin/agent_blood \
    --data PATH/TO/longmemeval_s_cleaned.json --out $W/final/lme.json
```

| run | commit | exit |
|---|---|---|
| full speed run, 23 minutes | 79a52a7 (engine as at 0ac4d64) | 0, no case slower than the baseline |
| LongMemEval, 470 questions | 79a52a7 | 0 |
| plant check: no fault, against its baseline | the tree committed as 79a52a7 | 0 |
| plant check: 5 ms delay | the same | 3 (6 cases flagged) |
| plant check: one altered reply | the same | 1 |
| plant check: `bench_lme.py --limit 6 --plant-wrong 2` | the same | 1 |

The baseline is the preliminary run, taken under heavy load with a Blood that could not write, so passing it says
little. Runs were not pinned: pinning to 4 or 2 CPUs did not lower the spread (p95 ÷ median 1.26 unpinned, 1.31
and 1.40 pinned). Timed runs ran one at a time. Raw results are in `~/.cache/trail-tmp/blood-bench/final/`,
outside git.

## Still noisy

25 of 96 rows have a p95 more than 1.5 times their median; none because of load. They are: word search (all six
plain and compacted journals), refusing a secret (all six), refusing a stale write (four), catch-up after its own
write (three) and after a C++ write (two), suggest at 1,000 (two), one vector query row and the 20,000 first open.
Word search and suggest use a different query for each sample, and many rows are under 1 ms, so this spread is not
all machine noise. Do not read much into differences below about 1.3 times there.
One part, 100k-vec, passed load 4 (4.3) and was run again; the second run is reported.

## Not measured

- In these tables, vector search and recall over MCP. They are measured through the stdin search drivers only,
  without CPU, memory or instructions. For whole answers see "With the built-in models".
- Compaction by Blood (not supported); several writers at once; power loss.
- `perf stat` is not installed; instructions come from `perf_event_open`, user space only.
- Cold file cache, other machines, real users' journals (the text is synthetic, from `realistic.py`, with a small
  vocabulary), the cross-encoder.

## Full tables

### Over MCP stdin: wall time, ms (median / p95 / min)

| journal | case | n | Blood | C++ | Blood no image | C++ no image | Blood ÷ C++ | Blood no image ÷ C++ no image | noisy |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| 1k | first open, no image (may write one) | 30 | 15.8 / 17.8 / 14.8 | 15.8 / 18.5 / 14.8 | — | — | 1.00× | — | no |
| 1k | open to first reply (memory_sync) | 30 | 2.95 / 3.16 / 2.69 | 1.73 / 2.11 / 1.58 | 7.32 / 8.75 / 7.03 | 6.84 / 8.39 / 6.53 | 1.70× | 1.07× | no |
| 1k | open to first word search | 30 | 6.69 / 7.54 / 6.44 | 5.9 / 7.64 / 5.51 | 11.1 / 12.4 / 10.6 | 10.9 / 15.6 / 10.3 | 1.13× | 1.02× | no |
| 1k | word search | 60 | 1.03 / 2.09 / 0.0693 | 0.798 / 1.6 / 0.0418 | 1.17 / 2.17 / 0.0747 | 0.824 / 1.54 / 0.0361 | 1.29× | 1.42× | spread |
| 1k | suggest | 60 | 0.0829 / 0.14 / 0.0705 | 0.106 / 0.143 / 0.0571 | 0.106 / 0.14 / 0.0668 | 0.112 / 0.151 / 0.0746 | 0.78× | 0.94× | spread |
| 1k | refusal of a secret | 60 | 0.0571 / 0.0983 / 0.0372 | 0.0666 / 0.121 / 0.0475 | 0.0368 / 0.0807 / 0.0312 | 0.103 / 0.141 / 0.0779 | 0.86× | 0.36× | spread |
| 1k | write (memory_publish) | 30 | 6.21 / 7.01 / 4.93 | 6.87 / 8.19 / 5.45 | — | — | 0.90× | — | no |
| 1k | refusal of a stale write | 30 | 0.119 / 0.176 / 0.0634 | 0.188 / 0.242 / 0.108 | — | — | 0.63× | — | no |
| 1k | catch up after a C++ process writes | 30 | 0.859 / 0.986 / 0.355 | 0.658 / 1.34 / 0.309 | — | — | 1.31× | — | spread |
| 1k | catch up, same program writes and reads | 30 | 0.856 / 1.21 / 0.285 | 0.684 / 1.26 / 0.281 | — | — | 1.25× | — | spread |
| 1k-compacted | first open, no image (may write one) | 30 | 16 / 17.6 / 14.9 | 15 / 16.2 / 14.2 | — | — | 1.07× | — | no |
| 1k-compacted | open to first reply (memory_sync) | 30 | 2.93 / 3.21 / 2.73 | 1.75 / 1.98 / 1.63 | 7.63 / 8.73 / 7.17 | 6.16 / 6.62 / 5.73 | 1.67× | 1.24× | no |
| 1k-compacted | open to first word search | 30 | 4.31 / 6.07 / 3.99 | 2.81 / 3.56 / 2.62 | 8.88 / 9.97 / 8.4 | 7.13 / 9.37 / 6.81 | 1.53× | 1.24× | no |
| 1k-compacted | word search | 60 | 1.09 / 1.89 / 0.28 | 0.819 / 1.4 / 0.236 | 0.996 / 1.85 / 0.245 | 0.85 / 1.43 / 0.199 | 1.33× | 1.17× | spread |
| 1k-compacted | suggest | 60 | 0.0919 / 0.139 / 0.0578 | 0.116 / 0.165 / 0.0569 | 0.0887 / 0.137 / 0.0664 | 0.115 / 0.166 / 0.101 | 0.79× | 0.77× | spread |
| 1k-compacted | refusal of a secret | 60 | 0.0538 / 0.0939 / 0.0311 | 0.103 / 0.122 / 0.0612 | 0.0494 / 0.0879 / 0.0309 | 0.0958 / 0.143 / 0.0636 | 0.52× | 0.52× | spread |
| 1k-compacted | write (memory_publish) | 30 | 6.37 / 6.65 / 5.98 | 6.45 / 6.84 / 6.13 | — | — | 0.99× | — | no |
| 1k-compacted | refusal of a stale write | 30 | 0.109 / 0.168 / 0.0622 | 0.156 / 0.239 / 0.0962 | — | — | 0.70× | — | spread |
| 1k-compacted | catch up after a C++ process writes | 30 | 0.86 / 1.13 / 0.267 | 0.88 / 1.2 / 0.3 | — | — | 0.98× | — | no |
| 1k-compacted | catch up, same program writes and reads | 30 | 0.849 / 1.15 / 0.319 | 0.703 / 1.2 / 0.243 | — | — | 1.21× | — | spread |
| 20k | first open, no image (may write one) | 30 | 153 / 235 / 148 | 145 / 204 / 139 | — | — | 1.06× | — | spread |
| 20k | open to first reply (memory_sync) | 30 | 28.3 / 33.7 / 26.7 | 3.06 / 3.55 / 2.8 | 108 / 118 / 103 | 99.6 / 118 / 94.8 | 9.22× | 1.08× | no |
| 20k | open to first word search | 30 | 30.6 / 45.8 / 28.6 | 5.68 / 7.64 / 5.28 | 114 / 148 / 106 | 109 / 123 / 96.4 | 5.39× | 1.05× | no |
| 20k | word search | 60 | 1.51 / 2.74 / 0.572 | 1.19 / 2.22 / 0.407 | 1.43 / 2.52 / 0.517 | 1.14 / 2.37 / 0.392 | 1.27× | 1.25× | spread |
| 20k | suggest | 60 | 0.294 / 0.366 / 0.235 | 0.181 / 0.234 / 0.118 | 0.301 / 0.371 / 0.209 | 0.197 / 0.25 / 0.122 | 1.63× | 1.53× | no |
| 20k | refusal of a secret | 60 | 0.0583 / 0.106 / 0.0333 | 0.105 / 0.15 / 0.0659 | 0.0515 / 0.0877 / 0.0327 | 0.0976 / 0.147 / 0.052 | 0.56× | 0.53× | spread |
| 20k | write (memory_publish) | 30 | 6.31 / 6.67 / 5.88 | 6.64 / 7.28 / 6.36 | — | — | 0.95× | — | no |
| 20k | refusal of a stale write | 30 | 0.118 / 0.2 / 0.0654 | 0.19 / 0.357 / 0.129 | — | — | 0.62× | — | spread |
| 20k | catch up after a C++ process writes | 30 | 0.904 / 1.13 / 0.756 | 0.645 / 0.973 / 0.48 | — | — | 1.40× | — | spread |
| 20k | catch up, same program writes and reads | 30 | 0.873 / 1.11 / 0.753 | 0.643 / 0.822 / 0.512 | — | — | 1.36× | — | no |
| 20k-compacted | first open, no image (may write one) | 30 | 153 / 163 / 141 | 119 / 149 / 110 | — | — | 1.29× | — | no |
| 20k-compacted | open to first reply (memory_sync) | 30 | 28.5 / 31.1 / 26.2 | 3.43 / 3.94 / 3.11 | 110 / 134 / 103 | 75.8 / 81.7 / 69.4 | 8.31× | 1.45× | no |
| 20k-compacted | open to first word search | 30 | 29.7 / 35.3 / 28.2 | 5.67 / 6.56 / 5.03 | 108 / 115 / 102 | 76.6 / 89.7 / 71.1 | 5.23× | 1.41× | no |
| 20k-compacted | word search | 60 | 1.5 / 3.09 / 0.569 | 1.24 / 2.32 / 0.408 | 1.41 / 3.11 / 0.387 | 1.27 / 2.65 / 0.411 | 1.20× | 1.10× | spread |
| 20k-compacted | suggest | 60 | 0.301 / 0.387 / 0.19 | 0.18 / 0.27 / 0.102 | 0.309 / 0.383 / 0.172 | 0.188 / 0.26 / 0.12 | 1.67× | 1.65× | no |
| 20k-compacted | refusal of a secret | 60 | 0.0676 / 0.107 / 0.0521 | 0.0936 / 0.124 / 0.0481 | 0.0623 / 0.0942 / 0.0343 | 0.118 / 0.16 / 0.0589 | 0.72× | 0.53× | spread |
| 20k-compacted | write (memory_publish) | 30 | 6.13 / 9.08 / 5.4 | 6.45 / 7.18 / 5.65 | — | — | 0.95× | — | no |
| 20k-compacted | refusal of a stale write | 30 | 0.123 / 0.161 / 0.0979 | 0.225 / 0.3 / 0.182 | — | — | 0.55× | — | no |
| 20k-compacted | catch up after a C++ process writes | 30 | 0.838 / 1.15 / 0.708 | 0.703 / 0.905 / 0.545 | — | — | 1.19× | — | no |
| 20k-compacted | catch up, same program writes and reads | 30 | 0.814 / 1.23 / 0.684 | 0.755 / 1.15 / 0.521 | — | — | 1.08× | — | spread |
| 100k | first open, no image (may write one) | 15 | 768 / 818 / 750 | 775 / 816 / 760 | — | — | 0.99× | — | no |
| 100k | open to first reply (memory_sync) | 15 | 138 / 140 / 133 | 6.56 / 7.26 / 6.01 | 545 / 584 / 527 | 562 / 595 / 553 | 21.10× | 0.97× | no |
| 100k | open to first word search | 15 | 142 / 190 / 136 | 12.8 / 16 / 12.1 | 545 / 570 / 538 | 568 / 585 / 558 | 11.10× | 0.96× | no |
| 100k | word search | 60 | 4.55 / 6.52 / 3.49 | 3.46 / 5.55 / 2.33 | 4.22 / 7.31 / 2.87 | 3.41 / 5.41 / 1.82 | 1.31× | 1.24× | spread |
| 100k | suggest | 60 | 1 / 1.1 / 0.876 | 0.432 / 0.54 / 0.088 | 0.98 / 1.08 / 0.882 | 0.491 / 0.581 / 0.209 | 2.33× | 2.00× | no |
| 100k | refusal of a secret | 60 | 0.0586 / 0.0982 / 0.0325 | 0.0963 / 0.145 / 0.0479 | 0.0574 / 0.0975 / 0.0325 | 0.101 / 0.143 / 0.06 | 0.61× | 0.57× | spread |
| 100k | write (memory_publish) | 30 | 6.72 / 9.03 / 6.4 | 7.32 / 9.13 / 6.73 | — | — | 0.92× | — | no |
| 100k | refusal of a stale write | 30 | 0.118 / 0.238 / 0.0902 | 0.369 / 0.677 / 0.299 | — | — | 0.32× | — | spread |
| 100k | catch up after a C++ process writes | 30 | 4.26 / 4.79 / 4.09 | 3.16 / 3.31 / 2.97 | — | — | 1.35× | — | no |
| 100k | catch up, same program writes and reads | 30 | 4.33 / 6.44 / 4.13 | 3.15 / 4.55 / 2.93 | — | — | 1.37× | — | no |
| 100k-compacted | first open, no image (may write one) | 15 | 769 / 851 / 715 | 545 / 585 / 517 | — | — | 1.41× | — | no |
| 100k-compacted | open to first reply (memory_sync) | 15 | 141 / 145 / 133 | 5.97 / 6.36 / 5.15 | 522 / 531 / 505 | 350 / 380 / 343 | 23.61× | 1.49× | no |
| 100k-compacted | open to first word search | 15 | 147 / 153 / 142 | 13.3 / 17.3 / 12.3 | 523 / 561 / 506 | 356 / 402 / 350 | 11.05× | 1.47× | no |
| 100k-compacted | word search | 60 | 3.88 / 5.82 / 0.968 | 3.2 / 4.48 / 0.0884 | 3.78 / 5.31 / 0.946 | 3.23 / 5.93 / 0.0759 | 1.21× | 1.17× | spread |
| 100k-compacted | suggest | 60 | 0.697 / 0.898 / 0.557 | 0.193 / 0.257 / 0.0994 | 0.65 / 0.731 / 0.534 | 0.199 / 0.262 / 0.138 | 3.61× | 3.26× | no |
| 100k-compacted | refusal of a secret | 60 | 0.064 / 0.108 / 0.0511 | 0.0956 / 0.131 / 0.0479 | 0.0624 / 0.0964 / 0.0313 | 0.106 / 0.137 / 0.0592 | 0.67× | 0.59× | spread |
| 100k-compacted | write (memory_publish) | 30 | 6.77 / 7.09 / 6.34 | 7.56 / 7.99 / 7.15 | — | — | 0.90× | — | no |
| 100k-compacted | refusal of a stale write | 30 | 0.127 / 0.252 / 0.0939 | 0.725 / 1.25 / 0.603 | — | — | 0.18× | — | spread |
| 100k-compacted | catch up after a C++ process writes | 30 | 3.76 / 5.46 / 3.52 | 3.39 / 4.31 / 2.91 | — | — | 1.11× | — | no |
| 100k-compacted | catch up, same program writes and reads | 30 | 3.71 / 4.69 / 3.58 | 3.03 / 3.6 / 2.78 | — | — | 1.22× | — | no |

### Over MCP stdin: CPU time, ms (median)

| journal | case | Blood | C++ | Blood no image | C++ no image | Blood ÷ C++ | Blood no image ÷ C++ no image |
|---|---|---:|---:|---:|---:|---:|---:|
| 1k | first open, no image (may write one) | 9.75 | 9.78 | — | — | 1.00× | — |
| 1k | open to first reply (memory_sync) | 2.72 | 1.55 | 7.02 | 6.59 | 1.76× | 1.07× |
| 1k | open to first word search | 6.44 | 5.65 | 10.8 | 10.6 | 1.14× | 1.02× |
| 1k | word search | 0.983 | 0.716 | 1.08 | 0.762 | 1.37× | 1.42× |
| 1k | suggest | 0.0548 | 0.0884 | 0.0708 | 0.1 | 0.62× | 0.70× |
| 1k | refusal of a secret | 0.0279 | 0.0484 | 0.0293 | 0.094 | 0.58× | 0.31× |
| 1k | write (memory_publish) | 1.12 | 1.57 | — | — | 0.72× | — |
| 1k | catch up after a C++ process writes | 0.782 | 0.599 | — | — | 1.30× | — |
| 1k | catch up, same program writes and reads | 0.794 | 0.627 | — | — | 1.27× | — |
| 1k-compacted | first open, no image (may write one) | 9.88 | 8.96 | — | — | 1.10× | — |
| 1k-compacted | open to first reply (memory_sync) | 2.71 | 1.57 | 7.29 | 5.89 | 1.73× | 1.24× |
| 1k-compacted | open to first word search | 3.98 | 2.61 | 8.56 | 6.86 | 1.53× | 1.25× |
| 1k-compacted | word search | 1.02 | 0.751 | 0.948 | 0.787 | 1.36× | 1.21× |
| 1k-compacted | suggest | 0.0724 | 0.0724 | 0.0763 | 0.105 | 1.00× | 0.72× |
| 1k-compacted | refusal of a secret | 0.0414 | 0.0927 | 0.0337 | 0.0741 | 0.45× | 0.45× |
| 1k-compacted | write (memory_publish) | 1.35 | 1.53 | — | — | 0.88× | — |
| 1k-compacted | catch up after a C++ process writes | 0.793 | 0.819 | — | — | 0.97× | — |
| 1k-compacted | catch up, same program writes and reads | 0.771 | 0.631 | — | — | 1.22× | — |
| 20k | first open, no image (may write one) | 135 | 127 | — | — | 1.06× | — |
| 20k | open to first reply (memory_sync) | 27.6 | 2.84 | 106 | 98 | 9.70× | 1.08× |
| 20k | open to first word search | 29.8 | 5.4 | 112 | 105 | 5.53× | 1.07× |
| 20k | word search | 1.42 | 1.1 | 1.35 | 1.08 | 1.29× | 1.24× |
| 20k | suggest | 0.236 | 0.132 | 0.256 | 0.139 | 1.79× | 1.84× |
| 20k | refusal of a secret | 0.0492 | 0.0929 | 0.0439 | 0.0785 | 0.53× | 0.56× |
| 20k | write (memory_publish) | 1.48 | 1.86 | — | — | 0.80× | — |
| 20k | catch up after a C++ process writes | 0.842 | 0.602 | — | — | 1.40× | — |
| 20k | catch up, same program writes and reads | 0.793 | 0.563 | — | — | 1.41× | — |
| 20k-compacted | first open, no image (may write one) | 138 | 103 | — | — | 1.34× | — |
| 20k-compacted | open to first reply (memory_sync) | 27.7 | 3.2 | 107 | 74.4 | 8.65× | 1.44× |
| 20k-compacted | open to first word search | 29 | 5.41 | 106 | 74.7 | 5.36× | 1.42× |
| 20k-compacted | word search | 1.4 | 1.17 | 1.34 | 1.2 | 1.19× | 1.11× |
| 20k-compacted | suggest | 0.281 | 0.153 | 0.285 | 0.171 | 1.84× | 1.66× |
| 20k-compacted | refusal of a secret | 0.0586 | 0.065 | 0.0498 | 0.106 | 0.90× | 0.47× |
| 20k-compacted | write (memory_publish) | 1.37 | 1.86 | — | — | 0.74× | — |
| 20k-compacted | catch up after a C++ process writes | 0.801 | 0.679 | — | — | 1.18× | — |
| 20k-compacted | catch up, same program writes and reads | 0.773 | 0.714 | — | — | 1.08× | — |
| 100k | first open, no image (may write one) | 700 | 705 | — | — | 0.99× | — |
| 100k | open to first reply (memory_sync) | 136 | 6.27 | 540 | 555 | 21.75× | 0.97× |
| 100k | open to first word search | 140 | 12.3 | 540 | 559 | 11.36× | 0.97× |
| 100k | word search | 4.41 | 3.34 | 4.1 | 3.31 | 1.32× | 1.24× |
| 100k | suggest | 0.96 | 0.358 | 0.939 | 0.416 | 2.68× | 2.26× |
| 100k | refusal of a secret | 0.0291 | 0.0531 | 0.0432 | 0.0916 | 0.55× | 0.47× |
| 100k | write (memory_publish) | 2.16 | 3.01 | — | — | 0.72× | — |
| 100k | catch up after a C++ process writes | 4.11 | 3.04 | — | — | 1.35× | — |
| 100k | catch up, same program writes and reads | 4.16 | 3.06 | — | — | 1.36× | — |
| 100k-compacted | first open, no image (may write one) | 698 | 479 | — | — | 1.46× | — |
| 100k-compacted | open to first reply (memory_sync) | 139 | 5.65 | 515 | 345 | 24.65× | 1.49× |
| 100k-compacted | open to first word search | 145 | 12.9 | 516 | 351 | 11.23× | 1.47× |
| 100k-compacted | word search | 3.74 | 3.08 | 3.63 | 3.1 | 1.21× | 1.17× |
| 100k-compacted | suggest | 0.619 | 0.137 | 0.589 | 0.133 | 4.52× | 4.43× |
| 100k-compacted | refusal of a secret | 0.0491 | 0.0615 | 0.0344 | 0.0739 | 0.80× | 0.47× |
| 100k-compacted | write (memory_publish) | 2.09 | 3.86 | — | — | 0.54× | — |
| 100k-compacted | catch up after a C++ process writes | 3.61 | 3.26 | — | — | 1.11× | — |
| 100k-compacted | catch up, same program writes and reads | 3.6 | 2.91 | — | — | 1.24× | — |

### Over MCP stdin: Peak resident memory, MB

| journal | case | Blood | C++ | Blood no image | C++ no image | Blood ÷ C++ | Blood no image ÷ C++ no image |
|---|---|---:|---:|---:|---:|---:|---:|
| 1k | first open, no image (may write one) | 7.82 | 7.59 | — | — | 1.03× | — |
| 1k | open to first reply (memory_sync) | 6.85 | 5.26 | 7.3 | 6.86 | 1.30× | 1.06× |
| 1k | open to first word search | 7.45 | 6.46 | 7.83 | 7.21 | 1.15× | 1.09× |
| 1k | word search | 7.4 | 6.29 | 7.79 | 6.98 | 1.18× | 1.12× |
| 1k | suggest | 6.81 | 5.14 | 7.24 | 6.6 | 1.32× | 1.10× |
| 1k | refusal of a secret | 6.75 | 5.21 | 7.21 | 6.56 | 1.30× | 1.10× |
| 1k | write (memory_publish) | 7.68 | 7.21 | — | — | 1.06× | — |
| 1k | catch up after a C++ process writes | 8.05 | 7.45 | — | — | 1.08× | — |
| 1k | catch up, same program writes and reads | 7.95 | 7.2 | — | — | 1.10× | — |
| 1k-compacted | first open, no image (may write one) | 8.05 | 7.47 | — | — | 1.08× | — |
| 1k-compacted | open to first reply (memory_sync) | 6.89 | 5.36 | 7.53 | 6.76 | 1.29× | 1.11× |
| 1k-compacted | open to first word search | 7.4 | 6.45 | 7.98 | 7.08 | 1.15× | 1.13× |
| 1k-compacted | word search | 7.43 | 6.42 | 8 | 7.02 | 1.16× | 1.14× |
| 1k-compacted | suggest | 6.86 | 5.1 | 7.55 | 6.66 | 1.35× | 1.13× |
| 1k-compacted | refusal of a secret | 6.82 | 5.3 | 7.5 | 6.57 | 1.29× | 1.14× |
| 1k-compacted | write (memory_publish) | 8.04 | 7.1 | — | — | 1.13× | — |
| 1k-compacted | catch up after a C++ process writes | 8.3 | 7.25 | — | — | 1.15× | — |
| 1k-compacted | catch up, same program writes and reads | 8.31 | 7.16 | — | — | 1.16× | — |
| 20k | first open, no image (may write one) | 40.3 | 28.2 | — | — | 1.43× | — |
| 20k | open to first reply (memory_sync) | 31.8 | 8.87 | 32.1 | 26.9 | 3.59× | 1.19× |
| 20k | open to first word search | 32.4 | 16.1 | 33.1 | 27 | 2.01× | 1.23× |
| 20k | word search | 30.7 | 17.4 | 31.3 | 26.8 | 1.76× | 1.17× |
| 20k | suggest | 30 | 8.56 | 30.3 | 26.9 | 3.50× | 1.13× |
| 20k | refusal of a secret | 29.8 | 9.12 | 29.5 | 26.5 | 3.27× | 1.11× |
| 20k | write (memory_publish) | 38.4 | 27.7 | — | — | 1.39× | — |
| 20k | catch up after a C++ process writes | 38.7 | 27.6 | — | — | 1.40× | — |
| 20k | catch up, same program writes and reads | 38.3 | 27.9 | — | — | 1.37× | — |
| 20k-compacted | first open, no image (may write one) | 42.1 | 23.5 | — | — | 1.79× | — |
| 20k-compacted | open to first reply (memory_sync) | 30.6 | 8.74 | 34.2 | 22.9 | 3.51× | 1.50× |
| 20k-compacted | open to first word search | 31 | 13.9 | 35.3 | 22.9 | 2.24× | 1.54× |
| 20k-compacted | word search | 29 | 15.6 | 33.5 | 22.4 | 1.86× | 1.50× |
| 20k-compacted | suggest | 28.6 | 8.37 | 32.4 | 22.7 | 3.42× | 1.43× |
| 20k-compacted | refusal of a secret | 28.4 | 8.91 | 31.8 | 22.5 | 3.19× | 1.41× |
| 20k-compacted | write (memory_publish) | 40.2 | 23.2 | — | — | 1.73× | — |
| 20k-compacted | catch up after a C++ process writes | 40.1 | 23.2 | — | — | 1.73× | — |
| 20k-compacted | catch up, same program writes and reads | 40.4 | 23.2 | — | — | 1.74× | — |
| 100k | first open, no image (may write one) | 167 | 105 | — | — | 1.58× | — |
| 100k | open to first reply (memory_sync) | 130 | 22.4 | 129 | 104 | 5.79× | 1.23× |
| 100k | open to first word search | 128 | 46.9 | 132 | 104 | 2.73× | 1.27× |
| 100k | word search | 126 | 65.3 | 131 | 104 | 1.93× | 1.26× |
| 100k | suggest | 127 | 22.2 | 125 | 104 | 5.71× | 1.20× |
| 100k | refusal of a secret | 125 | 22.3 | 127 | 104 | 5.60× | 1.21× |
| 100k | write (memory_publish) | 166 | 104 | — | — | 1.59× | — |
| 100k | catch up after a C++ process writes | 166 | 104 | — | — | 1.60× | — |
| 100k | catch up, same program writes and reads | 166 | 104 | — | — | 1.59× | — |
| 100k-compacted | first open, no image (may write one) | 178 | 95.3 | — | — | 1.86× | — |
| 100k-compacted | open to first reply (memory_sync) | 121 | 20.2 | 141 | 95.3 | 5.99× | 1.48× |
| 100k-compacted | open to first word search | 121 | 39.1 | 145 | 95.3 | 3.09× | 1.52× |
| 100k-compacted | word search | 121 | 53.9 | 143 | 95.1 | 2.24× | 1.50× |
| 100k-compacted | suggest | 119 | 20.1 | 137 | 95.1 | 5.92× | 1.44× |
| 100k-compacted | refusal of a secret | 120 | 20.4 | 138 | 95 | 5.87× | 1.45× |
| 100k-compacted | write (memory_publish) | 174 | 95.2 | — | — | 1.83× | — |
| 100k-compacted | catch up after a C++ process writes | 173 | 95 | — | — | 1.82× | — |
| 100k-compacted | catch up, same program writes and reads | 176 | 94.9 | — | — | 1.86× | — |

### Over MCP stdin: User-space instructions, millions (median)

| journal | case | Blood | C++ | Blood no image | C++ no image | Blood ÷ C++ | Blood no image ÷ C++ no image |
|---|---|---:|---:|---:|---:|---:|---:|
| 1k | first open, no image (may write one) | 51.9 | 33.1 | — | — | 1.57× | — |
| 1k | open to first reply (memory_sync) | 8.74 | 3.76 | 40.5 | 24.6 | 2.32× | 1.65× |
| 1k | open to first word search | 37.7 | 29.6 | 69.1 | 50.3 | 1.27× | 1.37× |
| 1k | word search | 6.46 | 4.14 | 6.4 | 4.12 | 1.56× | 1.55× |
| 1k | suggest | 0.383 | 0.348 | 0.382 | 0.346 | 1.10× | 1.10× |
| 1k | refusal of a secret | 0.221 | 0.34 | 0.221 | 0.343 | 0.65× | 0.65× |
| 1k-compacted | first open, no image (may write one) | 52.3 | 30.2 | — | — | 1.74× | — |
| 1k-compacted | open to first reply (memory_sync) | 9.3 | 3.75 | 40.9 | 21.8 | 2.48× | 1.88× |
| 1k-compacted | open to first word search | 16.9 | 8.75 | 48.5 | 26.8 | 1.94× | 1.81× |
| 1k-compacted | word search | 6.34 | 4.26 | 6.27 | 4.24 | 1.49× | 1.48× |
| 1k-compacted | suggest | 0.383 | 0.348 | 0.383 | 0.345 | 1.10× | 1.11× |
| 1k-compacted | refusal of a secret | 0.221 | 0.34 | 0.221 | 0.437 | 0.65× | 0.51× |
| 20k | first open, no image (may write one) | 879 | 502 | — | — | 1.75× | — |
| 20k | open to first reply (memory_sync) | 124 | 5.22 | 720 | 381 | 23.71× | 1.89× |
| 20k | open to first word search | 133 | 12.7 | 729 | 388 | 10.44× | 1.88× |
| 20k | word search | 8.94 | 6.42 | 8.99 | 6.45 | 1.39× | 1.39× |
| 20k | suggest | 1.57 | 0.535 | 1.57 | 0.533 | 2.94× | 2.95× |
| 20k | refusal of a secret | 0.221 | 0.34 | 0.221 | 0.34 | 0.65× | 0.65× |
| 20k-compacted | first open, no image (may write one) | 791 | 417 | — | — | 1.89× | — |
| 20k-compacted | open to first reply (memory_sync) | 117 | 5.23 | 646 | 295 | 22.33× | 2.19× |
| 20k-compacted | open to first word search | 129 | 14.8 | 658 | 304 | 8.70× | 2.16× |
| 20k-compacted | word search | 7.51 | 5.25 | 7.47 | 5.27 | 1.43× | 1.42× |
| 20k-compacted | suggest | 1.42 | 0.474 | 1.42 | 0.47 | 2.99× | 3.01× |
| 20k-compacted | refusal of a secret | 0.221 | 0.34 | 0.221 | 0.438 | 0.65× | 0.51× |
| 100k | first open, no image (may write one) | 4.45e+03 | 2.68e+03 | — | — | 1.66× | — |
| 100k | open to first reply (memory_sync) | 616 | 11.5 | 3.68e+03 | 2.09e+03 | 53.43× | 1.76× |
| 100k | open to first word search | 636 | 26.9 | 3.7e+03 | 2.1e+03 | 23.59× | 1.76× |
| 100k | word search | 20.4 | 14.1 | 20.7 | 14.1 | 1.45× | 1.47× |
| 100k | suggest | 6.74 | 1.22 | 6.74 | 1.22 | 5.53× | 5.54× |
| 100k | refusal of a secret | 0.221 | 0.34 | 0.221 | 0.34 | 0.65× | 0.65× |
| 100k-compacted | first open, no image (may write one) | 3.91e+03 | 2.05e+03 | — | — | 1.91× | — |
| 100k-compacted | open to first reply (memory_sync) | 580 | 11.8 | 3.21e+03 | 1.44e+03 | 49.25× | 2.22× |
| 100k-compacted | open to first word search | 604 | 32.9 | 3.23e+03 | 1.46e+03 | 18.34× | 2.21× |
| 100k-compacted | word search | 23.4 | 17.7 | 23.5 | 17.9 | 1.32× | 1.31× |
| 100k-compacted | suggest | 5.23 | 0.512 | 5.23 | 0.51 | 10.21× | 10.25× |
| 100k-compacted | refusal of a secret | 0.221 | 0.34 | 0.221 | 0.438 | 0.65× | 0.51× |

### Engine only, through the stdin search drivers: wall time, ms (median / p95 / min)

| journal | case | n | Blood | C++ no image | Blood ÷ C++ no image | noisy |
|---|---|---:|---:|---:|---:|---|
| 1k-vec | vector search: per query | 30 | 0.0338 / 0.049 / 0.03 | 0.0394 / 0.0569 / 0.0362 | 0.86× | no |
| 1k-vec | vector search: open and index | 30 | 13.2 / 14.7 / 12.5 | 14.5 / 18.9 / 13.7 | 0.91× | no |
| 1k-vec | words + vector search: per query | 30 | 0.865 / 1.07 / 0.829 | 0.648 / 0.73 / 0.619 | 1.33× | no |
| 1k-vec | words + vector search: open and index | 30 | 13.1 / 14 / 12.4 | 14.2 / 18.6 / 13.7 | 0.92× | no |
| 1k-vec | recall: per query | 30 | 1.02 / 1.09 / 0.986 | 0.856 / 1 / 0.781 | 1.19× | no |
| 1k-vec | recall: open and index | 30 | 13.1 / 14.6 / 12.5 | 14.3 / 17.7 / 13.6 | 0.92× | no |
| 1k-vec-compacted | vector search: per query | 30 | 0.0327 / 0.054 / 0.0293 | 0.0386 / 0.0587 / 0.0347 | 0.85× | spread |
| 1k-vec-compacted | vector search: open and index | 30 | 7.17 / 9.29 / 6.83 | 5.51 / 7.58 / 5.18 | 1.30× | no |
| 1k-vec-compacted | words + vector search: per query | 30 | 1.14 / 1.25 / 1.08 | 0.846 / 0.932 / 0.795 | 1.35× | no |
| 1k-vec-compacted | words + vector search: open and index | 30 | 7.22 / 7.98 / 6.85 | 5.45 / 6.46 / 5.12 | 1.32× | no |
| 1k-vec-compacted | recall: per query | 30 | 1.24 / 1.37 / 1.21 | 1.03 / 1.16 / 0.984 | 1.20× | no |
| 1k-vec-compacted | recall: open and index | 30 | 7.12 / 8.06 / 6.81 | 5.44 / 6.84 / 5.07 | 1.31× | no |
| 20k-vec | vector search: per query | 30 | 0.775 / 0.994 / 0.735 | 0.753 / 0.803 / 0.708 | 1.03× | no |
| 20k-vec | vector search: open and index | 30 | 241 / 289 / 236 | 259 / 275 / 249 | 0.93× | no |
| 20k-vec | words + vector search: per query | 30 | 2.21 / 2.33 / 2.13 | 2.02 / 2.22 / 1.94 | 1.09× | no |
| 20k-vec | words + vector search: open and index | 30 | 242 / 257 / 237 | 259 / 271 / 252 | 0.93× | no |
| 20k-vec | recall: per query | 30 | 2.54 / 3.05 / 2.44 | 1.8 / 2.57 / 1.72 | 1.41× | no |
| 20k-vec | recall: open and index | 30 | 242 / 278 / 238 | 261 / 340 / 252 | 0.93× | no |
| 20k-vec-compacted | vector search: per query | 30 | 0.728 / 0.801 / 0.663 | 0.683 / 0.736 / 0.653 | 1.07× | no |
| 20k-vec-compacted | vector search: open and index | 30 | 113 / 118 / 111 | 71.8 / 73.8 / 69.7 | 1.58× | no |
| 20k-vec-compacted | words + vector search: per query | 30 | 1.84 / 2.04 / 1.77 | 1.65 / 2 / 1.59 | 1.11× | no |
| 20k-vec-compacted | words + vector search: open and index | 30 | 113 / 121 / 111 | 72 / 89.3 / 68.5 | 1.58× | no |
| 20k-vec-compacted | recall: per query | 30 | 2.12 / 2.22 / 2.03 | 1.53 / 1.91 / 1.48 | 1.39× | no |
| 20k-vec-compacted | recall: open and index | 30 | 113 / 123 / 110 | 71.7 / 91.2 / 69.8 | 1.58× | no |
| 100k-vec | vector search: per query | 15 | 4.34 / 4.66 / 4.23 | 3.71 / 4.48 / 3.61 | 1.17× | no |
| 100k-vec | vector search: open and index | 15 | 1.24e+03 / 1.3e+03 / 1.22e+03 | 1.43e+03 / 1.54e+03 / 1.39e+03 | 0.87× | no |
| 100k-vec | words + vector search: per query | 15 | 7.47 / 9.16 / 7.24 | 6.58 / 6.73 / 6.5 | 1.13× | no |
| 100k-vec | words + vector search: open and index | 15 | 1.24e+03 / 1.3e+03 / 1.22e+03 | 1.46e+03 / 1.86e+03 / 1.41e+03 | 0.85× | no |
| 100k-vec | recall: per query | 15 | 7.82 / 10.1 / 7.55 | 4.6 / 5.37 / 4.52 | 1.70× | no |
| 100k-vec | recall: open and index | 15 | 1.25e+03 / 1.34e+03 / 1.22e+03 | 1.44e+03 / 1.56e+03 / 1.41e+03 | 0.86× | no |
| 100k-vec-compacted | vector search: per query | 15 | 4.04 / 4.99 / 3.89 | 3.53 / 3.63 / 3.45 | 1.14× | no |
| 100k-vec-compacted | vector search: open and index | 15 | 592 / 682 / 579 | 381 / 396 / 352 | 1.55× | no |
| 100k-vec-compacted | words + vector search: per query | 15 | 8.45 / 8.6 / 8.09 | 8.1 / 9.73 / 7.71 | 1.04× | no |
| 100k-vec-compacted | words + vector search: open and index | 15 | 604 / 673 / 588 | 390 / 435 / 378 | 1.55× | no |
| 100k-vec-compacted | recall: per query | 15 | 8.75 / 8.99 / 8.5 | 5.98 / 6.89 / 5.77 | 1.46× | no |
| 100k-vec-compacted | recall: open and index | 15 | 609 / 665 / 597 | 388 / 466 / 377 | 1.57× | no |

### Load for each part

| part | before | after | worst | attempts |
|---|---:|---:|---:|---:|
| 1k | 2.0 | 2.0 | 2.0 | 1 |
| 1k-compacted | 2.0 | 2.0 | 2.0 | 1 |
| 1k-vec | 2.0 | 2.0 | 2.0 | 1 |
| 1k-vec-compacted | 2.0 | 2.0 | 2.0 | 1 |
| 20k | 2.0 | 2.7 | 2.9 | 1 |
| 20k-compacted | 2.5 | 3.0 | 3.0 | 1 |
| 20k-vec | 2.3 | 2.5 | 2.5 | 1 |
| 20k-vec-compacted | 2.5 | 2.3 | 2.5 | 1 |
| 100k | 2.3 | 2.0 | 2.5 | 1 |
| 100k-compacted | 2.0 | 2.3 | 2.7 | 1 |
| 100k-vec | 2.1 | 1.8 | 2.5 | 2 |
| 100k-vec-compacted | 1.8 | 2.1 | 2.1 | 1 |

### Journals and programs

| journal | bytes | C++ image bytes | Blood image bytes | images identical |
|---|---:|---:|---:|---|
| 1k | 227,007 | 407,296 | 407,296 | yes |
| 1k-compacted | 311,552 | 397,888 | 397,888 | yes |
| 1k-vec | 1,928,105 | — | — | — |
| 1k-vec-compacted | 1,240,462 | — | — | — |
| 20k | 4,589,408 | 6,941,632 | 6,941,632 | yes |
| 20k-compacted | 4,596,480 | 6,215,680 | 6,215,680 | yes |
| 20k-vec | 38,483,354 | — | — | — |
| 20k-vec-compacted | 12,401,212 | — | — | — |
| 100k | 23,118,393 | 34,237,952 | 34,237,952 | yes |
| 100k-compacted | 22,945,619 | 30,483,136 | 30,483,136 | yes |
| 100k-vec | 192,282,969 | — | — | — |
| 100k-vec-compacted | 61,822,586 | — | — | — |

| program | bytes as built | bytes stripped |
|---|---:|---:|
| C++ agent | 2,735,712 | 2,735,712 |
| Blood agent | 817,480 | 817,480 |
