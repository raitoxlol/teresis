# Offline hybrid retrieval on LoCoMo10

At `3aa40d4282b28ea4b272b075312f72491dc87a27`, the locked CPU hybrid moved
exact-turn recall_any@5 from **70.18% to 76.89%**. On conversations 5–9, held out
from this pilot's tuning, it moved from **68.56% to 75.64%**. Each held-out
conversation and category improved. This did not reach 80%; held-out open-domain
gained only one hit. At least 1,229 hits would be needed for 80%.

| Category | All 10: before → after | Gains / losses | Held-out 5–9: before → after | Gains / losses |
| --- | ---: | ---: | ---: | ---: |
| Multi-hop | 165/282 → 187/282 | +35 / −13 | 78/140 → 92/140 | +19 / −5 |
| Temporal | 233/321 → 247/321 | +22 / −8 | 104/165 → 113/165 | +13 / −4 |
| Open-domain | 34/92 → 41/92 | +8 / −1 | 17/48 → 18/48 | +2 / −1 |
| Single-hop | 646/841 → 706/841 | +79 / −19 | 333/423 → 364/423 | +40 / −9 |
| **Total** | **1,078/1,536 → 1,181/1,536** | **+144 / −41** | **532/776 → 587/776** | **+74 / −19** |

Held-out gains by conversation (5 through 9): +7, +10, +15, +12, +11. Only
questions in categories 1–4 with evidence were scored, using the repository's
LoCoMo fixture parser, Teresis adapter and exact dialogue IDs.

| Query latency, p50 / p95 | Stock lexical | Locked hybrid |
| --- | ---: | ---: |
| All 10 | 9.80 / 13.42 ms | 10.70 / 15.57 ms |
| Held-out 5–9 | 9.91 / 13.84 ms | 10.60 / 14.77 ms |

Peak process RSS: 51.06 MiB lexical / 302.02 MiB hybrid. The float32 dense
matrix was 0.95 MiB median / 1.01 MiB max per conversation; SQLite grew by
1.27 / 1.34 MiB. The separate encoder file was 63.39 MiB. Latency includes
live query embedding and ranking, but not startup or ingest. The 50 ms
deadline triggered lexical fallback on 3 of 1,536 queries. The CPU-only runs
used separate processes on the same four-vCPU Xeon, with two ONNX threads and
one BLAS thread.

## Design and limits

- SQLite is authoritative. Ingest embeds turns with up to two preceding and two
  following same-session turns, then writes vectors keyed by canonical memory ID.
  The warm matrix and tuning candidate pool use the same active-memory
  predicate as lexical recall. The fixture contained 17 superseded turns,
  which are not retrieval candidates. No hosted calls
  or generative models are used on writes.
- Union the stock top 50 lexical hits and the top 50 dense hits. Blend 60%
  normalized lexical score with 40% normalized dense score. Same-session turns
  within two original dialogue positions can enter the pool via the product of their own dense
  relevance and a distance-discounted anchor score (weighted 0.15).
- A single worker embeds queries concurrently with SQLite retrieval. Missing
  model/index, a busy or failing encoder, or an expired deadline leaves the
  original lexical results in order. The deadline caps waiting on the dense
  path, not SQLite itself.
- The grid uses only conversations 0–4 (546 → 594 hits out of 760 at the locked
  setting; 584 without neighbor expansion). BGE-base, Arctic-embed-m and
  BGE-small were explored on development examples. A 40-query development
  microbenchmark measured encoder-only medians of 38.26, 14.17 and 7.84 ms,
  respectively. We locked the faster BGE-small setting before scoring 5–9.
  The held-out conversations are new to this search, not to the wider project.

This is a benchmark-only prototype; Teresis defaults and production retrieval
are unchanged. A production index needs same-scope and as-of-safe context,
invalidation on edits/supersession/deletion, and authorization rechecks at
hydration. In particular, the static benchmark's forward context is safe only
because the whole conversation is available before each query.

## Reproduce offline

While online, stage the [pinned LoCoMo10 fixture][fixture] at `.data/locomo10.json`
(SHA-256 `79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4`).
Install `fastembed==0.10.0`, `onnxruntime==1.32.0`, and `numpy==2.5.5`
in a Python 3.12 environment. Copy `model_optimized.onnx`, `config.json`,
`special_tokens_map.json`, `tokenizer.json` and `tokenizer_config.json` from
[the pinned BGE-small ONNX snapshot][bge] into `.data/locomo-hybrid/bge-small`.
The ONNX SHA-256 is `51f1bd0addd6e859e42c2c8021a5e5461385bb676a649f4b269aa445449f2431`.

Then, from the checkout, start an isolated shell and run:

```sh
unshare -Urn env HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1 sh
python bench/locomo.py --data .data/locomo10.json --system teresis --out .data/baseline
python bench/locomo_hybrid.py lexical all
python bench/locomo_hybrid.py encode dev
python bench/locomo_hybrid.py tune dev
python bench/locomo_hybrid.py encode holdout
python bench/locomo_hybrid.py serve all --selected '["context","score",0.4,0.15,false]'
```

The runner writes embeddings, per-question evidence and measurements under
`.data/locomo-hybrid/<fixture-sha256>/`, including `lex-all.json` and
`small-all-serve.json`. Model snapshots stay outside the fixture directory.
Model loading is local-only and the script verifies the namespace has only a
loopback device. The actual isolation check found `lo` only and a TCP connect
returned `ENETUNREACH`. No paid APIs were used.

[fixture]: https://raw.githubusercontent.com/snap-research/locomo/3eb6f2c585f5e1699204e3c3bdf7adc5c28cb376/data/locomo10.json
[bge]: https://huggingface.co/Qdrant/bge-small-en-v1.5-onnx-Q/tree/aa8f8b060edb00e03bfdd08813a2949946c8ba55
