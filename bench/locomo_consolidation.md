# Offline idle consolidation and adaptive ranking

This prototype is opt-in for Python hosts. Run `consolidate_batch()` during an idle
tick, or run `run_idle_consolidation(stop_event, is_idle)` on a host-owned thread
with its own `MemoryStore` connection and a short `busy_timeout`. The host supplies
the idle signal and owns thread shutdown. Each transaction checkpoints its
progress; subsequent passes process only new or changed rows. The default slice
processes at most 16 rows and checks the 50 ms soft deadline between rows. It
reads the existing vectors and entity links; it never invokes an encoder, LLM,
or network call.

`consolidated_retrieval=True` expands hybrid recall up to two edges from its
top five hits. The small, same-scope neighbourhood graph approximates local
clusters; it does not try to cluster the whole database. Both hops must satisfy
the original recall filters. Scope changes, edits, supersession, expiry and
deletion stop stale edges from surfacing. `consolidation_conflicts(scope)` returns
candidate pairs flagged by deterministic claim rules; it does not resolve,
rewrite, or merge either claim.

`adaptive_retrieval=True` enables the per-store tuner. Use `recall(explain=True)`
and give the trusted host API the original results an agent explicitly used
or corrected:

```python
results = store.recall(query, scope=scope, explain=True)
# After the agent reports which results it used or corrected:
store.record_retrieval_feedback(used=used_results, corrected=corrected_results)
```

Report each outcome once, before editing or changing a recalled memory. The
tuner ignores stale revisions and results without hybrid attribution; unlabeled
results are not negative evidence. It stores three decaying log multipliers
with an absolute bound of 0.40 (roughly 0.67–1.49×). The multipliers are shared
by all readers of that store; use distinct stores for distinct trust domains.
Feedback carries no query text and the graph never changes the original memory.
Neither switch changes lexical-only or historical recall. To keep a
deployment offline, pass an in-process local encoder explicitly (or set
`embedder=None` for lexical recall); do not configure an HTTP embedder.

## LoCoMo10 results

Exact-turn recall_any@5. The historical lexical revision (`3aa40d42`) and
current `main` (`f42f2344`) matched on all aggregate counts. The hybrid arm is
the stock store's ranking with cached local vectors, not the earlier
[benchmark-only fusion experiment](locomo_hybrid.md).

| Split | Category | Historical lexical | Current main lexical | Hybrid | Hybrid + bridges | Hybrid + bridges + tuning |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| All | Multi-hop | 165/282 | 165/282 | 178/282 | 175/282 | 180/282 |
| All | Temporal | 233/321 | 233/321 | 243/321 | 243/321 | 245/321 |
| All | Open-domain | 34/92 | 34/92 | 37/92 | 36/92 | 35/92 |
| All | Single-hop | 646/841 | 646/841 | 656/841 | 661/841 | 657/841 |
| **All** | **Overall** | **1078/1536** | **1078/1536** | **1114/1536** | **1115/1536** | **1117/1536** |
| Held-out 5–9 | Multi-hop | 78/140 | 78/140 | 87/140 | 87/140 | 90/140 |
| Held-out 5–9 | Temporal | 104/165 | 104/165 | 108/165 | 109/165 | 110/165 |
| Held-out 5–9 | Open-domain | 17/48 | 17/48 | 16/48 | 17/48 | 16/48 |
| Held-out 5–9 | Single-hop | 333/423 | 333/423 | 341/423 | 341/423 | 337/423 |
| **Held-out 5–9** | **Overall** | **532/776** | **532/776** | **552/776** | **554/776** | **553/776** |

The full prototype improved on stock lexical recall (70.18% → 72.72% overall,
68.56% → 71.26% held out). Most of the gain came from embeddings. Compared
with hybrid alone, the full prototype gained three hits overall and one held
out. Compared with bridges alone, tuning gained two overall but lost one
held-out hit: +3 multi-hop, +1 temporal, −1 open-domain and −4 single-hop.
Held-out open-domain was also one hit worse than stock lexical. This does not
justify enabling either prototype by default.

The idle worker processed 5,882 rows and wrote 35,190 directed bridge edges
in 429 slices across 10 databases. Active work totaled **22.08 s**
(1.56–2.89 s per conversation; maximum observed slice **63.82 ms**, since
the deadline is checked between rows). Worker **peak RSS was 26.99 MiB**,
up from 26.52 MiB before opening the first store. These measurements exclude
encoder loading, vector generation, and idle sleeps. The held-out run used
fixed log adjustments of −0.078 FTS, −0.187 trigram, and +0.265 vector.

## Reproduce

Stage the pinned LoCoMo fixture, BGE-small ONNX snapshot and Python dependencies
as in [the earlier local hybrid pilot](locomo_hybrid.md#reproduce-offline).
Use a new benchmark work directory for each run. All encoding and scoring run
in the network namespace, including the current and historical lexical
comparisons. The benchmark uses exact turn-level `recall_any@5` and skips
category 5 and questions with no evidence. Empty or mismatching result sets
must not be compared.

```sh
git worktree add --detach .data/historical 3aa40d4282b28ea4b272b075312f72491dc87a27
git worktree add --detach .data/current f42f2344e58af74b8dcb49c12d7f3c7d5902bab2
unshare -Urn env HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1 sh
python .data/historical/bench/locomo.py --data .data/locomo10.json --system teresis --out .data/historical-report
python .data/current/bench/locomo.py --data .data/locomo10.json --system teresis --out .data/main-report
python bench/locomo_hybrid.py encode all
python bench/locomo_consolidation.py prepare
python bench/locomo_consolidation.py profile
python bench/locomo_consolidation.py eval
python bench/locomo_consolidation.py compare --historical .data/historical-report/locomo-teresis.json --main .data/main-report/locomo-teresis.json
```

The hybrid, bridge-only, and bridge-plus-tuning arms all use the same cached
question vectors and context-embedded turns; optional sub-queries remain
lexical. Profile runs in a separate process, without loading the ONNX model,
and reports wall-clock work time and peak process RSS. Prepare and encode are
not included in the consolidation measurement. LoCoMo dialogue turns are
episodes, not standalone claims; conflict detection is covered by offline
tests, not scored by LoCoMo.

For development conversations 0–4, score before the current question's
feedback. Use gold evidence **only among the recalled top five** as a
proxy for positive agent feedback; LoCoMo doesn't supply corrections. Carry
only learned ranking state across the separate conversation databases. Lock
the resulting weights before evaluating conversations 5–9, which supply no
feedback. The same isolated run uses these held-out conversations for
retrieval evaluation only, not for model or parameter selection.
