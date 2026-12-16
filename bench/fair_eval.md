# Offline memory head-to-head

The [result JSON](results/fair-eval-offline.json) is a fresh run of
`fair_eval.py --offline-locomo`. It does not include values from the legacy
behavioral benchmark or its historical LoCoMo result files.

Teresis runtime code is unchanged from upstream `main` at
`a006a69b9fd84f6183bd91dc9959e336844d30a0`.

## Measured results

One sequential run on an Ubuntu 22.04.5 VM (Intel Xeon, 4 logical CPUs,
15.6 GiB RAM, Python 3.12.16, SQLite 3.37.2). Every row ingested 5,882 input
turns and scored the same 1,536 queries. Eight annotated evidence IDs were
not present in the input turns and remained in the denominators.

| Tested mode | Any@5 | All@5 | Evidence@5 | Query p50 / p95 (ms) | Write batch p50 / p95 (s) | Peak RSS (MiB) | Generative LLM calls on writes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Teresis · model-free SQLite | 70.12% | 58.01% | 50.36% | 5.84 / 8.38 | 0.621 / 0.667 | 46.7 | 0 |
| Teresis · offline hybrid | 73.24% | 59.77% | 52.14% | 16.96 / 27.24 | 34.123 / 46.146 | 291.1 | 0 |
| SQLite FTS5 · baseline | 60.61% | 50.00% | 43.10% | 0.35 / 0.57 | 0.006 / 0.011 | 39.6 | 0 |
| Holographic 0.52.2 · FTS5 + HRR | 60.22% | 49.28% | 42.21% | 6.92 / 18.05 | 6.975 / 9.095 | 136.4 | 0 |
| ChromaDB 1.5.2 · cosine | 56.97% | 44.92% | 41.06% | 9.87 / 26.60 | 16.513 / 21.996 | 480.0 | 0 |
| LanceDB 0.29.2 · BM25 + dense | 64.00% | 52.15% | 45.44% | 12.83 / 22.98 | 15.091 / 19.194 | 554.5 | 0 |

On this fixture, Teresis hybrid retrieved at least one correct turn on 48
more questions than model-free Teresis, at higher write and query latency
and RSS. The hybrid run indexed 5,849 vectors and produced a dense candidate
pool on 1,534 of 1,536 timed queries; pool availability is measured before
Teresis's final deadline check. LanceDB used its hybrid path for all scored
queries. This measures retrieval, not answer generation or overall product
quality.

