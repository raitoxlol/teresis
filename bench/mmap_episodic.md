# Episodic mmap v2: offline comparison

Baseline: `main` at `d720bbd4e0f3f06d3a27067c659c603e6ac60bda` (SQLite and
the existing `MmapStore`, both unmodified). Candidate: `EpisodicStore` at
`115febfd69fc874133812a396456920255c19374` (native source SHA-256
`e5711eeb1e6d5cee9259806851983b3db73de343c424872649545cd72c3f00fa`).
Baseline measurements are unchanged. All v2 trials were rerun after fixing
anchor extraction, stop-word identity storage and active-corpus rarity.
The baseline harness calls the existing format `mmap`; the tables call it
v1, even though its on-disk checksummed header is `TERESIS2`. V2 uses
`TREPI02!` and does not read or migrate either existing header.

V2 performs native weighted token MaxSim over int8 subword vectors, then
spreads activation from up to 24 matches through entity, temporal, session
and evidence hubs for up to two episode-to-episode hops. There is no
separate lexical or dense index and no learned encoder. Exact tokens
handle names and numeric date fragments; subword similarity can capture
inflection but is not a synonym model. V1 and SQLite use their existing
BGE-small hybrid retrieval for quality, except for the separate SQLite
default Corrections control. The comparison is end-to-end, not an
equal-encoder ablation.

## Retrieval and revision

LoCoMo reports at least one exact gold turn in the top five. We ran the
initial v2 development ablation on conversations 0–4 alone: **495/760** for
token MaxSim, **507/760** with the graph. We retained the graph and made no
benchmark-based parameter changes after this comparison. Conversations
5–9, Corrections and the pinned RULER QA1 and QA2 contexts were opened
for validation only. The fixes did not change any headline hit counts
or the dev ablation.
RULER reports an answer alias in the top five documents, not generated QA.
Corrections uses the original scores, keys, replacements and provenance;
no relevance or expected-answer labels are passed to either engine.

| Top-five exact LoCoMo evidence | Main SQLite | Main mmap v1 | Episodic mmap v2 |
| --- | ---: | ---: | ---: |
| Overall | 1,171/1,536 | 1,169/1,536 | 1,002/1,536 |
| Development conversations 0–4 | 587/760 | 588/760 | 507/760 |
| Held-out conversations 5–9 | 584/776 | 581/776 | 495/776 |
| Query p50 / p95 (ms) | 21.91 / 37.92 | 12.27 / 20.32 | 2.50 / 4.64 |
| Peak RSS (MiB) | 285.17 | 280.43 | 40.63 |

V2 trades retrieval quality for lower latency and resident memory on
LoCoMo: it misses 89 more held-out questions than paired SQLite and 86
more than v1.

| RULER top-five answer alias | Main SQLite | Main mmap v1 | Episodic mmap v2 |
| --- | ---: | ---: | ---: |
| QA1 (197K) | 99/100 | 99/100 | 93/100 |
| QA2 (421K) | 67/100 | 67/100 | 66/100 |
| QA1 p50 / p95 (ms) | 26.15 / 50.62 | 17.26 / 21.54 | 12.07 / 24.29 |
| QA2 p50 / p95 (ms) | 31.14 / 55.85 | 15.49 / 19.84 | 44.15 / 86.12 |
| Peak RSS, both contexts (MiB) | 646.48 | 667.09 | 315.20 |

The indexed corpus contained an alias for all 200 RULER questions. V2
uses less memory but its full token scan is slower on the larger QA2
context than either baseline.

| Corrections | Main SQLite default | Main SQLite + BGE | Main mmap v1 | Episodic mmap v2 |
| --- | ---: | ---: | ---: | ---: |
| Main | 29/30 | 29/30 | 29/30 | 12/30 |
| Downstream | 15/15 | 15/15 | 15/15 | 6/15 |
| Holdout 1 | 17/20 | 17/20 | 17/20 | 6/20 |
| Holdout 2 | 13/17 | 13/17 | 13/17 | 7/17 |

V2 has a narrower revision policy: it follows supplied replacement keys,
explicit replacements and recorded derivation links, but does not infer
claim overwrites or missing dependencies. For example, `value-editor`
returns both old and new statements with no replacement metadata, while
`keyed-editor` returns only the current statement. The explicit
`d-two-hop-derived` chain passes. `d-derived-keyed` still fails: a
query about backups matches the stale backup policy, but not the current
cloud-provider episode, and v2 does not use stale evidence to seed graph
activation.

## Scale and process-crash recovery

Each fresh process writes the same keyed texts with one commit per call,
then performs 100 top-five queries after one warmup. SQLite and v1 use the
harness's deterministic 384-dimensional fixture encoder; v2 tokenizes the
same texts. All measured per-call times include encoding where applicable.
The scale corpus uses templated audit records and does not exercise a
conversation-like graph.
The v1 checkpoint is taken after recall outside the write timings; v2
rebuilds its graph on each open and has no checkpoint. RSS is the process
high-water mark before the recovery process is started.

The harness kills a stopped writer after an uncommitted operation, before
the mmap commit marker (or SQLite transaction commit). It verifies the
committed count and last content, runs the first recall, and checks that a
new write succeeds. This measures process recovery with the OS page cache
in place, not machine power loss. Trials overlap on a four-vCPU Linux
6.8.0 VM with ext4, Python 3.12.16, SQLite 3.37.2, GCC 11.4,
FastEmbed 0.10.0, ONNX Runtime 1.32.0, NumPy 2.5.5 and PyArrow 26.0.1;
single-trial timing differences include shared-machine contention. SQLite
also has a wall-clock vector deadline, so its scores can vary between runs.

