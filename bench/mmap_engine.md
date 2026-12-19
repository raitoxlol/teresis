# Experimental mmap engine vs. main SQLite

## Concurrent v1 checkpoint follow-up

`mmap_multireader.py` compares `c09f490` with the delta-backed engine. One
warm-cache run used Linux x86-64, 8 logical CPUs (4 cores / 8 threads), and
local Btrfs. The 50,000-record fixture was built on tmpfs, then copied and
synced to Btrfs before timing. Both versions used the same logical fixture and
benchmark. The candidate file was 37.08 MB versus 36.28 MB for `c09f490`,
because the new index stores key/session directories, outgoing offsets and
document statistics.

| Measurement | `c09f490` | Delta-backed v1 |
| --- | ---: | ---: |
| Open, median of 12, Btrfs | 5.391 ms | 5.603 ms |
| Open, median of 12, tmpfs | 6.259 ms | 6.205 ms |
| First add → lookup → get → resume, median of 3, Btrfs | 52.466 ms | 6.901 ms |
| Steady add → lookup → get → resume, median of 150, Btrfs | 6.144 ms | 6.259 ms |
| First add → lookup → get → resume, median of 3, tmpfs | 38.870 ms | 1.338 ms |
| Steady add → lookup → get → resume, median of 150, tmpfs | 0.014 ms | 0.026 ms |
| Concurrent readers admitted | 1 of 4 | 4 of 4 |
| Aggregate `len` + `get` operations/s, Btrfs | 261,909 | 401,443 |
| Median per-reader point-read latency, Btrfs | 3.62 µs | 7.27 µs |
| Aggregate `len` + `get` operations/s, tmpfs | 341,161 | 412,995 |
| Median per-reader point-read latency, tmpfs | 2.44 µs | 7.01 µs |

A second Btrfs run repeated the open and latency results within 0.1 ms:
5.447 → 5.641 ms open, 51.050 → 6.501 ms first change, and
5.945 → 6.006 ms steady change. The `c09f490` clean open performs `fdatasync`
on the data file and `fsync` on its directory; an interposed sync probe exited
on `fdatasync` (code 58) for the base and completed for the candidate without
either call. On this host those clean syncs cost little, and the larger index
makes open slightly slower rather than faster; the single-digit open time is
already met by both versions here. Each read checks for a new committed length
or generation, which raises per-call latency and lets four processes share
the file where the base admitted one. The four-reader aggregate throughput
was higher than the single base reader in these runs.

Run the following once with each version installed or on `PYTHONPATH`. Use a
RAM-backed `SEED_DIR` to avoid timing fixture creation on the target disk.

```sh
python bench/mmap_multireader.py --parent "$DATA_DIR" --seed-parent "$SEED_DIR"
```

With `--checkpoint-every 64`, the pinned LoCoMo and RULER commands below
produced identical retrieval results to `c09f490` without checkpoints:

| Retrieval | `c09f490` | Delta-backed v1, checkpoint every 64 |
| --- | ---: | ---: |
| LoCoMo10 overall top-5 | 1,169/1,536 | 1,169/1,536 |
| LoCoMo10 held-out conversations 5–9 | 581/776 | 581/776 |
| RULER QA1 (197K) | 99/100 | 99/100 |
| RULER QA2 (421K) | 67/100 | 67/100 |

Every LoCoMo score and ablation field and every RULER hit/corpus count
matched. Query latency from those overlapping runs was not isolated and is
not reported.

## Phrase, feedback, belief revision and checkpoint follow-up

The follow-up compares SQLite on `57fb2691b10f743ca38f05751ef8dad537ab4a0e`
with the native candidate using the same pinned fixtures and offline
commands below (substitute this main revision when creating the worktree).
On development conversations 0–4 only, the combined phrase proximity,
corpus-local relevance feedback and same-session question/reply path
scored **588/760**, vs. the previous native hybrid's **566/760**.
Lexical-only recall rose from 485 to 545/760; MaxSim was unchanged at
424/760. We kept the existing fusion and ported weights rather than
searching for benchmark-specific weights. Neither conversations 5–9 nor
RULER was used to select scoring changes.