**Not run:** Mem0 (infer=True requires Ollama generation; infer=False hybrid
requires Ollama and the hybrid Qdrant setup), Basic Memory and Engram (their
harness modes use Ollama), Total Agent Memory (the behavior adapter uses
Ollama; its separate retrieval adapter's model was not staged), Honcho
(requires its service), and Supermemory (hosted). The legacy Teresis Ollama
mode is not a substitute for the measured offline hybrid. No metrics are
reported for these modes.

## Protocol

- Every mode receives the same chronological LoCoMo10 turns, date/speaker
  annotations and text truncation from `bench/locomo.py`. Each conversation
  uses a fresh temporary store. The same three synthetic positive controls
  must rank the expected turn first before scoring; one fixed, unscored
  query warms each conversation. The checked-in JSON predates the rank-one
  requirement and records the original harness revision.
- Score exact dialogue-turn IDs at **k=5** for categories 1–4 with nonempty
  annotated evidence; exclude the adversarial category and rows without
  evidence. Missing annotated turn IDs remain in the gold sets. **Any** is the
  fraction of queries with at least one evidence turn; **All** requires every
  annotated turn; **Evidence** is micro-averaged evidence-item recall.
- Measure providers sequentially in fresh Python processes. Query times include
  encoding and retrieval; write batch times include native insertion, local
  encoding if used, and index creation during ingestion, but exclude store
  initialization and the sanity run. The p50 is the median and p95 the nearest
  rank. The batch p95 is effectively the slowest conversation (10 samples), not
  individual write latency. Peak RSS is Linux worker high-water RSS, including
  the fixture, model(s), native libraries and sanity run; it is not incremental
  store memory or disk usage.
- Teresis runs the production SQLite store in both cases, with unmodified
  `Weights()`, no reranker, and no read-touch updates. Hybrid uses the existing
  local BGE-small FastEmbed configuration and production vector deadline.
  Chroma uses the existing persistent cosine index adapter; LanceDB uses its
  existing BM25 + dense adapter with native reciprocal-rank fusion. Where
  configured, all three use the same encoder files, passage/query encoding,
  and no on-disk embedding cache. Holographic uses native FTS5/HRR with its
  normal fact store, and direct FTS5 is a database baseline, not an agent
  memory provider. Each system retains its native indexing/dedup behavior.
  On this machine Holographic's SQLite safety guard selected DELETE journaling
  instead of WAL with Python's SQLite 3.37.2; the write measurements include
  that behavior.
- No generative model is configured or invoked by these write paths.
  The runner refuses to start unless the network namespace has only a
  down loopback interface; this applies to the full write and query workload.
  A separate loopback TCP probe in that configuration returned `ENETUNREACH`.
  This establishes no successful IP calls, not a count of attempted syscalls.
  Local encoder inference and Holographic's HRR computation are not LLM
  calls. This is a guarantee about the tested modes, not other features or
  deployments of these products.

## Reproduce

From the root of the checkout containing this report, on Linux with
Python 3.12.16, `uv`, `curl`, `ip` and unprivileged user/network namespaces:

```sh
mkdir -p .data/fair-eval/bge-small
curl -fLsS https://raw.githubusercontent.com/snap-research/locomo/3eb6f2c585f5e1699204e3c3bdf7adc5c28cb376/data/locomo10.json \
  -o .data/fair-eval/locomo10.json
echo '79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4  .data/fair-eval/locomo10.json' | sha256sum -c -

for file in config.json model_optimized.onnx special_tokens_map.json tokenizer.json tokenizer_config.json; do
  curl -fLsS "https://huggingface.co/Qdrant/bge-small-en-v1.5-onnx-Q/resolve/aa8f8b060edb00e03bfdd08813a2949946c8ba55/$file" \
    -o ".data/fair-eval/bge-small/$file" || exit 1
done
python3.12 -c 'import json; print("".join(f"{h}  .data/fair-eval/bge-small/{f}\n" for f, h in json.load(open("bench/results/fair-eval-offline.json"))["encoder_files_sha256"].items()), end="")' | sha256sum -c -

git clone --filter=blob:none --sparse https://github.com/NousResearch/hermes-agent.git ../fair-eval-hermes
git -C ../fair-eval-hermes switch --detach 09537b23e71ee844e4e7d507a9523fc19de4d484
git -C ../fair-eval-hermes sparse-checkout set hermes_cli persistence
git clone https://github.com/itpartypattaya/hermes-plugin-holographic.git ../fair-eval-holographic
git -C ../fair-eval-holographic switch --detach c059ef7376e8bddcd37cec529fe55fca4328f76d

uv venv --python 3.12.16 .data/fair-eval/venv
python3.12 -c 'import json; print("\n".join(f"{n}=={v}" for n, v in json.load(open("bench/results/fair-eval-offline.json"))["packages"].items()))' \
  > .data/fair-eval/requirements.txt
uv pip sync --python .data/fair-eval/venv/bin/python .data/fair-eval/requirements.txt

unshare -Urn .data/fair-eval/venv/bin/python bench/fair_eval.py \
  --offline-locomo .data/fair-eval/locomo10.json --model-dir .data/fair-eval/bge-small \
  --hermes ../fair-eval-hermes --holographic-plugin ../fair-eval-holographic \
  --json .data/fair-eval/reproduced.json
```

The JSON records the exact input hashes, package versions, source revision,
query set fingerprint, raw accuracy counts and machine information. Timing and
RSS are machine-specific; in particular, load can change how often Teresis
hits its unmodified dense-path deadline.

Run the CI unit and workflow suites offline with a clean Python 3.12
interpreter, separate from the benchmark dependencies. Loopback is up for
their local HTTP fixtures (no external interface):

```sh
unshare -Urn sh -c 'ip link set lo up && PYTHONPATH=src python3.12 -W error::ResourceWarning -m unittest discover -s tests -v'
unshare -Urn sh -c 'ip link set lo up && PYTHONPATH="$PWD/src" python3.12 -W error::ResourceWarning -m unittest discover -s behavior -t . -v'
```
