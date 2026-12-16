# Experimental mmap engine vs. main SQLite

Baseline: unmodified `raitoxlol/teresis` `main` at
`ae799e554909efeb53909706044137da43015e25`. Candidate: this checkout's
[mmap engine](../docs/mmap-engine.md), with original SQLite left in place.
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
SQLite uses production lexical/vector fusion and, on LoCoMo, production
session-context embeddings. The candidate uses one vector per raw unit
and dense-only retrieval; multi-vector MaxSim is covered separately by
native and Python tests. These are end-to-end backend comparisons, not
ablations of quantization or measurements of identical ranking logic.

| Top-five retrieval | Main SQLite + BGE-small | mmap + BGE-small |
| --- | ---: | ---: |
| LoCoMo10, all conversations | 1,161/1,536 (75.59%) | 878/1,536 (57.16%) |
| LoCoMo10, held-out conversations 5–9 | 575/776 (74.10%) | 436/776 (56.19%) |
| MemoryAgentBench RULER QA1 (197K) | 97/100 | 84/100 |
| MemoryAgentBench RULER QA2 (421K) | 58/100 | 72/100 |

LoCoMo query p50/p95 including encoding: 23.95/42.80 ms for SQLite
and 11.59/18.27 ms for mmap. RULER query p50/p95: 41.20/65.81 ms
vs. 11.38/14.11 ms (QA1) and 50.95/75.70 ms vs. 13.47/17.41 ms
(QA2). Both corpora contain an answer alias for every question. mmap lost
on LoCoMo and QA1 and won on QA2; it is not a general quality upgrade.

| Corrections suite | Main SQLite defaults | Main SQLite + BGE-small | mmap + BGE-small |
| --- | ---: | ---: | ---: |
| Main | 29/30 | 29/30 | 16/30 |
| Downstream | 15/15 | 15/15 | 8/15 |
| Holdout 1 | 17/20 | 17/20 | 5/20 |
| Holdout 2 | 13/17 | 13/17 | 6/17 |

The existing Corrections scorers and inputs were reused. The native
adapter only maps explicit `key`, `replaces` and `derived_from` inputs
to graph writes; it never infers edges from labels or expected answers.
On downstream reads it fills any remaining top-five slots with stale nodes
and reports their hop count. The explicit two-hop derivation passes; the
inferred two-hop case fails, along with most unannotated stale cases. The
prototype does not replace SQLite's deterministic text correction and
implicit dependency inference.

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
| 1,000 | Main SQLite NORMAL | 0.841 / 5.791 | 12.607 / 19.312 | 52.38 | 2.90 | 1.21 |
| 1,000 | Main SQLite FULL | 1.044 / 5.467 | 12.345 / 15.459 | 52.38 | 2.90 | 1.21 |
| 1,000 | mmap | 0.493 / 4.735 | 0.122 / 1.884 | 45.16 | 0.47 | 7.76 |
| 10,000 | Main SQLite NORMAL | 0.729 / 4.351 | 50.514 / 59.413 | 92.22 | 26.78 | 1.35 |
| 10,000 | Main SQLite FULL | 1.224 / 3.350 | 50.647 / 54.404 | 84.19 | 26.78 | 2.28 |
| 10,000 | mmap | 0.647 / 4.771 | 3.445 / 8.045 | 51.82 | 4.73 | 43.64 |
| 50,000 | Main SQLite NORMAL | 0.864 / 3.782 | 1,223.521 / 2,458.430 | 117.79 | 133.41 | 2.05 |
| 50,000 | Main SQLite FULL | 1.114 / 3.598 | 1,286.544 / 2,136.899 | 117.75 | 133.40 | 2.00 |
| 50,000 | mmap | 0.379 / 0.567 | 4.454 / 4.755 | 82.00 | 23.69 | 90.11 |

All nine trials found the exact target in the top five for 100/100 queries
and recovered the expected record count after the crash. The synthetic
texts share most lexical terms; the large SQLite recall cost here is for
the production end-to-end retrieval path on that corpus, not a measurement
of SQLite vector math by itself. Timings are single-run observations on a
shared VM, not hardware-independent speedups.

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

The benchmarked candidate is commit `e2c5800f6450b796ef9fb20756d67703f0cd115e`,
before the fork and corrupt-frame fixes. The candidate source SHA-256
(`native/engine.cpp`) is `902566cbc39090c7f7dcd09ebadbfb3d8ceb653fc230c0c87c9e867133f2b4f5`.
