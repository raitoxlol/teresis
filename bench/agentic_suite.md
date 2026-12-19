# Large-scale agentic memory benchmark

`bench/agentic_suite.py` measures long-horizon agentic memory workloads at 50,000 and 250,000 records on a local filesystem, comparing the optimized native mmap v1 engine against pre-optimization `main`, the unified PR #136 base, a tuned SQLite FTS5 + BLAS dense baseline, and pure-Python `teresis.MemoryStore`.

## Design & fairness rules

- **Same corpus and seed (`20260419`)** across every backend: multi-session coding, research, and assistant histories; Zipf-distributed vocabulary (4,000 technical/domain tokens); keyed-fact revisions (~8% of records supersede an earlier key); derivation chains (~10% of records carry `DERIVES` / `SUPPORTS` evidence); session turns; and 100 planted long-tail needle memories with unique rare tokens.
- **384-dimensional embeddings** generated deterministically per record and query (100% normalized cluster + noise vectors; needle queries share cluster similarity with their target).
- **Skewed query distribution** (300 queries = 100 head + 100 body + 100 tail/needle). Every backend verifies `needle_recall_at_10` to ensure latency gains do not trade away recall.
- **Same durability** during interleaved mutations (`fdatasync` / `F_FULLFSYNC` per commit on native mmap; `WAL` + `PRAGMA synchronous=FULL` per commit on SQLite). Initial bulk seeding is timed separately.
- **Cold and warm page cache:** cold trials evict file pages via `posix_fadvise(POSIX_FADV_DONTNEED)` after `fsync`, then time fresh open plus first lexical/hybrid recall.
- **Isolated subprocesses and per-process RSS:** each backend runs in its own worker subprocess; both total writer+query peak RSS (`VmHWM`) and clean reopened reader peak RSS (`VmHWM` in a separate child process) are reported.
- **No benchmark-tuned constants:** engine thresholds and scoring formulas are unchanged across all tests, benchmarks, and offline quality evaluations (LoCoMo10, RULER, Corrections).

## Hardware & environment

- Architecture: `x86_64`, Intel Core i5-8259U @ 2.30 GHz (4 cores / 8 logical CPUs)
- Memory: 31.1 GiB RAM
- OS / compiler: Linux 7.2, GCC 16 (`-std=c++20 -O3`, runtime AVX2 / SSE4.2 dispatch), Python 3.12
- Storage: local Btrfs filesystem for `agentic_suite.py`; `tmpfs` for `native_scale.cpp` and `mmap_multireader.py` tmpfs trials
- ARM64 / Apple Silicon hardware timings were not measured on this machine; ARM64 NEON / DotProd / CRC32C paths are tested by CI.

## Reproduce

```sh
# 1. Build the native extension
TERESIS_BUILD_MMAP=1 python -m pip install -e .

# 2. Run 50k and 250k Btrfs suites (cold + warm + interleaved + concurrency)
PYTHONPATH=src python bench/agentic_suite.py \
  --scale 50000 250000 --seed 20260419 \
  --backends native-opt native-opt-list sqlite-fts5 \
  --fixture-dir /tmp/teresis-bench-fixtures \
  --work-dir ./bench-work \
  --cold \
  --out ./agentic_results.json

# 3. Pure-Python Teresis baseline at 50k (stratified 60-query cap: 20 head / 20 body / 20 tail)
PYTHONPATH=src python bench/agentic_suite.py \
  --scale 50000 --seed 20260419 \
  --backends teresis-python --python-query-cap 60 \
  --fixture-dir /tmp/teresis-bench-fixtures \
  --work-dir ./bench-work \
  --cold \
  --out ./agentic_50k_py.json
```