| Records | Backend | Write p50 / p95 (ms) | Recall p50 / p95 (ms) | Recover / through first recall (ms) | Peak RSS (MiB) | File (MiB) | Checkpoint (ms) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000 | SQLite | 0.631 / 0.900 | 6.500 / 7.392 | 1.17 / 41.02 | 52.76 | 2.90 | — |
| 1,000 | mmap v1 | 0.442 / 0.635 | 0.401 / 0.419 | 0.90 / 1.77 | 46.62 | 0.69 | 2.38 |
| 1,000 | mmap v2 | 0.410 / 2.520 | 0.098 / 0.121 | 3.85 / 4.06 | 33.64 | 0.36 | — |
| 10,000 | SQLite | 0.667 / 1.104 | 50.577 / 58.474 | 1.40 / 304.38 | 90.13 | 26.79 | — |
| 10,000 | mmap v1 | 0.465 / 0.857 | 2.422 / 2.829 | 2.38 / 7.18 | 60.87 | 6.90 | 20.22 |
| 10,000 | mmap v2 | 0.541 / 2.589 | 1.298 / 1.677 | 5.32 / 6.76 | 39.56 | 3.58 | — |
| 50,000 | SQLite | 0.704 / 1.242 | 1,169.936 / 1,636.654 | 2.13 / 1,750.11 | 118.21 | 133.37 | — |
| 50,000 | mmap v1 | 0.463 / 0.800 | 13.773 / 14.685 | 7.44 / 30.09 | 119.73 | 34.60 | 95.27 |
| 50,000 | mmap v2 | 0.409 / 1.031 | 6.575 / 7.234 | 22.69 / 42.05 | 66.57 | 17.97 | — |

All nine trials hit 100/100 top-five queries, recovered the expected
committed count and last content, hit the first recall after reopening
and accepted a new write. At 50k, v2 used the least memory but recovery
through first recall was slower than checkpointed v1. Its 50k median recall
was lower than v1 in this run; the change from the original v2 measurement
is not an isolated estimate of the review fixes.

## Reproduce

From the candidate checkout, stage the same files while online. The model
hashes match [the pinned offline model](results/fair-eval-offline.json).

```sh
data="$PWD/.data/mmap-v2"
mkdir -p "$data/bge-small"
git worktree add --detach "$data/main" d720bbd4e0f3f06d3a27067c659c603e6ac60bda
curl -fLsS https://raw.githubusercontent.com/snap-research/locomo/3eb6f2c585f5e1699204e3c3bdf7adc5c28cb376/data/locomo10.json -o "$data/locomo10.json"
curl -fLsS 'https://huggingface.co/datasets/ai-hyz/MemoryAgentBench/resolve/7ea066982b140a19337e17e60d45d4076e042faf/data/Accurate_Retrieval-00000-of-00001.parquet?download=true' -o "$data/mab.parquet"
for file in config.json model_optimized.onnx special_tokens_map.json tokenizer.json tokenizer_config.json; do
  curl -fLsS "https://huggingface.co/Qdrant/bge-small-en-v1.5-onnx-Q/resolve/aa8f8b060edb00e03bfdd08813a2949946c8ba55/$file?download=true" -o "$data/bge-small/$file" || exit 1
done
sha256sum "$data/locomo10.json" "$data/mab.parquet" "$data/bge-small/"*
python -m venv "$data/venv"
py="$data/venv/bin/python"
"$py" -m pip install 'setuptools>=77' pybind11==3.1.0 fastembed==0.10.0 onnxruntime==1.32.0 numpy==2.5.5 pyarrow==26.0.1
(cd "$data/main" && TERESIS_BUILD_MMAP=1 "$py" setup.py build_ext --inplace)
TERESIS_BUILD_MMAP=1 "$py" setup.py build_ext --inplace
```

Fixture SHA-256: `79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4`
(LoCoMo) and `56c3cd80fb6731a3e53cd1a6be3148f54df60ff2d290ee50e28f8acebf9655c1`
(RULER). All benchmark runs explicitly verify that there is no interface
except loopback and that it is administratively down.

```sh
run() {
  backend="$1"; trial="$2"; label="$3"; shift 3
  tree="$data/main"
  if [ "$backend" = mmap-v2 ]; then tree="$PWD"; fi
  unshare -Urn env PYTHONPATH="$tree/src" HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1 \
    "$py" "$tree/bench/mmap_engine.py" "$backend" "$trial" --root "$data" \
    --out "$data/$label.json" "$@"
}
run mmap-v2 locomo mmap-v2-dev --locomo-dev-only
for backend in sqlite mmap mmap-v2; do
  for trial in locomo corrections ruler; do
    run "$backend" "$trial" "$backend-$trial" || exit 1
  done
  for n in 1000 10000 50000; do
    label="$backend-scale---n-$n"
    if [ "$backend" = mmap-v2 ]; then label="$backend-scale-$n"; fi
    run "$backend" scale "$label" --n "$n" || exit 1
  done
done
run sqlite corrections sqlite-corrections---sqlite-bge --sqlite-bge
```
