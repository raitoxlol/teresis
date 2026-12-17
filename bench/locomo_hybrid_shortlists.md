# Preserve dense evidence for lexical candidates

The dense top-50 cutoff determines which dense-only matches enter the pool.
It no longer discards an above-background cosine for a match already in the
lexical shortlist. The extra lookup uses the same SQLite snapshot and
visibility predicates as the dense scan. It only runs when the scan supplies
a positive cosine contrast floor; dense-only recall, compound queries,
write-time embedding, and the 50 ms lexical fallback are unchanged.

On development conversations 0–1, 8 of 47 examined hybrid misses had a gold
turn shortlisted by lexical retrieval with an above-background cosine outside
the dense top 50. This was one source of missing evidence, not an explanation
for most misses. We tested the change on conversations 0–4 and froze it before
running conversations 5–9. No thresholds or weights were tuned.

| Workload | Main (`57fb269`) | Shortlist scoring | Query p50, before → after |
| --- | ---: | ---: | ---: |
| LoCoMo10 overall | 1,159/1,536 (75.46%) | 1,171/1,536 (76.24%) | 19.88 → 20.85 ms |
| LoCoMo10 dev 0–4 | 585/760 (76.97%) | 587/760 (77.24%) | 19.04 → 20.43 ms |
| LoCoMo10 held-out 5–9 | 574/776 (73.97%) | 584/776 (75.26%) | 20.53 → 21.24 ms |
| MemoryAgentBench RULER QA1 | 99/100 | 99/100 | 26.87 → 27.72 ms |
| MemoryAgentBench RULER QA2 | 63/100 | 63/100 | 50.54 → 50.55 ms |
| Corrections main (hybrid) | 29/30 | 29/30 | — |
| Corrections downstream (hybrid) | 15/15 | 15/15 | — |
| Corrections holdout 1 (hybrid) | 17/20 | 17/20 | — |
| Corrections holdout 2 (hybrid) | 13/17 | 13/17 | — |

Each held-out conversation gained two hits. On the held-out queries where
both sides used hybrid results, 16 misses became hits and six hits became
misses. Over all LoCoMo queries the two sides had 20 deadline fallbacks each;
the baseline also had four busy fallbacks. RULER's longer QA2 workload hit
the vector deadline much more often: 42/100 baseline and 38/100 candidate
queries returned hybrid results. The QA2 scores hold against this machine's
paired baseline, not the higher score from earlier runs.

## Reproduce

Use the pinned fixtures, local BGE-small model and dependency versions in
[the offline setup](mmap_engine.md#reproduce). These measurements used Python
3.12, `unshare -Urn`, `HF_HUB_OFFLINE=1` and `OPENBLAS_NUM_THREADS=1`, with
no cross-encoder. The paired LoCoMo and RULER runs shared an indexed snapshot
between separate store instances and alternated which variant queried first.
LoCoMo batched the same causal episode input texts the production write path
selected and embedded each query live. RULER used the standard document
ingest and vector backfill. The four Corrections suites had exactly the same
failing cases before and after.

For independent reruns in each checkout, set `data` to the absolute path of
the staged `.data` directory and run:

```sh
unshare -Urn env PYTHONPATH=src HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1 \
  python bench/locomo_production_hybrid.py --encoder bge-small --split dev \
  --data "$data/locomo10.json" --models "$data/locomo-hybrid" --out "$PWD/dev.json"
# Once the candidate is frozen, repeat with --split held-out and a separate output.
unshare -Urn env PYTHONPATH=src HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1 \
  python bench/ruler_retrieval.py "$data/mab-accurate-retrieval.parquet" \
  --model "$data/locomo-hybrid/bge-small"
unshare -Urn env PYTHONPATH=src HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1 \
  python bench/mmap_engine.py sqlite corrections --root "$data/locomo-hybrid" --sqlite-bge
```