Pass `--alt-module name=/path/to/dir` pointing at a compiled `_mmap_native*.so` from an earlier commit (e.g., `origin/main` or the unified PR #136 base) to run direct before/after comparisons on the exact same fixture.

## Follow-up: indexing and recall against `5c5959a`

A `gprof` sample of a 50k session (ingest, replay, checkpoint, mixed recall
and shared readers) attributed 13.8% of sampled CPU time to 2.39 million
Porter calls. The new matcher indexes suffix rules by last byte at compile
time. It still checks the entire suffix, selects the longest match, and runs
the same steps in order. No corpus words, query results or stems are cached.

Single paired observations on the x86-64 system below. Both builds use lists.
Each row includes 1,500 mixed operations on Btrfs. At **1,500 and 10,000 records** the
initial load and checkpoint also ran on Btrfs with the normal two flushes per
write. At **50k and 250k**, initial load and checkpoint ran on tmpfs before
copy and sync to Btrfs. Do not compare ingest rates across those boundaries.

| Records / seed | Ingest s | Hybrid p50 ms | Hybrid p95 ms | Mixed ops/s | Mutation p50 ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1,500 / 73191 | 10.21 → 9.91 | 2.53 → 1.90 | 3.98 → 3.22 | 460 → 386 | 6.57 → 10.10 |
| 1,500 / 28411 | 10.45 → 9.88 | 2.72 → 2.13 | 3.87 → 3.83 | 386 → 482 | 6.61 → 6.13 |
| 10k / 918273 | 157.70 → 100.17 | 7.86 → 4.66 | 13.29 → 7.35 | 173 → 235 | 13.19 → 13.20 |
| 50k / 73191 | 4.16 → 3.66 | 7.53 → 6.33 | 10.38 → 8.60 | 224 → 262 | 6.72 → 6.53 |
| 50k / 28411 | 4.98 → 3.67 | 9.23 → 6.28 | 15.83 → 9.18 | 201 → 191 | 6.21 → 6.31 |
| 250k / 20260419 | 21.35 → 21.86 | 31.28 → 23.07 | 48.22 → 42.95 | 83 → 95 | 6.29 → 6.32 |

All twelve runs found 100/100 lexical and hybrid needles. The additional
10k disk trial overlapped offline quality validation. Its large ingest spread
is not evidence of a faster sync protocol; the protocol did not change.
At 250k the unchanged
dense path also varied (17.33 → 13.08 ms median), so the full hybrid change
cannot be attributed to suffix dispatch. No reliable write, checkpoint or
RSS gain. A rejected Linux block-cloning experiment increased the two small
durable checkpoint times from 12.6 ms to 25–32 ms. Neither that experiment
nor reuse of live document counts at checkpoint is in the final change.

To repeat, set `BEFORE` and `AFTER` to separate directories containing the
compiled modules. Use a Btrfs working directory. Reverse the backend order
for seeds 28411 and 918273. Run each row with its record count and seed;
omit `--seed-dir` for the 1,500- and 10,000-record rows.

```sh
OPENBLAS_NUM_THREADS=1 PYTHONPATH=src python bench/agentic_suite.py \
  --scale 50000 --seed 73191 --backends before after \
  --alt-module before="$BEFORE" --alt-module after="$AFTER" \
  --fixture-dir /tmp/teresis-bench-fixtures --work-dir ./bench-work \
  --seed-dir /dev/shm/teresis-seed --cold --out paired.json
```

## Follow-up: checkpoint memory, open time and batched reads

The original tables below describe `6b85811`. For this follow-up, build that
revision's extension separately and pass its directory as `BEFORE`. Both runs
use Python lists, identical fixtures and the same flush protocol. The seed and
initial checkpoint are on **tmpfs**, not durable disk timings. The suite copies
and syncs the store to Btrfs before opens, queries and interleaved writes.

```sh
OPENBLAS_NUM_THREADS=1 PYTHONPATH=src python bench/agentic_suite.py \
  --scale 50000 250000 --seed 20260419 --backends native-before native-opt-list \
  --alt-module native-before="$BEFORE" --fixture-dir /tmp/teresis-bench-fixtures \
  --seed-dir /dev/shm/teresis-seed --work-dir ./bench-work --cold --out compare.json
```

| Metric (before → after) | 50k | 250k |
| --- | ---: | ---: |
| Writer + queries peak RSS, MiB | 340 → 277 | 1,519 → 1,080 |
| Warm open p50, ms | 10.95 → 8.73 | 53.98 → 42.49 |
| Cold open, ms (advisory eviction) | 69 → 64 | 274 → 169 |
| Seed ingest, seconds | 6.74 → 6.18 | 28.20 → 34.62 |
| Seed checkpoint, ms | 163 → 132 | 910 → 669 |
| Hybrid p50, ms | 11.18 → 8.96 | 27.66 → 28.20 |
| Durable mutation p50, ms | 6.76 → 6.70 | 6.50 → 6.45 |
| Mixed ops/s | 164.6 → 165.7 | 73.2 → 73.9 |
| Eight threads, individual gets/s | 99,290 → 78,375 | 101,491 → 110,089 |

One run per configuration, baseline first, with other validation jobs active.
Do not infer a durable-write improvement or a reliable cold-start speedup.
Ingest and hybrid latency got worse at 250k. All runs retrieved 100/100 needles
for lexical and hybrid queries. On the new build, eight threads fetching the
same IDs in groups of ten reached 298,297 and 445,371 **nodes**/s respectively.
This requires `get_many`; individual calls do not get that throughput.

Linux drops the writer's old mapping pages before checking the replacement.
This is not a reduction in system page cache or a limit on live ingest memory.
In the separate 1M tmpfs `native_scale` run peak RSS was 1,252 MiB (previously
2,055 MiB); loaded-run checkpoint time was 3,036 ms versus 1,758 ms originally.
Repeating both 1M binaries sequentially after validation finished gave
2,055 → 1,252 MiB RSS, 135 → 112 ms checkpointed open and 1,467 → 1,472 ms
checkpoint time. Replay slowed from 2,093 to 2,373 ms and median hybrid from
141 to 150 ms. These single runs do not establish a checkpoint speedup.

## Results: 50,000 records (Btrfs, seed 20260419)

| Metric | `native-opt` (this PR, buffer) | `native-opt-list` (this PR, list) | `native-unified` (`18a8392`, PR #136) | `native-main` (`953d27c`) | `sqlite-fts5` (WAL+FULL+BLAS) | `teresis-python` (60q cap) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Ingest (ms) | 4,443.8 | 4,200.5 | 4,638.5 | 4,482.9 | 7,391.1 | 204,461.1 |
| Checkpoint (ms) | 140.7 | 107.7 | 199.9 | 133.7 | 176.8 | — |
| On-disk size (MiB) | **82.79** | **82.79** | 91.61 | 91.02 | 83.54 | 161.93 |
| Cold open / 1st lex (ms) | 44.79 / **10.76** | 41.87 / **11.71** | 46.45 / 74.44 | 45.28 / 95.17 | **0.81** / 147.94 | 4.95 / 4,005.83 |
| Warm open p50 (ms) | 9.68 | 11.84 | 14.09 | 13.53 | **1.08** | **0.81** |
| Lexical p50 / p95 / p99 (ms) | **5.67 / 9.95 / 12.73** | **5.22 / 8.49 / 10.75** | 62.68 / 117.87 / 251.86 | 71.75 / 112.56 / 153.50 | 98.80 / 178.61 / 206.13 | 1,142.3 / 2,979.6 / 3,583.0 |
| Lexical head / body / tail p50 (ms) | 6.98 / 4.53 / 4.35 | 5.83 / 5.62 / 4.31 | 61.92 / 62.78 / 66.37 | 78.49 / 79.06 / 60.25 | 104.91 / 115.72 / 53.57 | 1,256.6 / 1,258.3 / 465.3 |
| Dense 384d p50 / p95 (ms) | **2.39 / 3.24** | **2.36 / 3.05** | 6.87 / 10.18 | 6.91 / 8.75 | 16.75 / 77.29 | — |
| Hybrid p50 / p95 / p99 (ms) | **8.16 / 13.68 / 15.31** | **7.62 / 11.10 / 14.69** | 70.11 / 126.38 / 170.14 | 79.17 / 114.99 / 160.07 | 124.65 / 243.47 / 291.03 | — |
| Point `get` / `lookup` / `context` p50 (µs) | 2.0 / 1.7 / 3.3 | 2.0 / 1.9 / 3.4 | 4.9 / 4.5 / 6.8 | **1.5 / 1.3 / 2.4** | 12.4 / 8.6 / 20.7 | 25.3 / 8.2 / — |
| Interleaved 1,500 ops/s (full fsync) | **210.5** | **210.9** | 14.5 | 61.4 | 18.9 | 0.7 (44 ops) |
| Interleaved mutation p50 (ms) | 6.34 | 6.35 | 8.33 | **6.23** | 10.87 | 17.44 |
| Shared-handle MT lexical QPS (1/2/4/8T) | **114 / 228 / 413 / 563** | 135 / 192 / 268 / 390 | 9.1 / 6.0 / 8.5 / 8.3 | 31.9 / 30.6 / 30.1 / 28.9 | 16.4 / 32.4 / 39.5 / 41.6¹ | — |
| 4 readers + 1 writer MP | **4/4 (1,188 QPS)** | **4/4 (1,016 QPS)** | 4/4 (67.4 QPS) | 0/4 denied | 4/4 (96.6 QPS) | — |
| Writer+query Peak RSS (MiB) | 344.4 | 342.6 | 376.4 | 349.8 | **229.1** | 232.6 |
| Clean reader Peak RSS (MiB) | **123.0** | **123.1** | 129.0 | 222.2 | 129.8 | — |
| Needle recall@10 (lex / hyb) | **100/100 / 100/100** | **100/100 / 100/100** | 100/100 / 100/100 | 100/100 / 100/100 | 100/100 / 100/100 | 20/20 / — |

¹ SQLite cannot share one connection concurrently across threads; `sqlite-fts5` opens one read-only WAL connection per thread.

## Results: 250,000 records (Btrfs, seed 20260419)

`teresis-python` is omitted at 250,000 records because lexical recall already exceeded 1.1 s/query at 50,000 records.

| Metric | `native-opt` (this PR, buffer) | `native-opt-list` (this PR, list) | `native-unified` (`18a8392`, PR #136) | `native-main` (`953d27c`) | `sqlite-fts5` (WAL+FULL+BLAS) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ingest (ms) | 32,819.6 | 24,571.2 | 26,002.8 | **20,973.7** | 37,949.8 |
| Checkpoint (ms) | 882.9 | 769.5 | 1,086.8 | **494.3** | 840.6 |
| On-disk size (MiB) | 415.42 | 415.42 | 459.97 | 456.99 | **404.10** |
| Cold open / 1st lex (ms) | 484.4 / **20.6** | 224.1 / **18.1** | 311.8 / 573.6 | 270.4 / 569.9 | **0.54** / 653.1 |
| Warm open p50 (ms) | 68.5 | 50.5 | 73.8 | 73.6 | **2.82** |
| Lexical p50 / p95 / p99 (ms) | **16.5 / 32.8 / 39.2** | **11.6 / 18.1 / 22.8** | 369.4 / 492.6 / 557.2 | 406.4 / 528.7 / 578.9 | 285.8 / 424.7 / 487.2 |
| Lexical head / body / tail p50 (ms) | 21.2 / 18.2 / 10.0 | 13.5 / 10.5 / 7.7 | 400.2 / 374.7 / 295.3 | 450.2 / 421.0 / 344.0 | 342.2 / 274.0 / 148.8 |
| Dense 384d p50 / p95 / p99 (ms) | **19.2 / 24.9 / 32.3** | **13.1 / 17.8 / 19.2** | 35.6 / 47.0 / 52.0 | 33.9 / 38.7 / 43.9 | 47.1 / 129.1 / 130.7 |
| Hybrid p50 / p95 / p99 (ms) | **35.1 / 54.1 / 68.9** | **25.6 / 33.5 / 39.1** | 415.0 / 533.0 / 624.3 | 444.0 / 566.6 / 610.0 | 339.7 / 540.6 / 609.4 |
| Point `get` / `lookup` / `context` p50 (µs) | 2.8 / 1.6 / 3.7 | 1.9 / 1.5 / 3.3 | 3.0 / 3.6 / 4.8 | **1.6 / 1.1 / 2.4** | 12.6 / 7.4 / 19.3 |
| Interleaved 1,500 ops/s (full fsync) | **64.2** | **80.7** | 4.0 | 14.4 | 6.6 |
| Interleaved mutation p50 (ms) | 23.82 | 13.16 | 12.63 | 12.80 | **10.49** |
| Shared-handle MT lexical QPS (1/2/4/8T) | **69 / 111 / 189 / 214** | **75 / 123 / 194 / 247** | 1.7 / 1.7 / 1.7 / 1.7 | 6.1 / 6.8 / 6.0 / 6.3 | 2.3 / 4.2 / 7.6 / 10.0 |
| 4 readers + 1 writer MP | **4/4 (435 QPS)** | **4/4 (440 QPS)** | 4/4 (6.0 QPS) | 0/4 denied | 4/4 (6.2 QPS) |
| Writer+query Peak RSS (MiB) | 1,307.7 | 1,351.6 | 1,679.1 | 1,523.2 | **934.1** |
| Clean reader Peak RSS (MiB) | **463.1** | **462.4** | 504.8 | 973.7 | 496.8 |
| Needle recall@10 (lex / hyb) | **100/100 / 100/100** | **100/100 / 100/100** | 100/100 / 100/100 | 100/100 / 100/100 | 100/100 / 100/100 |

Note on 250k `native-opt` vs `native-opt-list`: `native-opt` ran immediately after fixture generation on a TDP-limited 4-core mobile CPU, showing thermal frequency throttling across even vector-free calls (`warm_open` 68.5 vs 50.5 ms, `lexical_all` 16.5 vs 11.6 ms). In an isolated warm-CPU comparison of multi-vector calls (`2,000 × 8 × 384` `add` and `32 × 384` `search`), contiguous 2D `float32` buffer inputs are **1.19× faster** than Python `list[list[float]]` (`129.35 ms vs 153.52 ms` on `add`; `20.04 ms vs 23.79 ms` on `search`) while eliminating the per-element Python float-unboxing copy.

## Existing repo scale & concurrency benchmarks

### `bench/native_scale.cpp` (tmpfs, portable `-O3 -std=c++20`, 2 × 384d vectors/record)

| Records | Replay open (ms) | Checkpoint (ms) | Checkpointed open (ms) | Dense p50/p95 (ms) | Hybrid p50/p95 (ms) | Lexical p50/p95 (ms) | Process Peak RSS (MiB) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 50,000 | 96.70 | 57.27 | 6.79 | 6.40 / 6.73 | 6.47 / 7.07 | 0.01 / 0.02 | 110.08 |
| 250,000 | 501.55 | 317.82 | 37.16 | 44.66 / 59.89 | 48.41 / 60.19 | 0.02 / 0.02 | 519.12 |
| 500,000 | 996.61 | 639.81 | 72.46 | 69.17 / 90.92 | 70.46 / 86.03 | 0.02 / 0.02 | 1,032.23 |
| 1,000,000 | 2,449.09 | 1,758.06 | 158.00 | 144.91 / 187.24 | 151.51 / 171.35 | 0.02 / 0.02 | 2,055.23 |

Compared against the `bench/native_scale.md` baseline on `origin/main` at 1,000,000 records: replay open dropped `5,017.4 → 2,449.1 ms` (2.05×), checkpointed open `189.7 → 158.0 ms` (1.20×), dense p50 `230.9 → 144.9 ms` (1.59×), hybrid p50 `303.6 → 151.5 ms` (2.00×), and single-term lexical p50 `41.54 → 0.02 ms` (>2,000× by replacing full-corpus scans with `TRSREAD3` precomputed document frequencies and sparse touched-doc accumulators).

### `bench/mmap_multireader.py` (50,000 records, 4 reader processes + 1 writer)

- **tmpfs:** open median `4.54 ms`, first write+read `1.37 ms`, steady write+read `0.022 ms`, **4/4 readers**, `818,163 ops/s` (3.86 µs median per-reader latency).
- **Btrfs:** open median `4.00 ms`, first write+read `6.72 ms`, steady write+read `6.08 ms`, **4/4 readers**, `591,700 ops/s` (5.34 µs median per-reader latency).

### Direct C++ shared-handle scaling (50,000 records, tmpfs)

- Shared-handle lexical recall: `1,050 QPS` (1T) → `2,087` (2T) → `2,849` (4T) → **`3,765 QPS` (8T)**.
- Shared-handle point `get()`: `563k ops/s` (1T) → `1.06M` (2T) → `1.43M` (4T) → **`2.04M ops/s` (8T)**.

## Offline retrieval quality parity (zero regression)

Measured offline under `unshare -Urn` with `HF_HUB_OFFLINE=1` via `bench/mmap_engine.py mmap ... --checkpoint-every 64`:

| Suite | `origin/main` / PR #136 | This PR |
| --- | --- | --- |
| LoCoMo10 overall top-5 | 1,169 / 1,536 (all_hits 961) | **1,169 / 1,536** (all_hits 961, p50 11.9 ms) |
| LoCoMo10 held-out (c5–c9) | 581 / 776 | **581 / 776** |
| LoCoMo10 dev ablations (c0–c4) | hybrid 588 / lexical 545 / maxsim 424 | **hybrid 588 / lexical 545 / maxsim 424** |
| RULER QA1 (197K) | 99 / 100 | **99 / 100** (p50 12.1 ms, p95 16.3 ms) |
| RULER QA2 (421K) | 67 / 100 | **67 / 100** (p50 17.1 ms, p95 25.2 ms) |
| Corrections (main / downstream / h1 / h2) | 29/30, 15/15, 17/20, 13/17 | **29/30, 15/15, 17/20, 13/17** |

## Where Teresis does not win & known limitations

- **Warm/cold open latency:** SQLite opens lazily page-by-page (`0.8–2.8 ms`), whereas Teresis CRC32C-verifies the entire checkpointed file on open (`9.7–68.5 ms` warm, `42–484 ms` cold at 50k–250k). Total cold time-to-first-recall (`cold_open + cold_first_lexical`) is still faster on Teresis because SQLite faults FTS5 posting b-tree pages during its first query (`148–653 ms`).
- **Writer Peak RSS & temporary checkpoint space:** During bulk ingest before `checkpoint()`, Teresis keeps an uncheckpointed in-memory posting map (`344 MiB` at 50k, `1,308 MiB` at 250k vs SQLite `229 MiB` / `934 MiB`), and `checkpoint()` stages a full `.pending` copy before atomic rename (visible in `native_scale.cpp` 1M Peak RSS: `2,055 MiB` vs `1,422 MiB` before PR #136). Steady-state reopened readers are much smaller (`123 MiB` at 50k, `462 MiB` at 250k — 2.1× smaller than `origin/main`'s `974 MiB` and smaller than SQLite+BLAS's `497 MiB`).
- **On-disk size at 250k:** SQLite FTS5 is 2.7% smaller (`404.1 MiB` vs `415.4 MiB`), though `TRSREAD3` packed 8-byte postings reduced Teresis disk size by 9.1–9.7% vs `origin/main` and PR #136.
- **Single-write durable commit latency on Btrfs:** Teresis issues two `fdatasync`s per frame (payload before commit marker, then commit marker) to guarantee torn-write detection without a separate WAL (`13.2–23.8 ms` p50 at 250k vs SQLite WAL single-fsync `10.5 ms`).
- **Python GIL contention on sub-microsecond point reads:** Releasing the GIL around `get()` / `lookup()` lets recall scale to `4.95×` at 8 threads, but for ~2 µs point calls from Python threads, GIL drop/reacquire bouncing reduces 8-thread Python point-read throughput (`378–530k → 123k ops/s`), whereas C++ threads on the same handle scale cleanly to `2.04M ops/s`.
- **Linear dense scan:** Dense MaxSim scans all active int8 vectors with no ANN index (~2.4 ms at 50k, ~13–19 ms at 250k, ~145 ms at 1M records).
- **Point-read overhead vs single-process `origin/main`:** Checking the atomic file-size / generation header and acquiring a cache-line-striped read slot adds ~0.4–0.9 µs per `get()`/`lookup()` (`2.0 µs` vs `1.5 µs` on single-process `origin/main`), buying multi-reader concurrency and live tail following.