The scale probe checkpoints the populated native store before the crash.
Write and recall percentiles exclude checkpoint cost, reported separately.
Recovery measures open, count, and fetching the last acknowledged record
after interrupting the next write. The first-recall probe extends that timer
through query embedding, ranking and fetching the top five results, verifying
the exact target is among them. This is process recovery with the OS page
cache in place, not a benchmark after dropping the cache or simulating power loss.

New checkpoints store a sorted directory for the lexical postings and
previous/next session links. Hybrid recall and dense search read those
indexes, record metadata and vector norms in-place, without rebuilding the
in-memory indexes. Writes and replay of committed records after the checkpoint
still materialize the index. Older checkpoints keep their original first-recall
materialization path. Both index and covered log are still checksummed before use.

| Top-five retrieval | Main SQLite + BGE-small | Previous native | Follow-up native |
| --- | ---: | ---: | ---: |
| LoCoMo10 overall | 1,138/1,536 | 1,120/1,536 | 1,169/1,536 |
| LoCoMo10 held-out conversations 5–9 | 554/776 | 554/776 | 581/776 |
| MemoryAgentBench RULER QA1 | 96/100 | 99/100 | 99/100 |
| MemoryAgentBench RULER QA2 | 58/100 | 66/100 | 67/100 |

Native LoCoMo also exceeded the previous report's SQLite scores of
1,150 overall and 572 held out. The concurrent SQLite rerun is sensitive
to its vector deadline. Offline reruns on `5dab175` and on the mapped-recall
revision reproduced the LoCoMo scores (including the dev ablations) and all
four Corrections scores and failure lists. The RULER results are from
`5dab175`; RULER was not repeated on the mapped-recall revision.

| Corrections | SQLite defaults | SQLite + BGE-small | Previous native | Follow-up native |
| --- | ---: | ---: | ---: | ---: |
| Main | 29/30 | 29/30 | 29/30 | 29/30 |
| Downstream | 15/15 | 15/15 | 14/15 | 15/15 |
| Holdout 1 | 17/20 | 17/20 | 17/20 | 17/20 |
| Holdout 2 | 13/17 | 13/17 | 13/17 | 13/17 |

| Records | Backend | Write p50 / p95 (ms) | Recall p50 / p95 (ms) | Recover (ms) | Checkpoint (ms) |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1,000 | SQLite NORMAL | 0.824 / 6.685 | 16.186 / 28.756 | 2.29 | — |
| 1,000 | SQLite FULL | 1.339 / 6.708 | 12.616 / 22.920 | 1.26 | — |
| 1,000 | Native | 0.492 / 3.285 | 0.398 / 5.451 | 2.95 | 7.56 |
| 10,000 | SQLite NORMAL | 0.753 / 6.695 | 72.682 / 161.744 | 1.75 | — |
| 10,000 | SQLite FULL | 3.310 / 9.647 | 88.499 / 145.666 | 1.91 | — |
| 10,000 | Native | 0.630 / 4.455 | 5.781 / 10.074 | 4.51 | 36.77 |
| 50,000 | SQLite NORMAL | 1.415 / 10.301 | 3498.339 / 5226.645 | 2.61 | — |
| 50,000 | SQLite FULL | 3.378 / 8.039 | 1920.869 / 2484.019 | 2.08 | — |
| 50,000 | Native | 0.599 / 5.342 | 44.819 / 71.553 | 27.73 | 184.33 |

All reported scale trials hit 100/100 queries and recovered the expected
record count before a successful new write. In the initial checkpoint run above,
native 50k recovery improved
from 732.58 ms to 27.73 ms, short of single-digit milliseconds. The 50k
native file with a checkpoint was 33.07 MiB (23.88 MiB previously).
Timing trials overlapped on a four-vCPU VM; the latency comparisons are not
isolated measurements.

### 50k restart through first recall

