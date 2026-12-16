# Production hybrid: cosine contrast

The [production baseline](fair_eval.md) hit at least one annotated turn in
1,125/1,536 questions at any@5 (73.24%); the [offline prototype](locomo_hybrid.md)
hit 1,181/1,536 (76.89%). Both use 60/40 lexical/dense fusion, up to 50 candidates
from each branch, and return five turns. The production dense channel divided
cosine by the best cosine. This gives a candidate a large contribution even
if its similarity is typical of the visible corpus. The prototype first
subtracted the median cosine, then normalized to the peak.

The prototype also embeds each turn with two preceding and two following
turns and strips the fixture's timestamp prefix. Production embeds raw turns
with at most two earlier turns, so retrieval can respect historical visibility.
The prototype's neighbor support uses the best adjacent anchor with calibrated
similarity; production sums contributions from a bounded set of neighboring
anchors. None of those representation or neighborhood policies changes here.

In a deadline-free diagnostic replay on LoCoMo conversations 0–1 (231
questions), holding the lexical capture, dense pool, 60/40 blend and
output cutoff fixed, production-style causal vectors and summed neighbors
scored **174** with max-only normalization and **180** after subtracting
either the median or mean cosine. With the mean and the same vectors,
no neighbor expansion scored **178**, strongest-anchor expansion scored
**179**, and the existing sum scored **180**. Putting the focal turn first
with that same mean and sum scored **179**. Substituting the prototype's
bidirectional vectors and neighbor formula under median normalization
scored **179**. This is an approximate ablation of the scoring components,
not a reproduction of either full stack: it uses the captured lexical
top 50 and omits deadline effects. The production comparison runs the actual
recall pipeline with live query embeddings and the normal deadline.

Production now subtracts the mean of the finite, visible cosine scores before
normalizing the dense contribution when there are lexical matches and the
vector population exceeds the shortlist. The mean can be accumulated in the
existing scan in both NumPy and streaming modes without retaining extra
vectors or making another SQLite read. No new fusion weights or cutoffs were
tuned. Small, flat, dense-only and compound-query pools retain their previous
fusion. The change neither modifies embeddings on write nor puts a model into
the SQLite fallback. The 50 ms deadline, scope/version filters and correction
ordering remain in place.

## Offline results

Baseline is `a617b4d` with max-only dense normalization. In the paired run,
both variants used the same SQLite snapshots and BGE-small, with identical
passage embeddings batched once, live query encoding, and alternating query
order. Only the background subtraction was disabled in the baseline.

| Workload | Baseline | Cosine contrast | Query p50, baseline → contrast |
| --- | ---: | ---: | ---: |
| LoCoMo10, overall | 1,125/1,536 (73.24%) | 1,160/1,536 (75.52%) | 21.20 → 21.10 ms |
| LoCoMo10, conversations 0–4 | 560/760 (73.68%) | 583/760 (76.71%) | 26.38 → 26.13 ms |
| LoCoMo10, held-out conversations 5–9 | 565/776 (72.81%) | 577/776 (74.36%) | 18.41 → 18.16 ms |
| MAB RULER QA1 (197K) | 99/100 | 99/100 | 26.78 → 24.90 ms |
| MAB RULER QA2 (421K) | 66/100 | 67/100 | 36.01 → 35.62 ms |
| Corrections main (hybrid) | 29/30 | 29/30 | — |
| Corrections downstream (hybrid) | 15/15 | 15/15 | — |
| Corrections holdout 1 (hybrid) | 17/20 | 17/20 | — |
| Corrections holdout 2 (hybrid) | 13/17 | 13/17 | — |

The LoCoMo gain was 35 hits overall and 12 held out. Conversation 8 lost
two hits, and the aggregate remains 69 hits short of 80%. LoCoMo overall p95
was 40.91 → 41.36 ms, and there were 54 → 48 lexical fallbacks. Peak RSS was
340.93 MiB for the paired LoCoMo process and 499.07 MiB for the paired RULER
process, not a separate measurement for each variant. Latencies are from this
CPU-only VM and should be compared within the run, not against previous
measurements on other checkouts or hosts.

## Reproduction

Stage the pinned LoCoMo fixture and local BGE-small files as described in
[the prototype report](locomo_hybrid.md). For RULER-QA, stage the
[MemoryAgentBench Accurate Retrieval parquet][ruler] (SHA-256
`56c3cd80fb6731a3e53cd1a6be3148f54df60ff2d290ee50e28f8acebf9655c1`)
and install PyArrow for the benchmark runner.

To reproduce independent runs rather than the paired comparison, use the
same benchmark drivers, fixtures and environment with the baseline and
updated package:

```sh
unshare -Urn env HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1 sh
python bench/locomo_production_hybrid.py --encoder bge-small --split all --out .data/locomo-production.json
python bench/ruler_retrieval.py .data/mab-accurate-retrieval.parquet
python bench/corrections.py
python bench/corrections_downstream.py
python bench/corrections_holdout.py
python bench/corrections_holdout2.py
```

The Corrections commands default to lexical retrieval. For the hybrid check,
use the same case runners with a local `FastEmbedEmbedder` in place of
`embedder=None` in their `MemoryStore` constructors.

RULER-QA is an answer-span retrieval check, not the benchmark's generative QA
score: one stored memory per published document, top five results, a hit if a
normalized published answer alias appears in one result. The fixture does not
provide gold support-document IDs for this task.

[ruler]: https://huggingface.co/datasets/ai-hyz/MemoryAgentBench/blob/7ea066982b140a19337e17e60d45d4076e042faf/data/Accurate_Retrieval-00000-of-00001.parquet
