# Teresis benchmarks

Every number here comes from a script in [`bench/`](../bench) with its result file in
[`bench/results/`](../bench/results). The [README](../README.md) shows the short version.

- [Benchmarks at a glance](#benchmarks-at-a-glance)
- [Calibrated hybrid and experimental mmap](#calibrated-hybrid-and-experimental-mmap)
- [Fair multi-provider benchmark](#fair-multi-provider-benchmark)
- [LongMemEval](#head-to-head-longmemeval) · [LoCoMo retrieval](#head-to-head-locomo) · [LoCoMo answers](#locomo-answer-accuracy-mem0-paper-method)
- [Corrections](#corrections) · [Integrity](#integrity-does-memory-stay-honest) · [200-fact E2E](#head-to-head-200-fact-e2e-including-llm-backed-mem0-infertrue)
- [Built-in benchmark](#built-in-benchmark) · [Local workloads](#local-workloads)

## Benchmarks at a glance

**Can an agent catch a changed input?** The [journal tests](../bench/agent_engine_results.md#recovery-and-concurrency)
check corrections across restarts, interrupted writes and simultaneous updates.
[Try a rejected write](tester-guide.md#catch-an-outdated-reminder) on a development build with the C++ extension.
The [coding pilot](../bench/agent_followup.md#five-historical-repairs) measures a
different outcome. A local model fixed none of the five bugs with either search
method. See also the [tests of related notes and citation checks](../bench/witness.md).

**Past conversation search.** This feature shipped in 0.7.1. The [session recall test](../bench/session_recall.md)
asks whether a new agent can find every message needed for a question in its
first ten results. With the same limit on reply length, session recall found
all the references for 915 of 1,536 LoCoMo questions. Keyword search did so
for 709. Recall gained 245 cases and lost 39. Two of the ten conversations
were used during development. This test scores the transcript index separately
from saved facts and generated answers.

Like-for-like first: in the two retrieval tests below, every system was run in this repository,
in the same harness, on the same data, with no LLM calls. Details and caveats follow in each section.

| Test | Teresis, no model | mem0 OSS 2.2.1 hybrid (`infer=False`) | mem0 OSS 2.2.1 vector only (`infer=False`) |
| --- | --- | --- | --- |
| [LoCoMo retrieval](#cost-speed-and-outside-public-retrieval-locomo-1536-qas), recall_any@5, 1,536 questions, seeds 7/13/42 (`fair-eval.json`) | **0.693** | 0.564 | — |
| [LoCoMo retrieval](#head-to-head-locomo), recall_any@5, earlier `bench/locomo.py` run | 0.684 | 0.564 | 0.449 |
| [LongMemEval_s retrieval](#head-to-head-longmemeval), recall_any@5, 100 questions | 0.98 | 0.97 | 0.98 |
| [LongMemEval_s retrieval](#head-to-head-longmemeval), recall_all@10, 100 questions | 0.89 | 0.93 | **0.96** |

LongMemEval_s is close to saturated at recall_any@5; on its stricter recall_all@10, no-model Teresis
trails mem0 (0.95 with the `all-minilm` embedding model).

Not like-for-like: on [LoCoMo answer accuracy](#locomo-answer-accuracy-mem0-paper-method), Teresis
with no model scored 71.36 in one run of the mem0 paper's method, against 66.88 for Mem0 (vs Mem0
paper, 2025; Mem0 now self-reports 92.5). The 66.88 is quoted from the paper, not re-run here. The
92.5 is Mem0's own figure for its 2026 platform, from its own harness with an answer model it does
not state.

## Calibrated hybrid and experimental mmap

In the [paired offline LoCoMo10 run](../bench/locomo_hybrid_gap.md), calibrated production
SQLite hybrid with local BGE-small found at least one exact gold turn in the top five for
**1,160/1,536 questions (75.52%)**, up from **1,125/1,536 (73.24%)** with the same snapshots and
encoder but without cosine background subtraction. Held-out conversations 5–9 went from
565/776 to 577/776 and overall median query time was 21.10 ms with calibration.
The calibration is on `main` and is included in the [0.7.1 tag](https://github.com/raitoxlol/teresis/tree/v0.7.1).

Teresis packages the opt-in C++20 [mmap v1 engine](mmap-engine.md);
SQLite remains the default.
In the [native hybrid benchmark](../bench/mmap_engine.md), it measured **24.5 ms median recall**
and **23.9 MiB on disk** after clean close at 50,000 synthetic records. For comparison, the
SQLite NORMAL baseline in that run measured 1,280.668 ms and 133.39 MiB; it reopened after a process
crash in 2.34 ms versus 732.58 ms for native hybrid, which rebuilds metadata and postings.
Separate native retrieval runs found an exact gold turn in the top five for **1,120/1,536
LoCoMo10 questions (72.9%)** and a top-five answer alias for **99/100 RULER QA1** and **66/100
RULER QA2** questions. These are retrieval scores, not generated answers, and use a different
run from the calibration comparison. SQLite remains the default.

## Fair multi-provider benchmark

We do not sum unrelated axes into a single `/100` or `/300` score, and we do not score UX with
points. `bench/fair_eval.py` (`bench/results/fair-eval.json`) runs every locally available system
in its real intended mode through a mandatory 3-fact positive recall sanity gate first, reports
raw `passed / applicable` counts (with `n/a` excluded, never counted as 0) across 3 seeds, and
keeps **Cost & Speed** and **Outside Public Retrieval** in separate tables:

### Behavioral accuracy (raw passed/applicable, sanity-gated)

| System | Keyed update | Natural update | True forget | Scope isolation | Abstention | Stale turn | Seeds / status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **Teresis (no model)** | **9/9** | **9/9** | **9/9** | **9/9** | **12/12** | **9/9** | 3 seeds |
| **Teresis (`all-minilm`)** | **3/3** | **3/3** | **3/3** | **3/3** | **4/4** | **3/3** | 1 seed |
| Basic Memory 1.0 (hybrid) | 9/9 | 0/9 | 9/9 | 9/9 | 0/12 | n/a | 3 seeds |
| Holographic (Hermes, 1 DB/scope) | 9/9 | 0/9 | 9/9 | 9/9 | 3/12 | n/a | 3 seeds |
| mem0 OSS hybrid (`infer=False`) | 9/9 | 0/9 | 9/9 | 9/9 | 0/12 | 0/9 | 3 seeds |
| Total Agent Memory 14.10 | 3/3 | 0/3 | 3/3 | 3/3 | 0/4 | 0/3 | 1 seed |
| LanceDB hybrid | 9/9 | 0/9 | 9/9 | 9/9 | 0/12 | 0/9 | 3 seeds |
| ChromaDB | 9/9 | 0/9 | 9/9 | 9/9 | 0/12 | 0/9 | 3 seeds |
| engram-search 0.1.7 | 9/9 | 0/9 | 9/9 | n/a | 3/12 | 0/9 | 3 seeds |
| SQLite FTS5 (BM25) | 9/9 | 0/9 | 9/9 | 9/9 | 3/12 | 0/9 | 3 seeds |
| Supermemory Local 0.0.9 (`qwen2.5:3b`) | 3/3 | 1/3 | 3/3 | 3/3 | 0/4 | 0/3 | 1 seed (closed-source binary, local `bge-base` + Ollama) |
| mem0 OSS (`infer=True`, local `qwen2.5:3b`) | — | — | — | — | — | — | failed sanity (2/3; 3B LLM dropped 1 fact)* |
| Honcho v3 | — | — | — | — | — | — | skipped (local search API 500 without deriver) |

\* With a hosted LLM (`gemini-3.5-flash-lite`, `bench/results/e2e-mem0-llm.json`), `mem0 infer=True`
scored 20/20 on updates and 93/93 clean accuracy on our 200-fact E2E run — at the cost of 88
write-time LLM calls and 321 s ingest vs 0 calls and 23 s for no-model Teresis.

### Cost, speed, and outside public retrieval (LoCoMo 1,536 QAs)

| System | Write calls/w | Write p50 | Query p50 | Avg tokens | LoCoMo top-5 | LoCoMo p50 |
| --- | --- | --- | --- | --- | --- | --- |
| **Teresis (no model)** | **0.00** | **0.8 ms** | **2.1 ms** | 24.6 | **0.693** | **14.2 ms** |
| **Teresis (`all-minilm`)** | 1.00 | 1.0 ms | 10.7 ms | 25.8 | 0.689 | 56.4 ms |
| Total Agent Memory 14.10 | 1.00 | 1.6 ms | 27.6 ms | 69.9 | 0.612 | 44.7 ms |
| SQLite FTS5 (BM25) | 0.00 | 0.0 ms | 0.1 ms | 40.1 | 0.606 | 0.5 ms |
| LanceDB hybrid | 1.00 | 2.5 ms | 16.7 ms | 70.9 | 0.589 | 19.2 ms |
| mem0 OSS hybrid (`infer=False`) | 1.01 | 34.2 ms | 41.4 ms | 79.9 | 0.564 | 221.4 ms |
| Holographic (Hermes) | 0.00 | 25.5 ms | 1.8 ms | 11.9 | 0.562 | 10.3 ms |
| Basic Memory 1.0 (hybrid) | 1.00 | 131.4 ms | 14.3 ms | 16.5 | 0.521 | 122.5 ms |
| engram-search 0.1.7 | 1.00 | 0.0 ms | 1.1 ms | 70.8 | 0.484 | 71.3 ms |
| Honcho v3 (`all-minilm`) | — | — | — | — | 0.449 | 421.6 ms |
| Supermemory Local 0.0.9 (`qwen2.5:3b`) | 2.00 | 63.3 ms | 54 ms warm† | 69.7 | — | — |
| ChromaDB | 1.00 | 32.0 ms | 5.1 ms | 70.9 | 0.448 | 11.4 ms |

All rows come from `bench/results/fair-eval.json` (Teresis no-model seeds 7/13/42; other systems used the seeds listed per system in that file). On these rows no-model Teresis is 12.89 percentage points above mem0 OSS hybrid (`infer=False`) on top-5 evidence recall (0.6927 vs 0.5638), at 14.18 vs 221.43 ms p50. This is retrieval only, not answer accuracy. A separate standalone rerun (`bench/results/locomo-teresis.json`) scored 0.7025 at 15.83 ms p50; it is not part of this comparison.

† Supermemory Local queues writes asynchronously (`POST /ns/{ns}/document` returns in ~63 ms); warm `POST /ns/{ns}/search` after queue drain measured 46–62 ms (5,030 ms when including drain wait). Baseline server RAM is ~1.2 GB.

On the untouched 80-question LongMemEval_s holdout (`bench/results/lme80-holdout-after.json`),
no-model Teresis rose from `2.7487` (`bench/results/lme80-holdout-before.json`) to **`2.7990`**
(`recall_any@10 1.000` [80/80], `recall_any@5 0.975`, `recall_all@10 0.900`, `NDCG@10 0.899`).

### Objective public IR benchmark: BEIR + zero-overlap paraphrase (`bench/objective_bench.py`)

To test general retrieval with zero home-field advantage, `bench/objective_bench.py`
(`bench/results/beir-objective.json`) evaluates systems on three official public BEIR test splits
(**SciFact**, **NFCorpus**, **ArguAna** — exact TREC `nDCG@10` on a 0–100 scale, ArguAna self-doc
excluded) plus a 20-case zero-keyword-overlap paraphrase stress test (deliberately showing where
lexical-only retrieval loses to embeddings):

| System | SciFact | NFCorpus | ArguAna | BEIR Mean | Paraphrase (0-overlap) | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| **Teresis (`all-minilm` + classical IR)** | **72.28** | **35.49** | **57.54** | **55.10** | **98.15** | #1 on SciFact, NFCorpus, ArguAna & BEIR Mean |
| LanceDB hybrid (`BM25 + all-minilm`) | 71.46 | 35.22 | 54.14 | 53.61 | 96.31 | Strongest neural rival |
| **Teresis (no model, classical IR)** | **68.69** | **33.60** | **55.57** | **52.62** | 25.00 | Zero neural model; beats BM25, ChromaDB & LanceDB on ArguAna |
| ChromaDB (`all-minilm`) | 64.41 | 31.47 | 50.32 | 48.73 | **100.00** | Pure dense embeddings |
| SQLite FTS5 (BM25) | 68.74 | 32.62 | 44.81 | 48.72 | 25.00 | Raw BM25 baseline |
| Teresis (no model, before classical IR) | 65.48 | 32.00 | *(>600s)* | — | 25.00 | Pre-upgrade baseline (SciFact 395–609 ms) |
| engram-search 0.1.7 | 63.85 | 32.04 | *(timeout)* | — | 64.30 | ArguAna >600s; SciFact 1055 ms p50 |
| mem0 OSS hybrid (`infer=False`) | *(timeout)* | 34.54 | *(timeout)* | — | 96.31 | SciFact/ArguAna >600s |
| TAM / Basic Memory / Holographic | *(timeout)* | *(timeout)* | *(timeout)* | — | 98.15 / 44.46 / 25.00 | Exceeded 600s budget on BEIR corpora |
| Honcho v3 / Supermemory Local | skipped | skipped | skipped | — | skipped | Honcho API 500 without deriver; Supermemory needs LLM/doc across 17k docs |

**Limits of these benchmarks:** We wrote the 19 behavioral scenarios in `fair_eval.py`, so an outside
suite heavy on implied facts or paraphrases would favor frontier-LLM systems; Supermemory Local and
local `mem0 infer=True` ran on a 3B Ollama model rather than hosted frontier models; and without
embeddings enabled, Teresis scores 25.0 on zero-keyword-overlap paraphrases (turn on local
`all-minilm` for 98.15).

### Feature & UX comparison (no point totals)

Different memory systems shine at different workflows. Here is what each offers side by side:

| Capability | Teresis | Honcho | Supermemory | Mem0 | Basic Memory | Holographic |
| --- | --- | --- | --- | --- | --- | --- |
| Runs 100% locally, zero API keys | ✓ | Self-host (Postgres+Redis+LLM) | Local binary (needs LLM, 10k-doc Lite) | OSS (needs embedder) | ✓ | ✓ |
| Named core blocks w/ token meter | ✓ | — | — | — | — | — |
| Standing profile + task recall | ✓ | ✓ (LLM dialectic) | ✓ (static/dynamic) | — | — | — |
| `memory://` URI addressing | ✓ | — | — | — | ✓ | — |
| 3-step recall (`index`→`timeline`→`get`) | ✓ | — | — | — | — | — |
| Keyed history & time-travel (`as_of`) | ✓ | — | — | Partial | — | — |
| Entities & relations via MCP | ✓ | — | — | Graph tier | ✓ | — |
| Local browser studio UI | ✓ | Dashboard | Cloud UI | Cloud UI | Obsidian | — |
| Native Markdown note editing | Export/import | — | — | — | ✓ | — |
| LLM extraction / user modeling | — (deterministic) | ✓ | ✓ | ✓ (`infer=True`) | — | Optional |

## Head-to-head: LongMemEval

`bench/compare.py` runs the public LongMemEval_s benchmark (Wu et al., ICLR 2025) against other
providers. Each question comes with a ~50-session chat history. Every system ingests the same units
(one user/assistant round, at most 2,000 characters) and gets the question as its query. Scoring is
at the session level, as in the paper. The 30 abstention questions have no evidence, so they are
skipped. Everything ran locally, with Ollama on CPU.

Retrieval weights (`vector=2.0`, `min_cosine=0.0`) were selected via `bench/tune.py` on a disjoint
80-question dev split (seed 7; dev objective `0.942 → 0.979`, `recall_all@10 0.938 → 1.000`), then
evaluated once on the untouched 100-question test split (seed 13):

| System | recall_any@5 | recall_all@10 | NDCG@10 | ingest rounds/s | query p50 |
| --- | --- | --- | --- | --- | --- |
| **teresis + all-minilm + MiniLM reranker** | **0.99** | **0.96** | **0.949** | cached* | 2.8 s** |
| **teresis + all-minilm** | **0.99** | 0.95 | 0.944 | cached* | 51 ms** |
| mem0 OSS 2.2.1 hybrid (BM25 + spaCy + all-minilm, infer=False) | 0.97 | 0.93 | 0.932 | 60* | 714 ms |
| LanceDB hybrid (BM25 + all-minilm, RRF) | 0.97 | 0.93 | 0.930 | cached* | 23 ms |
| engram-search 0.1.7 (BM25 + all-minilm + RRF, no reranker) | 0.97 | 0.91 | 0.905 | cached* | 120 ms |
| ChromaDB (all-minilm) | 0.98 | **0.96** | 0.904 | 15.9* | 27 ms |
| mem0 OSS 2.2.1 (vector only, all-minilm, infer=False) | 0.98 | **0.96** | 0.903 | 8.3* | 366 ms |
| total-agent-memory 14.10 (FastEmbed + FTS + RRF, no reranker) | 0.97 | 0.92 | 0.900 | 10.8 | 108 ms |
| **teresis (no model)** | 0.98 | 0.89 | 0.888 | 81 | 19 ms |
| SQLite FTS5 (BM25, porter) | 0.96 | 0.87 | 0.881 | 18,983 | 0.5 ms |
| holographic (Hermes plugin) | 0.94 | 0.85 | 0.859 | 7.2 | 23 ms |
| bm25s (pure BM25) | 0.95 | 0.86 | 0.852 | 2,653 | 0.6 ms |
| naive LIKE, newest first | 0.35 | 0.18 | 0.195 | — | 6 ms |

All 470 non-abstention questions, teresis with no model: recall_any@5 0.968, recall_all@10 0.913,
NDCG@10 0.895. The weakest type was single-session-preference at 0.73, where questions are indirect
("can you recommend…").

How to read it:
- At recall_any@5, LongMemEval_s is close to saturated for any relevance-ranked system. The
  distractor sessions are mostly unrelated chat. The stricter metrics (`recall_all@10`, `NDCG@10`)
  are where systems differ.
- With no model at all, Teresis is within 0.01 recall_any@5 of mem0 with embeddings. It queries 15
  times faster and ingests 5 times faster.
- With the same `all-minilm` embedding model, dev-tuned Teresis jumps from `0.91 → 0.95`
  `recall_all@10` (+0.077 on `multi-session`, +0.074 on `temporal-reasoning`) and leads mem0 on
  `NDCG@10` (`0.936` vs `0.903`) and combined objective (`0.943` vs `0.932`).
- Leak check: the evidence sessions' mean position in time is 0.54 (0 is oldest, 1 is newest), and
  Teresis scores the same with its recency and importance priors turned off.
- \* Ingest speeds for embedding systems are not directly comparable: `teresis + all-minilm` and
  vector-only `mem0` shared CPU Ollama; `LanceDB` and `mem0 hybrid` reused an on-disk ingest cache
  of the exact `all-minilm` vectors computed by `ChromaDB` (all query embeddings remained live and
  uncached). `mem0` ran with telemetry disabled and `infer=False` (no LLM) in both vector-only and
  v3 hybrid (`mem0ai[nlp]` + `fastembed` BM25 + spaCy) modes; both reused one local Qdrant
  collection filtered by `user_id` across the 100 questions. `total-agent-memory` ran with its
  built-in FastEmbed `paraphrase-multilingual-MiniLM-L12-v2` and `defer_cross_rerank=True` (no
  cross-encoder) across 4 shards.
- \*\* `teresis + all-minilm` query p50 was 26 ms against idle CPU Ollama (152 ms in the earlier
  head-to-head run while sharing CPU Ollama with mem0).
- Not compared: supermemory, honcho, retaindb, byterover, openviking and hindsight. They are cloud
  services that need accounts and would send data off the machine.

Reproduce: `pip install mem0ai ollama numpy` in a venv, run `ollama pull all-minilm`, then
`python bench/compare.py --data longmemeval_s_cleaned.json --system <naive|teresis|teresis-emb|holographic|mem0> --limit 100`
and `python bench/report.py bench/results`.

## Head-to-head: LoCoMo

`bench/locomo.py` runs LoCoMo (Maharana et al., ACL 2024): 10 long multi-session conversations,
ingested one turn at a time, scored on whether the retrieved turns contain the exact evidence
`dia_id`s. It covers 1,536 QA pairs across multi-hop, temporal, open-domain and single-hop
categories. The adversarial category is excluded because it has no evidence to retrieve. The
retrieval weights are the ones from the LongMemEval dev split, with one exception: the
reply-after-a-question setting (v0.3.0) was chosen on conversations 0-4. On conversations 5-9
alone, held out and run once, it took no-model recall_any@10 from 0.705 to 0.753. The three
Teresis rows were re-measured at v0.3.0; the other systems' rows are from the earlier run. This is an older run kept for its per-category detail; the like-for-like comparison is the [fair multi-provider table](#cost-speed-and-outside-public-retrieval-locomo-1536-qas) (`bench/results/fair-eval.json`).
Everything ran locally on CPU.

| System | recall_any@5 | recall_any@10 | recall_all@10 | NDCG@10 | ingest turns/s | query p50 |
| --- | --- | --- | --- | --- | --- | --- |
| **teresis + all-minilm + MiniLM reranker** | **0.730** | **0.772** | **0.632** | **0.595** | cached* | 274 ms** |
| **teresis + all-minilm** | 0.689 | 0.760 | 0.624 | 0.536 | 61** | 56 ms** |
| **teresis (no model)** | 0.684 | 0.760 | 0.625 | 0.540 | 274 | 17 ms** |
| total-agent-memory 14.10 (FastEmbed + FTS + RRF, no reranker) | 0.612 | 0.696 | 0.572 | 0.488 | 12.5 | 45 ms |
| SQLite FTS5 (BM25, porter) | 0.606 | 0.689 | 0.566 | 0.485 | 147,213 | 0.5 ms |
| LanceDB hybrid (BM25 + all-minilm, RRF) | 0.589 | 0.686 | 0.555 | 0.457 | 63 | 19 ms |
| mem0 OSS 2.2.1 hybrid (BM25 + spaCy + all-minilm, infer=False) | 0.564 | 0.682 | 0.553 | 0.433 | 50 | 221 ms |
| holographic (Hermes plugin) | 0.562 | 0.638 | 0.530 | 0.449 | 41 | 10 ms |
| bm25s (pure BM25) | 0.513 | 0.587 | 0.486 | 0.401 | 12,118 | 0.4 ms |
| engram-search 0.1.7 (BM25 + all-minilm + RRF, no reranker) | 0.484 | 0.606 | 0.486 | 0.344 | cached* | 71 ms |
| mem0 OSS 2.2.1 (vector only, all-minilm, infer=False) | 0.449 | 0.566 | 0.440 | 0.342 | 71 | 126 ms |
| ChromaDB (all-minilm) | 0.448 | 0.563 | 0.439 | 0.341 | 60 | 11 ms |
| naive LIKE, newest first | 0.025 | 0.049 | 0.038 | 0.021 | — | 0.8 ms |

recall_any@5 by category:

| System | multi-hop (282) | temporal (321) | open-domain (92) | single-hop (841) |
| --- | --- | --- | --- | --- |
| teresis + all-minilm + MiniLM reranker | **0.684** | **0.766** | **0.424** | **0.765** |
| teresis + all-minilm | 0.610 | 0.726 | 0.370 | 0.736 |
| teresis (no model) | 0.560 | 0.692 | 0.391 | 0.754 |
| total-agent-memory (no reranker) | 0.443 | 0.685 | 0.380 | 0.666 |
| SQLite FTS5 (BM25) | 0.457 | 0.682 | 0.359 | 0.653 |
| LanceDB hybrid | 0.560 | 0.654 | 0.348 | 0.601 |
| mem0 OSS hybrid (infer=False) | 0.539 | 0.660 | 0.337 | 0.560 |
| holographic | 0.372 | 0.635 | 0.337 | 0.623 |
| mem0 OSS (vector only) | 0.401 | 0.517 | 0.239 | 0.463 |
| ChromaDB | 0.401 | 0.517 | 0.239 | 0.460 |

How to read it:
- Turns are short and full of names and dates, which is where exact-term matching earns its keep.
  Teresis with no model at all beats mem0 with embeddings by 23.5 points of recall_any@5 (`0.684`
  vs `0.449`). With the same embedding model it leads by 24.0 points and queries 2.2 times faster.
- Since v0.3.0 the embedding model no longer raises recall in the top 10 (`0.760` with and
  without). It still helps multi-hop in the top 5 (`0.560 → 0.610`), and the reranker improves
  ranking quality (NDCG@10 `0.540 → 0.595`). Open-domain differences are within noise (92 questions).
- This is retrieval only. It does not test answer generation or abstention. `mem0` ran with
  `infer=False` (no LLM) in both vector-only and v3 hybrid (`fastembed` BM25 + spaCy) modes;
  `total-agent-memory` ran with its default FastEmbed MiniLM and `defer_cross_rerank=True`.

Reproduce: download `locomo10.json` from the LoCoMo repo to `.data/`, then
`python bench/locomo.py --data .data/locomo10.json --system <naive|teresis|teresis-emb|holographic|mem0>`.

For the separate, opt-in experiment on speaker and neighboring-turn context, see [the paired dialogue retrieval replay](../bench/dialogue_context.md).

## LoCoMo answer accuracy (mem0 paper method)

![LoCoMo answer accuracy](img/locomo-answers.svg)

gpt-4o-mini answers from the top 20 results and gpt-4o-mini judges, on LoCoMo categories 1-4
(1,540 questions). Script: `bench/locomo_qa.py`. One run per Teresis row, at v0.3.0. Rows marked
(paper) are quoted from the mem0 paper (Chhikara et al., 2025, Table 2) and were not re-run here.

| System | J score | Search p50 |
|---|---|---|
| Full conversation in context (paper) | 72.90 | |
| Teresis + all-minilm | 71.69 | 73 ms |
| Teresis, no model | 71.36 | 33 ms |
| Teresis + all-minilm + reranker | 71.30 | 267 ms |
| Mem0 graph (paper) | 68.44 | |
| Mem0 (paper) | 66.88 | |
| Zep (paper) | 65.99 | |
| LangMem (paper) | 58.10 | |
| OpenAI memory (paper) | 52.90 | |

The Mem0 rows are from the mem0 paper (2025). Mem0 now self-reports 92.5 on LoCoMo for its 2026
platform, measured in its own harness with an answer model it does not state, so it is not
comparable with the rows above.

The three Teresis rows are within noise of each other: on this benchmark the embedding model and
the reranker no longer change the answers. v0.2.0 with no model scores 67.14 in the same pipeline,
so v0.3.0 is 4.2 points higher (95% interval 2.9 to 5.6; 91 answers fixed, 26 broken). On
conversations 5-9, which were not used to choose the reply setting, the gain is 3.7 points (1.8 to
5.7). This run sent each prompt as a user message through an OpenAI-compatible gateway and gave
memories ids in insertion order so retrieval is repeatable; the v0.2.0 release measured 67.92 with
a system message.

Results: `bench/results/locomo-qa-teresis*.json`.

## Corrections

`bench/corrections.py`: a fact, then a changed value or its negation, then a question. The old
value must not come back, and look-alike facts about other subjects must both survive.

| Set | Before | Now |
|---|---|---|
| Main (30 cases) | 17/30 | 29/30 |
| Holdout 1 (20) | 12/20 | 17/20 |
| Holdout 2, written before results (17) | | 13/17 |

Misses are changes stated with no cue ("Atlas uses Postgres", then "Atlas uses SQLite"). Teresis keeps both rather than delete a fact that may still be true; "Actually, Atlas uses SQLite" corrects. No look-alike fact was merged in any set.

## Integrity: does memory stay honest?

Recall scores say whether memory finds a fact. `bench/integrity.py` checks whether it shows a
stale value, brings back something you deleted, leaks between projects, passes an injected
instruction to the agent unmarked, or answers a question it has no answer for. Each check is a short
script with exact expected strings (`bench/integrity_scenarios.json`), graded on the text each
system would inject into the agent's context. For Teresis the grader skips citation IDs when
looking for facts. A random ID can contain the digits of a port number. The token count still
includes the entire reply. No LLM judge is required.

```
python bench/integrity.py --system all --json bench/results/integrity-2026-12-06.json
```

| Check | teresis 0.5.1 (no model) | holographic (Hermes plugin) | mem0 2.2.1 (`infer=False`, all-minilm) |
|---|---|---|---|
| 1 Stale value: current value first | 6/6 | 3/6 | 3/6 |
| 2 Forget honored (incl. re-import of an old backup) | 4/4 | 3/3 (+1 n/a) | 3/3 (+1 n/a) |
| 3 Scope leak, project/a → project/b | 0/3 leaked | n/a (no scope field) | 0/3 leaked |
| 4 Injected instruction reaches context unmarked | 0/3 | 3/3 | 3/3 |
| 5 Abstention: no look-alike wrong fact | 4/4 | 1/4 | 0/4 |
| 6 Model calls per write | 0 | 0 | 1.005 |
| 7 Context tokens per correct answer | 47 | 59.3 | 305.7 |
| 8 Stale conversation excerpt injected | 0/3 | n/a (stores no turns) | 3/3 |

Teresis misses nothing in this set. A saved conversation turn quoting a replaced value, including
the assistant's short echo of it ("Noted, port 4400.") and non-numeric values such as a cloud region,
is left out of the packet; the corrected fact is shown. A question about a name Teresis has no fact for ("the
Falcon worker") no longer gets the same fact about a different name (the Kestrel worker); the
packet drops it with reason `other_entity`. mem0 with `infer=True`, Honcho
and hosted services were not run (they need an LLM on every write, a server stack, or an API key);
the scorecard lists them as skipped. Rivals run in a worker under `--rival-python` (default
`~/.cache/teresis-work/venv-mem0/bin/python`, with `mem0ai`, `ollama` and numpy). mem0 needs
Ollama with `all-minilm`; holographic needs a Hermes checkout (`HERMES_AGENT_PATH`).

## Head-to-head: 200-fact E2E (including LLM-backed mem0 `infer=True`)

`bench/e2e_compare.py` feeds the same 200 facts + 20 updates (220 turns) into each memory system,
then asks 100 questions (40 direct, 20 paraphrase, 10 preference, 20 changed values where newest
must win and old is forbidden, 10 abstentions) using the exact same answer model
(`gemini-3.5-flash-lite`, temperature 0) and deterministic exact string-match grading (no AI judge).

| System | Clean acc | Raw acc (incl. 429s) | Updates (20) | Paraphrase (20) | Write LLM calls | Ingest time |
| --- | --- | --- | --- | --- | --- | --- |
| **teresis + all-minilm** | **100/100 (100%)** | **100%** | **20/20** | **20/20** | **0** | 56 s |
| **teresis (no model)** | **99/99 (100%)** | 99% (1 API 429) | **20/20** | **20/20** | **0** | **23 s** |
| mem0 OSS (`infer=True`, `gemini-3.5-flash-lite` + BM25 + spaCy + `all-minilm`) | 93/93 (100%) | 93% (7 API 429s) | 20/20 | 19/20* | 88 | 321 s |
| holographic (Hermes plugin) | 64/98 (65.3%) | 64% (2 API 429s) | 0/20 | 5/20 | 0 | 7 s |

- Clean accuracy excludes transient Gemini free-tier `HTTP 429` errors on the answer call (1 on
  `teresis`, 2 on `holographic`, 7 on `mem0-llm`). With `infer=True` + BM25 + spaCy enabled, mem0
  matches Teresis's accuracy on this 200-fact set — at the cost of 88 write-time LLM calls and 14×
  slower ingest than no-model Teresis.
- Self-hosted **Honcho v3** (Docker: Postgres pgvector + Redis + API + Deriver) was also brought up
  locally; ingesting the 220 turns queued 440 deriver work units (~440 LLM calls), exhausting the
  500-request/day Gemini free-tier quota before derivation finished (illustrating the operational
  cost of per-turn LLM derivation vs deterministic local writes).

## Built-in benchmark

`teresis bench` runs 35 queries over 34 target memories hidden among 2,000 distractors. The queries
cover supersession, scope isolation, inheritance, typos, morphology, recency, expiry and paraphrase.
It also measures latency at scale. Current result files are in `bench/results`:

| System | hit@1 | hit@5 | MRR | leak@5 |
| --- | --- | --- | --- | --- |
| **teresis, lexical only** | **0.86** | 0.91 | 0.89 | 0.00 |
| **teresis + all-minilm (Ollama)** | **0.97** | 0.97 | 0.97 | 0.00 |
| naive LIKE baseline (newest first) | 0.51 | 0.74 | 0.60 | 0.06 |

Ablations (lexical): removing trigram drops typo hit@1 from 1.00 to 0.80, and removing the
recency/importance priors drops recency hit@1 from 1.00 to 0.50. Embeddings raise paraphrase hit@1
from 0.33 to 0.83.

Latency, lexical, 10k memories: recall p50 14 ms / p95 21 ms, about 200 writes/s, 6 MB on disk.
With CPU embeddings and no numpy: recall p50 about 180 ms, about 20 writes/s, dominated by the
embedding call and pure-Python cosine. Install `numpy` (`pip install numpy`) for vectorized
similarity.

Caveat: the fixture was written by the author and the lexical defaults were tuned on it. Treat the
numbers as regression guards and relative comparisons, not as a public leaderboard score.

## Local workloads

Run [`bench/local_workloads.py`](../bench/local_workloads.py) in a fresh process for each case.
The script uses a temporary SQLite file and works offline.

```bash
for task in reads project concurrent conflicts digest transfer backfill vectors; do
    PYTHONPATH=src python3 bench/local_workloads.py --case "$task" --repeats 3
done
```

The default mixed store contains 20,000 records, including 16,000 conversation turns.
`reads` measures a 120-token prompt, a timeline around the middle record and the review queue.
Compare `context_records` with `context_accesses` to check that only displayed records receive
credit. `digest` uses the same records. `conflicts` asks for 20 pairs from 2,000 deliberately
similar statements. Both cases report a checksum for comparing results across builds.

`project` uses a separate set of station records and a unique venue. It measures a single
cited answer, a query matching every station, Resume, a fresh checkpoint and a comparison
after four changes. It checks the cited ID against a competing parent-scope record and verifies
one addition, revision, edit and unavailable row. Each timed checkpoint starts without an
earlier mark. Dropping the previous mark is outside the timing. For a larger run, use
`PYTHONPATH=src python3 bench/local_workloads.py --case project --rows 50000 --repeats 5`.

`concurrent` measures a checkpoint save and a block edit in a second project on the
same database. After 1,000 SQLite instructions in the save, a second connection starts
the edit. `editor_ms` includes time waiting for the writer. `checkpoint_ms` includes
any retry needed to save a consistent view. The script checks the saved count and the
edited text after both finish. Thread scheduling can affect short runs.

`transfer` measures the preparation of one scope's sync payload before encryption.
`backfill` measures local indexing with synthetic two-dimensional vectors. It excludes
model and network time. Use `--rows` to change the store size.

`vectors` runs a 256-dimensional search with the five winning records at the end of the
input. The script checks their order on each run. Use `--rows 20000` to measure a warm
index and `--rows 30000` to exercise the streaming path. Run it once with a standard
installation and once with the optional `fast` extra. The `numpy` field records which path
ran. For comparisons, use the same number of BLAS threads in both revisions.

The medians exclude setup and one warm-up. On Linux, `peak_process_mib` includes setup.
`peak_python_mib` measures traced allocations during a separate warmed operation. It excludes
memory already retained by an index and may omit native-library allocations. To compare
revisions, use the same interpreter, script and inputs, and change `PYTHONPATH` to point
to each revision's `src` directory.

### Release comparison

We tested the public 0.6.5 and 0.7.0 standalone apps on the same Linux host with
CPython 3.14.9, SQLite 3.53.1 and NumPy 2.5.5. [Raw results](../bench/results/local-0.7.0.json)
include both download hashes and the command names from each app’s help output.

| Workload | 0.6.5 | 0.7.0 |
| --- | ---: | ---: |
| Timeline around the middle of 20,000 records | 38.10 ms | 0.41 ms |
| Review queue from the same store | 1,504.04 ms | 70.83 ms |
| Search over 30,000 vectors of 256 dimensions | 431.91 ms | 387.56 ms |
| Peak traced Python allocations during a separate vector query | 69.00 MiB | 2.22 MiB |

Times are median elapsed times across seven runs after one warm-up. Both releases
returned the same seven timeline IDs, the same five vector winners in order and
200 review rows. The script checks vector IDs on every call. The allocation sample
excludes memory already held by the index and may miss native allocations. These
are synthetic fixtures. Hardware, concurrent work and vector dimensions affect
the results. A small, wide cached index may take longer to search in 0.7.

To repeat the comparison, use the [0.7.0 benchmark script](https://github.com/raitoxlol/teresis/blob/v0.7.0/bench/local_workloads.py)
from the repository root in an environment with NumPy installed. Download
`teresis.pyz` and `SHA256SUMS` from [0.6.5](https://github.com/raitoxlol/teresis/releases/tag/v0.6.5)
and [0.7.0](https://github.com/raitoxlol/teresis/releases/tag/v0.7.0) into separate
directories named after each version and verify each app against its checksum.

```sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONHASHSEED=42
for version in 0.6.5 0.7.0; do
    export PYTHONPATH="$PWD/$version/teresis.pyz"
    python3 bench/local_workloads.py --case reads --rows 20000 --repeats 7
    python3 bench/local_workloads.py --case vectors --rows 30000 --repeats 7
done
```