| Backend | Open + count + get (ms) | Open + count + get + first recall (ms) | Recall p50 / p95 (ms) | Write p50 / p95 (ms) | Checkpoint (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Main SQLite (NORMAL) | 2.12 | 3812.24 | 2443.57 / 3819.22 | 1.30 / 7.67 | — |
| Previous native (main, no checkpoint) | 704.09 | 723.18 | 17.24 / 31.20 | 0.58 / 3.66 | — |
| Native checkpoint at `5dab175` (materialize on first recall) | 17.98 | 115.59 | 29.17 / 56.81 | 0.60 / 3.56 | 87.53 |
| Native checkpoint with mapped recall | 24.83 | 86.45 | 30.42 / 51.55 | 0.53 / 4.21 | 264.28 |

Each row is one fresh run of the same harness and fixture under `unshare -Urn`;
all four hit 100/100 steady-state queries and the first post-recovery query,
recovered 50,000 records, and accepted a new write. Workloads overlapped on
the same four-vCPU VM, so single-run differences in open and checkpoint times
are not isolated estimates. Open still isn't single-digit at 50k: CRC32C
verifies the covered log and index before the engine returns. The read
directories add 1.53 MiB to the 50k checkpointed file (34.60 MiB total).
The first write after mapped recall still loads the mutable index and is
not included in the first-recall time.

For the main-native baseline, build the extension in the `57fb269`
worktree with `TERESIS_BUILD_MMAP=1 python setup.py build_ext --inplace`.
Run the updated benchmark with `PYTHONPATH="$data/main/src"` for both main
backends (`sqlite` and `mmap`), and with the candidate's `src` for the
checkpointed runs. Use `scale --n 50000` and the offline environment below;
the harness skips checkpointing when the baseline lacks the method.

## Previous native hybrid run

Baseline: unmodified `raitoxlol/teresis` `main` at
`ae799e554909efeb53909706044137da43015e25`. Candidate: the
[mmap engine](../docs/mmap-engine.md) at `a52fddd644b7dc99cdf1844be5d0cd684e92a4b6`,
with original SQLite left in place. The previous mmap column refers to
[the original dense-only run](https://github.com/raitoxlol/teresis/blob/e2c5800f6450b796ef9fb20756d67703f0cd115e/bench/mmap_engine.md).
Runs used fresh processes on Linux 6.8.0, four Intel Xeon vCPUs, ext4,
Python 3.12.16, SQLite 3.37.2, GCC 11.4, FastEmbed 0.10.0 / ONNX Runtime 1.32.0,
NumPy 2.5.5 and PyArrow 26.0.1. All measured runs used `unshare -Urn`
with no interface except administratively down loopback. No LLM writes,
queries, judges or parameter search.

## Retrieval and corrections

LoCoMo uses existing turn units and evidence parsing, and scores at least
one exact gold turn in the top five. Conversations **5–9** (zero-based) are
reported independently as held-out. RULER uses both untouched QA contexts
in the pinned MemoryAgentBench Accurate Retrieval parquet, collecting an
answer alias in the top five (answer-span retrieval, not generated QA).
Both systems use the same staged BGE-small encoder and query prefix.
SQLite uses production lexical/vector fusion. The candidate uses native
Porter/BM25 and int8 MaxSim, normalized over the union of the lexical and
dense candidate pools, with corpus-mean dense calibration. Both include
session context for LoCoMo. The candidate does not port every SQLite
channel (e.g. trigram or RM3), and its Unicode tokenization approximates
SQLite outside ASCII. These are end-to-end comparisons, not measurements
of identical ranking logic. Multi-vector MaxSim is also covered by tests.

| Top-five retrieval | Main SQLite + BGE-small | Previous mmap | Native hybrid |
| --- | ---: | ---: | ---: |
| LoCoMo10, all conversations | 1,150/1,536 | 878/1,536 | 1,120/1,536 |
| LoCoMo10, held-out conversations 5–9 | 572/776 | 436/776 | 554/776 |
| MemoryAgentBench RULER QA1 (197K) | 96/100 | 84/100 | 99/100 |
| MemoryAgentBench RULER QA2 (421K) | 58/100 | 72/100 | 66/100 |

LoCoMo query p50/p95 including encoding: 40.20/53.18 ms for SQLite and
19.76/41.14 ms for native hybrid. SQLite's prior run reached 1,161 overall
and 575 held-out; production recall has a wall-clock vector deadline.
On conversations 0–4 only, native lexical scored 485/760, contextual
MaxSim alone scored 424/760, and native hybrid scored 566/760, using the
same stored records for all three. This supported retaining the ported
hybrid rather than introducing a new retrieval method. No weights were
tuned; the held-out conversations and RULER were validation only.

RULER query p50/p95 including encoding: 58.30/96.31 ms for SQLite vs.
28.55/45.87 ms for native hybrid (QA1), and 66.86/113.16 vs. 22.63/32.73 ms
(QA2). All questions had an answer alias in the indexed corpora. Hybrid
beat SQLite on both contexts but fell short of the previous mmap on QA2.

| Corrections suite | Main SQLite defaults | Main SQLite + BGE-small | Previous mmap | Native hybrid + BGE-small |
| --- | ---: | ---: | ---: | ---: |
| Main | 29/30 | 29/30 | 16/30 | 29/30 |
| Downstream | 15/15 | 15/15 | 8/15 | 14/15 |
| Holdout 1 | 17/20 | 17/20 | 5/20 | 17/20 |
| Holdout 2 | 13/17 | 13/17 | 6/17 | 13/17 |

The existing Corrections scorers and inputs were reused. The native
adapter passes explicit graph inputs and enables deterministic claim and
dependency inference, without using labels or expected answers. On
downstream reads it fills remaining top-five slots with stale nodes and
reports their hop count. Both two-hop cases now pass; the standup-time
correction still fails. This is not full parity with SQLite's revision
and ranking policies.

## Scale, footprint and process crash

100 queries per size with `k=5`, after one warmup query; keyed records with
identical texts and deterministic 384-dimensional fixture vectors on each
backend. Write time includes encoder work and one commit per call. Recall
time includes the encoder, ranking and fetching results. Peak RSS is the
benchmark process high-water mark after writes and queries, before crash
recovery. Disk size is after a clean close. SQLite NORMAL is current main's
default; FULL is a separate durability control, not a change to main.

| Records | Backend | Write p50 / p95 (ms) | Recall p50 / p95 (ms) | Peak RSS (MiB) | Disk (MiB) | Recover (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1,000 | Main SQLite NORMAL | 0.998 / 1.948 | 6.829 / 12.811 | 52.50 | 2.90 | 1.50 |
| 1,000 | Main SQLite FULL | 1.320 / 2.851 | 12.968 / 14.238 | 52.62 | 2.90 | 1.92 |
| 1,000 | Previous mmap | 0.493 / 4.735 | 0.122 / 1.884 | 45.16 | 0.47 | 7.76 |
| 1,000 | Native hybrid | 0.787 / 5.448 | 0.482 / 3.627 | 46.38 | 0.48 | 20.58 |
| 10,000 | Main SQLite NORMAL | 0.876 / 2.223 | 50.661 / 53.079 | 89.03 | 26.78 | 1.54 |
| 10,000 | Main SQLite FULL | 0.969 / 2.415 | 50.820 / 51.708 | 81.62 | 26.79 | 2.68 |
| 10,000 | Previous mmap | 0.647 / 4.771 | 3.445 / 8.045 | 51.82 | 4.73 | 43.64 |
| 10,000 | Native hybrid | 0.608 / 3.310 | 6.787 / 10.446 | 56.80 | 4.77 | 173.86 |
| 50,000 | Main SQLite NORMAL | 0.847 / 2.412 | 1,280.668 / 1,575.050 | 119.16 | 133.39 | 2.34 |
| 50,000 | Main SQLite FULL | 0.908 / 2.777 | 1,285.408 / 1,613.796 | 117.43 | 133.38 | 2.70 |
| 50,000 | Previous mmap | 0.379 / 0.567 | 4.454 / 4.755 | 82.00 | 23.69 | 90.11 |
| 50,000 | Native hybrid | 0.607 / 3.140 | 24.502 / 53.042 | 103.34 | 23.88 | 732.58 |

All nine trials found the exact target in the top five for 100/100 queries
and recovered the expected record count after the crash. Native hybrid
did not retain sub-5 ms recall at 50k, and reopening now also rebuilds
the postings. The synthetic
texts share most lexical terms; the large SQLite recall cost here is for
the production end-to-end retrieval path on that corpus, not a measurement
of SQLite vector math by itself. Some new trials ran concurrently on the
same VM; timings include contention and are not hardware-independent
speedups or isolated measurements of the cost of adding an index.

Recovery: a child opens the populated store, starts one uncommitted write
and stops; the parent sends `SIGKILL`. The mmap child uses an OS file limit
to complete the data flush but stop on the commit-marker write. The SQLite
child stops before committing its enclosing transaction. Recovery timing
covers reopening, counting rows and fetching the last acknowledged record.
The probe checks for no additional record, intact count and last content,
and a new successful write. mmap rebuilds metadata on open; SQLite can use
its persisted indexes. SQLite is not forced to spill the interrupted row's
WAL pages. This measures process-crash recovery, not machine power loss.

## Reproduce

From the candidate checkout, stage these files while online:

```sh
data="$PWD/.data/mmap-bench"
mkdir -p "$data/bge-small"
git worktree add --detach "$data/main" ae799e554909efeb53909706044137da43015e25
curl -fLsS https://raw.githubusercontent.com/snap-research/locomo/3eb6f2c585f5e1699204e3c3bdf7adc5c28cb376/data/locomo10.json -o "$data/locomo10.json"
curl -fLsS https://huggingface.co/datasets/ai-hyz/MemoryAgentBench/resolve/7ea066982b140a19337e17e60d45d4076e042faf/data/Accurate_Retrieval-00000-of-00001.parquet -o "$data/mab.parquet"
for file in config.json model_optimized.onnx special_tokens_map.json tokenizer.json tokenizer_config.json; do
  curl -fLsS "https://huggingface.co/Qdrant/bge-small-en-v1.5-onnx-Q/resolve/aa8f8b060edb00e03bfdd08813a2949946c8ba55/$file" -o "$data/bge-small/$file" || exit 1
done
sha256sum "$data/locomo10.json" "$data/mab.parquet" "$data/bge-small/"*
python -m pip install 'setuptools>=77' pybind11==3.1.0 fastembed==0.10.0 onnxruntime==1.32.0 numpy==2.5.5 pyarrow==26.0.1
TERESIS_BUILD_MMAP=1 python setup.py build_ext --inplace
```

Expected fixture hashes are `79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4`
(LoCoMo) and `56c3cd80fb6731a3e53cd1a6be3148f54df60ff2d290ee50e28f8acebf9655c1`
(RULER). Model hashes match [the existing offline run](results/fair-eval-offline.json).

```sh
run() {
  backend="$1"; trial="$2"; label="$3"; shift 3
  source="$data/main/src"
  if [ "$backend" = mmap ]; then source="$PWD/src"; fi
  unshare -Urn env PYTHONPATH="$source" HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1 \
    python bench/mmap_engine.py "$backend" "$trial" --root "$data" \
    --out "$data/$label.json" "$@"
}
for trial in corrections locomo ruler; do
  for backend in sqlite mmap; do
    run "$backend" "$trial" "$backend-$trial" || exit 1
  done
done
run sqlite corrections sqlite-bge-corrections --sqlite-bge
for n in 1000 10000 50000; do
  for backend in sqlite mmap sqlite-full; do
    run "$backend" scale "$backend-scale-keyed-$n" --n "$n" || exit 1
  done
done
```

The candidate source SHA-256 (`native/engine.cpp`) is
`19e78ebae397c421c90a165d685dba4bf108373cabe6f04f796ec90d1ba65bdf`.

The subsequent fullwidth normalization fix (`01293f6b2b5aa7a6003ae1edc87b0febe20505e1`)
folds fullwidth ASCII in indexed content and keys as well as in queries.
Its `native/engine.cpp` SHA-256 is
`d7325c4d045dc403ab222af44fa8ca75ad3a9e1df9c997fce44dfbb8594e3b90`.
Neither LoCoMo nor Corrections uses those characters; the only occurrences
in the two RULER contexts are two parentheses in QA2, which delimit tokens
before and after folding. The scale fixture is ASCII.

The offline native reruns reproduced every LoCoMo score and ablation
breakdown and all four Corrections scores and failure lists in the
tables above. Native LoCoMo query p50/p95 was 16.87/21.33 ms in the rerun,
versus 19.76/41.14 ms in the original run; this timing difference is not
an isolated measurement of the fix. The staged SQLite results were
reused; RULER and scale were not rerun for this fix. To repeat the native
reruns with the fix built in, use the same `run` function above:

```sh
run mmap corrections fullwidth-corrections
run mmap locomo fullwidth-locomo
```
