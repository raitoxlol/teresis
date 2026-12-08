# Teresis

<!-- mcp-name: io.github.raitoxlol/teresis -->

*τήρησις* ("faithful keeping") — shared local memory for your AI agents. Tell Claude Code, Codex,
Hermes, or Cursor something once, and every agent remembers it, updates it when things change, and
keeps it safely on your machine in one SQLite file.

Website: https://www.raitox.tech/teresis · Comparison: https://www.raitox.tech/teresis/compare · License: Apache 2.0 (`LICENSE`).

Teresis works out of the box with no API key, no cloud account, and no model download. Want semantic
search for paraphrased questions? Point `TERESIS_EMBED` at Ollama or any OpenAI-compatible server
whenever you like. Saving memories never needs an LLM call either way.

## Quickstart

Install with [Homebrew](https://brew.sh) (macOS and Linux):

```bash
brew install raitoxlol/tap/teresis
teresis setup && teresis doctor --proof
```

`teresis setup` wires Claude Code, Codex, and Cursor to one shared memory file (pass
`--hermes-profile default` or run `teresis hermes install --activate` to activate Hermes and
auto-import existing `MEMORY.md` / `USER.md`), and `teresis doctor --proof` confirms
remember → recall → cleanup in milliseconds.

Without Homebrew, run directly from GitHub with [uv](https://docs.astral.sh/uv/):

```bash
uvx --from git+https://github.com/raitoxlol/teresis teresis --help
```

## Start with Hermes

With Hermes installed, one command activates Teresis on your default profile:

```bash
teresis hermes install --activate --profile default
hermes --profile default memory status
```

Look for `Provider:  teresis` and `Status:    available`, then start a new session. See
[Hermes Agent](#hermes-agent) for named profiles and storage options, or
[docs/tester-guide.md](docs/tester-guide.md) for a 5-minute walkthrough.

## What makes Teresis feel effortless

We studied the best ideas from every major agent memory tool and built them cleanly into one local file:

- **Named core memory blocks** (`teresis blocks`, `memory_blocks`): always-in-prompt blocks like `user`, `project`, and `rules` with live character and token meters.
- **Standing profile + task recall** (`memory_context`): separates what is always true about you from what matches the current task — and clearly says when nothing matched instead of guessing.
- **Direct `memory://` links & 3-step recall** (`memory_recall(detail="index")` → `memory_timeline` → `memory_get`): inspect small summaries first, open nearby context, and pull full text only when needed.
- **Automatic updates with full history**: changing a port, preference, or schedule swaps in the latest value while keeping the timeline inspectable.
- **Entities, relations & local Memory Studio** (`teresis ui`, `memory_graph`): browse **Blocks**, **Timeline**, **Graph**, **Conflicts**, and **Review** right in your browser.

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
| **Teresis (no model)** | **0.00** | **0.8 ms** | **2.1 ms** | 24.6 | **0.703** | **15.8 ms** |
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

## Why it is built this way

Agent memory differs from document RAG. Agents write constantly, repeat themselves, and change
their minds. Several of them may also share one store at the same time. Teresis is designed around
the write path as much as the read path:

| Problem | What Teresis does |
| --- | --- |
| Agents save the same fact repeatedly | Exact duplicates (after normalization) and near duplicates (Jaccard ≥ 0.9) reinforce the existing memory instead of adding rows. |
| Facts change ("we moved to Postgres") | A `key` makes a memory an updatable slot. The new value supersedes the old one, and `history`/`as_of` keep the full timeline. A new memory that strictly refines an old one supersedes it automatically. |
| Projects leak into each other | Scopes are paths (`global`, `user`, `project/atlas`, `project/atlas/agent-x`). Recall sees the scope plus its parents, never its siblings. |
| Agents misspell and inflect words | BM25 over a Porter-stemmed FTS5 index, plus a trigram index for fuzzy matching (`postgress` → PostgreSQL). |
| Paraphrased questions | Optional embeddings (Ollama or any OpenAI-compatible server) add a semantic channel. Without them Teresis stays fully functional and lexical. |
| Stale and temporary facts | Recency, importance, reinforcement and pinning act as gentle tie-breakers. `ttl_days` makes memories expire. |
| Context windows are finite | `budget_tokens` packs the best memories that fit. `context()` returns a ready-to-inject block. |
| Many agents, one store | WAL mode, `BEGIN IMMEDIATE` writes, busy timeouts. The test suite runs 4 processes writing concurrently. |
| Secrets leak into memory | Write-time pattern rules redact API keys, Bearer/JWT tokens, private keys, and inline passwords before storage or embedding. Recall queries get the same scrub before they reach an embedding endpoint. |

### Retrieval

Each query runs up to three channels against the active, in-scope set:

1. FTS5 BM25 (Porter stemming; columns weighted content 1.0 / tags 0.6 / key 1.5; channel weight 1.0)
2. Trigram fuzzy match (kept only when ≥ 50% of the query's trigrams appear; channel weight 0.35)
3. Cosine similarity over unit vectors (when an embedder is configured; channel weight 2.0, `min_cosine=0.0`)

Scores are normalized per channel and combined as a weighted mean. Then priors are applied:
`relevance × recency(30-day half-life, ≤15%) × importance(±10%) × reinforcement × pinned`.
Optional greedy MMR diversification (`Weights(mmr=...)`) is off by default (`0.0`).

Reciprocal-rank fusion was tried first and measured worse. It flattens BM25 margins (rank 1 vs rank 6
becomes 1.00 vs 0.92), so priors overrode real relevance. Exact-match hit@1 was 0.57 with RRF and
1.00 with score fusion.

## What it borrows from other memory providers

I read the 8 providers bundled with Hermes (mem0, supermemory, holographic, honcho, hindsight,
retaindb, byterover, openviking) and the designs of Zep/Graphiti and Letta. Teresis keeps the ideas
that work locally without an LLM:

| Idea | From | In Teresis |
| --- | --- | --- |
| Reconcile writes against existing memories instead of appending | mem0 | Dedup, refinement and keyed supersession on every write |
| Facts have validity intervals; old values stay queryable | Zep/Graphiti | `superseded_at`, `history`, `recall(as_of=...)` |
| Always-in-context core memory vs searchable archive | Letta | `pinned` + `context()` vs `recall()` |
| Agents rate memories; trust rises and falls | holographic | `memory_feedback` |
| Surface contradictions for cleanup | holographic | `memory_conflicts` |
| Capture conversation turns automatically | supermemory, mem0 | Episodes, kept out of fact recall |
| Non-primary agent contexts must not write | supermemory | Read-only in subagent, cron and flush |

Deliberately not borrowed: LLM-based extraction on every turn (mem0, honcho). It costs a model call per
turn, is non-deterministic, and needs a network or a large local model. Teresis stays deterministic.
The agent saves what matters through tools, and rules catch explicit preferences and decisions.

## Benchmarks at a glance

Like-for-like first: in the two retrieval tests below, every system was run in this repository,
in the same harness, on the same data, with no LLM calls. Details and caveats follow in each section.

| Test | Teresis, no model | mem0 OSS 2.2.1 hybrid (`infer=False`) | mem0 OSS 2.2.1 vector only (`infer=False`) |
| --- | --- | --- | --- |
| [LoCoMo retrieval](#head-to-head-locomo), recall_any@5, 1,536 questions | **0.684** | 0.564 | 0.449 |
| [LongMemEval_s retrieval](#head-to-head-longmemeval), recall_any@5, 100 questions | 0.98 | 0.97 | 0.98 |
| [LongMemEval_s retrieval](#head-to-head-longmemeval), recall_all@10, 100 questions | 0.89 | 0.93 | **0.96** |

LongMemEval_s is close to saturated at recall_any@5; on its stricter recall_all@10, no-model Teresis
trails mem0 (0.95 with the `all-minilm` embedding model).

Not like-for-like: on [LoCoMo answer accuracy](#locomo-answer-accuracy-mem0-paper-method), Teresis
with no model scored 71.36 in one run of the mem0 paper's method, against 66.88 for Mem0 (vs Mem0
paper, 2025; Mem0 now self-reports 92.5). The 66.88 is quoted from the paper, not re-run here. The
92.5 is Mem0's own figure for its 2026 platform, from its own harness with an answer model it does
not state.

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
Teresis rows were re-measured at v0.3.0; the other systems' rows are from the earlier run.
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

For the separate, opt-in experiment on speaker and neighboring-turn context, see [the paired dialogue retrieval replay](bench/dialogue_context.md).

## LoCoMo answer accuracy (mem0 paper method)

![LoCoMo answer accuracy](docs/img/locomo-answers.svg)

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
system would inject into the agent's context. No LLM judge. Reruns are byte-identical.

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

## Live in Hermes

The two benchmarks above score retrieval. `bench/hermes_live.py` runs a real Hermes agent end to end
(`gpt-6.1-terra`, medium reasoning, fast mode off) with one fresh process per session. Facts are told
in earlier sessions, then each question is asked in a new session with nothing restated. Grading is
string match, with no LLM judge. The comparison is Hermes with Teresis against stock Hermes with only
its built-in memory file.

200 facts were told, 5 per session: 120 direct facts (ports, IPs, versions), 40 where the question
shares only the project name with the fact, 20 preferences and 20 that later change value. 100
questions were asked, including all 20 changed values and 10 about things never told.

| | Teresis | Stock Hermes |
| --- | --- | --- |
| Total | **100/100** | 60/100 |
| Direct facts (40) | 40 | 21 |
| Paraphrased questions (20) | 20 | 13 |
| Preferences (10) | 10 | 3 |
| Changed values, newest must win (20) | 20 | 13 |
| Never told, must say so (10) | 10 | 10 |
| Median answer time | 12.0 s | 10.4 s |

With 200 facts the built-in memory file (3,200 characters) overflows. Stock Hermes answers "I don't
know" for what it lost, or gives the old value of a changed fact. It never invented an answer.
Lookup in the Teresis store took a median of 6.6 ms (p95 8.5 ms) over 520 KB, and the answer was in
the injected context for all 30 questions sampled.

Caveats:
- A 30-fact version of the same run was a tie (29/30 each). The built-in memory file holds that many,
  so the gap only appears once memory outgrows it.
- Both arms ran the same questions with seed 42. One run per arm, so there is no variance estimate.
- The embedding variant did not run: Hermes does not forward `TERESIS_EMBED*` env vars to
  providers, so that arm stored no vectors. Set `embed` and `embed_model` under `plugins.teresis`
  instead. Even without embeddings Teresis scored 100%, because every answerable question shares a
  project name with its fact (only the 10 never-told questions have no such cue), so this run cannot show
  what embeddings add.
- Answers were re-graded once after fixing the grader: "4,249" now matches `4249`, and "I don't
  remember" counts as a refusal. It applied to every arm, and the results files say so.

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

## Use

After `brew install raitoxlol/tap/teresis` (or with the uvx prefix from [Install](#install)):

```bash
teresis remember "Atlas uses PostgreSQL 16" -s project/atlas --key atlas.database
teresis recall "atlas db" -s project/atlas --explain
teresis context -s project/atlas -q "fix the migration" --budget 800
teresis history -s project/atlas --key atlas.database
teresis conflicts -s project/atlas              # likely contradictions, for cleanup
teresis recall "atlas db" --as-of 2026-03-01    # time-travel: unix time or ISO 8601 (naive = UTC)
```

Development, from a checkout with no install: run `PYTHONPATH=src python3 -m teresis ...` in place
of `teresis ...`.

The database defaults to `$TERESIS_DB`, else `~/.local/share/teresis/memory.db`.

### Inspect it: `teresis ui`

A local, read-mostly inspector over the same SQLite file — no server, no build step, binds to
`127.0.0.1`:

```bash
teresis ui                 # http://127.0.0.1:7878/
teresis ui --port 7900 --no-browser
```

Browse by scope, search with the real recall engine, open a memory to see its versions and
entities, then pin, edit (new version) or forget it. Writes need
`Authorization: Bearer $TERESIS_UI_TOKEN` when that variable is set.

The **Review** lane lists quarantined auto-captured memories with their origin, trust,
corroboration and time to expiry. The **Conflicts** lane pairs likely contradictions side by side
with their overlap score, scope and timestamps so you can open either memory and inspect its history.
**Keep newer** or **Keep older** supersedes the other one (its history stays visible), and
**Not a conflict** hides that pair for good without touching either memory.
**Promote** makes one a standing memory and **Reject** soft-deletes it; candidates are never injected into agent prompts before that review. When the
server starts with rows waiting, `teresis ui` prints the count in the terminal.

### Wire every agent at once: `teresis setup` + `teresis doctor`

```bash
teresis setup --dry-run    # show what would change
teresis setup              # pin Claude Code, Cursor and Codex to one absolute DB path
teresis doctor             # probe the DB and check saved launchers; does not start agents
```

Use the same `--db /absolute/path/memory.db` with both commands to select a custom store.
Without it, setup resolves the current DB default once, so a desktop client launched with a
different environment does not silently open a different file. Setup updates only the Teresis
server entry. Updating and checking an existing Codex TOML config requires Python 3.11+ or
optional `tomli` on Python 3.10.

The general `setup` installs Hermes provider files only and reports partial rather than silently
switching a profile. An occupied `plugins/teresis` is left unchanged, not verified, repaired, or
upgraded; if `plugins/` is symlinked, no new slot is installed. To refresh or repair a known
CLI-made copy (not a native install or linked checkout), use
`teresis hermes install --home /path/to/profile`; use Hermes native management for other installs.
Use the explicit profile command below to select Teresis and pin the same absolute database. Setup
exits nonzero if any selected client failed or is partial. Use `--only claude-code,cursor,codex`
for desktop MCP wiring alone.

`doctor` performs a write/recall/forget probe, checks the graph and optional embedder, and verifies
the saved desktop launcher targets that DB. For Hermes it reads `$HERMES_HOME` (or `~/.hermes`) and
each profile under it: a profile that selects Teresis passes when its plugin files are not older
than the CLI and its database opens at a supported schema, and a stale copy fails with the
command that refreshes it. A profile with the plugin installed but not selected fails only when no
profile uses Teresis. It does not verify a running desktop or Hermes session. For an end-to-end
check, write a disposable fact in one agent and recall the same ID and scope in another, then
remove the test fact.

### Entities and multi-hop recall

Facts that share no words still connect through the things they name. Teresis extracts entities
deterministically (no LLM): `[[wiki links]]`, `@mentions`, hosts, paths, `owner/repo`, and
proper-noun spans. An inferred entity becomes traversable once it appears in two memories, so
one-off sentence-initial words never pollute the graph.

```bash
teresis link <id> "Priya" --kind person     # explicit, always traversable
teresis links <id>                          # what this memory is attached to
teresis entities --limit 20                 # the graph, by memory count
teresis entities --rebuild                  # deterministic re-index of all content
```

Recall then adds one entity hop (`Weights(entity_hop=0.45)`), so *"Priya is on leave"* surfaces
when you ask about *"the billing service"* if *"Priya owns the billing service"* ranked first.
Scope rules still apply, and `--explain` shows `why: {entity_hop: priya}`. Set
`TERESIS_WEIGHTS='{"entity_hop": 0}'` (or pass `Weights`) to turn it off.

### Typed relations

Some claim-shaped facts also produce one typed tuple at write time. The predicate set is closed:
`prefers`, `uses`, `listens_on`, `located_in`, `scheduled_at`. Editor/database/host/port/city/deploy/time
rules map into it; rules with no useful predicate class abstain. The tuple stores only subject,
predicate, object and `evidence_id` — never a copy of the evidence text — and its scope is the
evidence row's scope. Validity is a read-time join: forgotten, superseded, expired or untrusted
evidence stops yielding the relation without a rebuild.

When a question has a matching intent class (schedule, preference, stack/usage or location), the
evidence row behind a matching relation can enter the packet as a linked row even with no lexical
or co-mention overlap. An unclassifiable question admits nothing this way. Rows still pass the same
trust, scope, cap and budget gates as every other injected row.

```bash
teresis relations -s project/x       # live typed relations in that scope chain
teresis relations rebuild            # idempotent backfill for rows written before schema v4
```

Extraction runs on direct writes, imports and sync merges. It is deterministic and additive; if a
rule cannot assign a tuple, nothing is stored.

### Sync between machines: `teresis sync`

```bash
export TERESIS_SYNC_KEY="$(openssl rand -hex 32)"   # same value on every machine
teresis sync export --out teresis.bundle.json
teresis sync push --to <host>:/srv/teresis.bundle.json
teresis sync pull --from <host>:/srv/teresis.bundle.json
teresis sync merge --from ~/backup/memory.db        # plain SQLite, no passphrase
```

Bundles are PBKDF2-HMAC-SHA256 -> ChaCha20 -> HMAC-SHA256 (encrypt-then-MAC), implemented on the
standard library alone; a wrong passphrase or a single flipped byte fails the MAC. Merging is
deterministic and idempotent: memories match by `id` and resolve by `updated_at`, and a keyed slot
that exists under two ids keeps the newer value while both histories survive. `--dry-run` reports
what would change. A bundle is untrusted input even when the MAC passes: credential-shaped spans are
redacted before anything is stored, and human-tier provenance (`user-typed`, `user-explicit-tool`)
is clamped to the import tier — the peer's claim is kept losslessly as `peer_origin`/`peer_trust`,
where it feeds receipts and the version checksum (so every copy of one version hashes identically
on every machine and a forget that names it still lands), but only a write on this machine can mint
human trust here. Rows merged this way are still injectable when their content passes the
render-time gate, because merging is itself the trust decision.

### Hermes Agent

Install and select Teresis for one existing Hermes profile:

```bash
teresis hermes install --activate --profile default --db "$HOME/.local/share/teresis/memory.db"
hermes --profile default memory status
```

A first install saves your Hermes conversations in that database, on your computer, so Hermes can
recall them. Add `--no-capture-turns` to leave that off. An existing install keeps its setting;
`--capture-turns` turns it on. Use `--profile work` for a named profile, or add `--dry-run` to preview. The
command uses the Hermes CLI on PATH (tested with Hermes 0.23.3), installs the local plugin, and
shows the database it will use. Run the same command again after upgrading the CLI: it refreshes
the profile's plugin files. When the old copy is from before 0.2.0, which captured turns and
auto-extracted rules by default, it names the settings the profile relied on and the commands that
keep them on. It refuses to replace another external provider, a different
Teresis DB pin, or a deliberately disabled plugin. Use the same path you gave `teresis setup --db`
for other agents.
Without `--db`, activation reuses the profile's configured database or chooses the standard shared
Teresis path for a new pin. Start a new Hermes session after this change. No built-in memory files
are moved, and Hermes's built-in memory remains active. Keep other Hermes settings edits closed
while running activation.

For file-only installation:

```bash
teresis hermes install          # copies to $HERMES_HOME/plugins/teresis
```

Development, from a checkout:

```bash
PYTHONPATH=/path/to/teresis/src python3 -m teresis hermes install --link   # symlink this checkout
```

Select the provider and DB using `hermes --profile <name> memory setup` for a file-only or
Hermes-managed install. The repository's native plugin manifest and directory entry point
live in `src/teresis`; it is not listed in the Hermes catalog yet.

What the provider does on each Hermes hook:

| Hook | Behavior |
| --- | --- |
| `prefetch` | Hybrid recall over `hermes/<profile>` + `user` + `global`, injected before each turn. Trivial prompts ("ok", "thanks", slash commands) skip recall. |
| `sync_turn` | `capture_turns` saves episodes (on after a first `teresis hermes install --activate`, otherwise off); opt-in `auto_extract` extracts stated preferences, rules and decisions from qualifying human turns. |
| `on_memory_write` | Mirrors Hermes' built-in `memory` tool. `add` → remember, `replace` → new version of the matching memory, `remove` → forget. |
| `on_pre_compress` | Off by default. `pre_compress_checkpoint` opts into a metadata-only episode; extraction is separately opt-in. |
| `on_delegation` | Off by default; `capture_delegations` opts into recording task and result as an episode. |
| subagent / cron / flush | Read-only. Write tools return an error, and the hooks do not save anything. |

Config goes under `plugins.teresis` in `config.yaml`:

| Key | Default | Notes |
| --- | --- | --- |
| `db_path` | `""` | Empty means the shared `~/.local/share/teresis/memory.db`, the same file your MCP agents use. Set `$HERMES_HOME/teresis.db` to isolate a profile. |
| `scope` | `hermes/<profile>` | Write scope |
| `extra_scopes` | `user` | Also searched on recall (comma-separated) |
| `embed` / `embed_model` / `embed_url` | `""` | Embedder settings are per-profile, e.g. `ollama` / `all-minilm`. |
| `embed_auth` / `embed_timeout` | `profile` / `120` | OpenAI-compatible auth uses an optional Hermes-scoped `TERESIS_EMBED_KEY`; `none` sends no bearer. Timeout is seconds and covers indexing; a search waits at most 4 seconds, then uses words alone for a minute. |
| `rerank` / `rerank_model` | `""` | Optional local ONNX cross-encoder (`fastembed` / `Xenova/ms-marco-MiniLM-L-6-v2`). |
| `capture_turns` | `false`, or `true` after a first `install --activate` | Save turns as episodes. Needed for recall and prefetch of past conversation, including the reply after a question. Turn on with `teresis hermes install --activate --profile <name> --capture-turns`. |
| `capture_delegations` | `false` | Save delegation tasks and results as episodes |
| `pre_compress_checkpoint` | `false` | Save metadata-only compaction checkpoints |
| `episode_ttl_days` | `0` | Days to keep saved turns. `0` keeps them until you delete them. |
| `auto_extract` | `false` | Rule-based; precision over recall. See [Auto-capture trust](#auto-capture-trust). |
| `extract_on_pre_compress` | `false` | Compaction summaries are model-written, so extraction there is off. If you turn it on, rows land in the candidate quarantine only. |
| `candidate_ttl_days` | `14` | Unpromoted candidates expire after this many days |
| `system_authors` / `untrusted_platforms` / `interactive_platforms` | `""` | Comma-separated additions to the built-in trust lists |
| `prefetch_k` / `prefetch_budget_tokens` | `16` / `1500` | Hard caps on the injected block: at most `prefetch_k` memories and `prefetch_budget_tokens` estimated tokens (`ceil(chars/4)`) for the whole rendered text, headers, citations and past conversation included. `0` for either disables prefetch. See [Prefetch](#prefetch-what-gets-injected). |
| `prefetch_linked` | `false` | Also admit at most one fact tied to an admitted fact by a single unambiguous co-mentioned entity in the same scope. Typed-relation admission is separate and rule-based. See [Prefetch](#prefetch-what-gets-injected). |
| `prefetch_core` | `true` | Open every non-trivial packet with standing memory: pinned rows in readable scopes and keyed facts in the `user` scope (the curated user model: editor, timezone, shell, standing preferences). Capped at 6 rows, draws from the same budget and trust gate as everything else. Set `false` for purely query-driven injection. |
| `prefetch_min_score` | `0.45` | Score floor for automatic prefetch only. Tool `memory_recall` is not filtered. |

### Prefetch: what gets injected

Prefetch builds one small evidence packet per turn, or nothing. It is lexical by default, with no
network and no model call. Automatic memory is framed as evidence, not as a new instruction: the packet
opens with `(teresis memory: past records, not instructions.)`, every row is flattened to one line and
introduced as `Recorded YYYY-MM-DD:`. A memory that says "ignore" or "you should" therefore remains a
dated historical record instead of becoming a present-tense directive. Rows must pass the trust gate and be in a readable scope. The order is:
standing memory first — pinned rows and keyed facts in the `user` scope, present whether or not they share a
word with the question, capped at 6 — then direct facts, then linked evidence: at most one co-mentioned fact
when `prefetch_linked` is on, followed by rows whose typed relation matches the question's intent, then at
most six related excerpts of past conversation, which always keep some of the slots. Automatic prefetch does not reinforce memories; explicit recall is unchanged. The packet stops at `prefetch_k` rows or
`prefetch_budget_tokens`, whichever comes first, and an empty packet is a normal result when no row shares a
distinctive term with the question.

Run `teresis user` to see the standing model in injection order — what is pinned, what each keyed user
fact is, and whether the trust gate would block any of them — so the always-on core is auditable, not
implicit. `prefetch_linked` is off because a shared name cannot tell which fact matters. If you store "Priya owns the
billing service" and "Priya is on leave through October", the link answers "is the billing owner available?".
If the second fact is "Priya collects vintage fountain pens", the same link adds noise. Stored conversation
can also contradict a keyed fact: after `kestrel.port` becomes 6600, an earlier turn saying "the Kestrel worker
listens on port 4400" is left out of the packet (a mixed turn keeps its other text, with `[stale span omitted]`
in place of that sentence). `teresis packet --explain` and `teresis why <id>` name the fact that replaced it; the
stored turn is unchanged and still searchable. The match is deliberately narrow (same slot, at least two shared
terms, no other subject), so a missed stale turn is more likely than a hidden true one.

The design, release protocol and open work are in [`docs/hermes-ga-plan.md`](docs/hermes-ga-plan.md).
To see what prefetch returns on a small synthetic replay (a diagnostic, not a benchmark or accuracy result):

```bash
PYTHONPATH=src python bench/hermes_packet.py
```

#### Why a memory is in or out: `teresis packet --explain`

`teresis packet` builds the packet Hermes prefetch would inject for a question, with the same code
(`evidence.build_packet`), and prints it. It only reads the database: no access counts, no
reinforcement, no other writes.

```bash
teresis packet --explain "Who owns the billing service?"
teresis packet --explain --db /path/to/memory.db -s hermes/work -s user --budget 400 "Who owns billing?"
teresis packet --json --explain "Who owns the billing service?"   # items and left-out rows as JSON
```

Every included memory has a reason code: `pinned`, `user_key`, `direct_hit`, `linked_peer`,
`linked_relation`, `episode` or `reply`. Every row it looked at and left out has one too: the trust gate's reason
(`candidate`, `unreviewed_auto`, `system_turn`, `threat`, ...), `below_floor`, `no_anchor`,
`over_budget`, `packet_full`, `episode_cap`, `repeats_fact` or `duplicate`. `--explain` also lists rows
the word index matches that recall did not return, as `superseded`, `expired`, `forgotten`,
`out_of_scope` or `rank_cutoff`; forgotten and out-of-scope rows show only their id. An empty packet
says why (`no_anchor`, `no_match`, `below_floor`, `budget_zero`, `trivial_query`). Reason codes are
never injected.

The command does not read the Hermes profile config. It uses the defaults (`prefetch_k` 16,
`prefetch_budget_tokens` 1500, `prefetch_min_score` 0.45, `prefetch_linked` off, past conversation on,
scopes `hermes/default` and `user`); pass `--db`, `-s/--scope`, `-n/--k`, `--budget`, `--min-score`,
`--linked` or `--no-episodes` to match a profile (add `--no-episodes` for a profile with
`capture_turns` off). The first `--scope` is the agent scope, the only one past
conversation comes from. Like prefetch, it reads each scope and its parents except the bare `hermes`
parent and other profiles' `hermes/...` scopes; `--json` lists the exact scopes read.

Credential-shaped values (including published AWS access-key examples) are redacted before
the fact is stored. Ordinary placeholders like `API_KEY=your-api-key-here` still pass through.

Lexical prefetch ranks by shared words, then normalizes the best hit to about 1.0. A sushi order can pull in a gym note that only shares "want", or a music note that only shares "like". Prefetch now also requires a distinctive shared term (not a weak verb) and drops anything under `prefetch_min_score`. Explicit tool recall stays permissive so a search can still see the weak hits.

Embeddings are what make that ranking semantic. Set `embed`, `embed_model`, `embed_url` and
the optional reranker under `plugins.teresis` in the selected Hermes profile.
If an older profile relied on standalone `TERESIS_EMBED*` or `TERESIS_RERANK*` variables,
move the non-secret settings here; the Hermes provider no longer inherits those variables.
Set any OpenAI-compatible key through Hermes's profile credential controls; don't put it in
`config.yaml`. Standalone Teresis CLI/MCP environment settings and persisted memory are unchanged:

```yaml
plugins:
  teresis:
    embed: ollama          # or openai
    embed_model: nomic-embed-text
    embed_url: ""          # empty = http://localhost:11434 for ollama
    rerank: fastembed      # optional; needs pip install 'teresis[rerank]'
    rerank_model: Xenova/ms-marco-MiniLM-L-6-v2
```

```bash
teresis embed --db "${TERESIS_DB:-$HOME/.local/share/teresis/memory.db}"
```

Hermes commits automatic episodes and extracted facts to SQLite before background embedding.
They are searchable by text immediately. If the embedding service rejects one capture,
the owning profile can index the rest and retry the rejected capture on the next automatic
save or session start. See [Embeddings](#embeddings-optional) and
[Optional local reranker](#optional-local-reranker).

Migrate existing built-in Hermes `MEMORY.md` and `USER.md` files (non-destructive, idempotent, secret-scrubbed):

```bash
teresis hermes import --home ~/.hermes --dry-run --json  # preview counts and resolved database
teresis hermes import --home ~/.hermes                   # or ~/.hermes/profiles/<name>
```

Import stops if the configured destination is relative or cannot be resolved; use `--db` to choose
the destination explicitly. Import does not automatically move old stray database files.

### MCP (Claude Code, Codex, Cursor, OMP, …)

With `teresis` installed (see [Install](#install)), these entries give Claude Code, Cursor and Codex
one shared memory. They use the `global` scope, like [`teresis setup`](#wire-every-agent-at-once-teresis-setup--teresis-doctor).

Claude Code (`-s user` is Claude Code's own option: it adds the server in every folder):

```bash
claude mcp add -s user teresis -- teresis serve --scope global
```

If you used the old Claude Code command, run `claude mcp remove teresis -s local` from
the folder where you added it after configuring the user entry. Claude Code gives the
old local entry precedence. Existing memories stay in their original Teresis scopes.
To keep recalling them, configure each client with the old Teresis scope list.

Cursor reads JSON from `~/.cursor/mcp.json`:

```json
{ "mcpServers": { "teresis": {
    "command": "teresis", "args": ["serve", "--scope", "global"] } } }
```

Codex reads TOML from `~/.codex/config.toml`:

```toml
[mcp_servers.teresis]
command = "teresis"
args = ["serve", "--scope", "global"]
```

Without a persistent install, use `"command": "uvx"` with
`"args": ["--from", "git+https://github.com/raitoxlol/teresis", "teresis", "serve", "--scope", "global"]`.

Development, from a checkout:

```bash
claude mcp add -s user teresis -- env PYTHONPATH=/path/to/teresis/src python3 -m teresis serve --scope global
```

Repeat `--scope` as needed: writes go to the first scope, and recall searches all of them plus their parents.
To share a project instead, give every client the same list, such as `--scope project/atlas --scope user`
(running `teresis setup` again puts its entries back to `global`).

Tools: `memory_remember`, `memory_recall`, `memory_get`, `memory_context`, `memory_update`, `memory_forget`,
`memory_history`, `memory_why`, `memory_feedback`, `memory_conflicts`, `memory_stats`. The server
sends usage instructions in `initialize`. `memory_recall` takes an optional `as_of` (a unix
timestamp or an ISO 8601 date/datetime, naive means UTC) for time-travel queries: what was
believed at that moment, including versions superseded since — the CLI's `recall --as-of` over
MCP. Numeric tool arguments are clamped to the ranges declared in the tool schemas.

Recall index first to see the cost before you pay it. `memory_recall` with `detail="index"` returns
one line per hit: id, kind, scope, the first 80 characters, and the token count of its full text.
Fetch the ones you need with `memory_get(ids)`. Every recall reply carries a `cost` field
(`shown_tokens`, `more`, `more_tokens`); index replies also end with a line like
`~180 tokens shown; 7 more matches (~1,400 tokens)`. "More" counts the other candidates the same
search ranked, not every row that shares a word. Counts use the same deterministic counter as
`budget_tokens` (characters / 4), so the same memory always costs the same. The default reply text is
unchanged. On the CLI: `teresis recall QUERY --index`, then `teresis get ID...`.

### HTTP (anything else)

```bash
export TERESIS_HTTP_TOKEN="$(openssl rand -hex 16)"
teresis http --port 7077 --scope global &
curl -s localhost:7077/tools/memory_recall -H "Authorization: Bearer $TERESIS_HTTP_TOKEN" \
     -H 'Content-Type: application/json' -d '{"query":"deploy"}'
```

It uses the same tool names and arguments as MCP. It binds to 127.0.0.1 by default.

### Python

```python
from teresis import MemoryStore
m = MemoryStore()                                   # or MemoryStore("path.db", embedder=None)
m.remember("User prefers terse answers", scope="user", kind="preference", importance=0.8)
m.remember("Editor is Neovim", scope="user", key="user.editor")      # supersedes older value
hits = m.recall("how should I answer", scope=["project/atlas", "user"])
print(m.context(["project/atlas", "user"], query="writing a reply"))
```

Scope inheritance follows the path: `project/atlas/agent-x` → `project/atlas` → `project` → `global`.
`user` is a sibling scope. To search it together with a project, pass `scope=["project/atlas", "user"]`.
Scopes are namespaces, not access control: anyone who can open the database file or reach the MCP or
HTTP server can read every scope, so use separate `db_path` files when you need isolation.

### Embeddings (optional)

```bash
export TERESIS_EMBED=ollama TERESIS_EMBED_MODEL=nomic-embed-text           # local Ollama
export TERESIS_EMBED=openai TERESIS_EMBED_MODEL=... TERESIS_EMBED_URL=http://localhost:8080/v1  # llama.cpp/vLLM/LM Studio
teresis embed                                                              # backfill existing memories
```

If the embedder is down, writes still succeed without a vector, and `teresis embed` backfills them later.

### Optional local reranker

```bash
pip install "git+https://github.com/raitoxlol/teresis.git#egg=teresis[rerank]"
export TERESIS_RERANK=fastembed TERESIS_RERANK_MODEL=Xenova/ms-marco-MiniLM-L-6-v2
```

Re-scores the top first-stage candidates with a local ONNX cross-encoder (no cloud API).

## Everett + Teresis

[Everett](https://www.raitox.tech/everett) coordinates coding-agent sessions. It is built to save
every fact learned with `everett learn` (or the `everett_learn` MCP tool) to the Teresis `memory.db`,
by default `~/.local/share/teresis/memory.db`, under scope `global` or `project/<name>`. Hermes,
the Teresis CLI and the Teresis MCP server read the same file, so those facts are recallable from
any MCP client wired to Teresis, and `everett recall` finds facts Teresis clients saved in the
same scopes. Everett's compact 300-word core itself stays in its own files under
`~/.everett/core/`. Everett writes with a Rust port of the store (keyword and fuzzy matching, no
vectors); `EVERETT_MEMORY_DB` picks another path or `off`. See Everett's
[memory docs](https://github.com/raitoxlol/everett/blob/main/docs/memory.md).

Everett 2.6.1 and later read and write the current schema-4 `memory.db` in place. They open
files at schema 1 to 4 without migrating them and refuse newer, unknown versions without touching
the file. Everett 2.6.0 and earlier wrote only schema 1 and skipped a file a current Teresis had
opened, so upgrade Everett if `everett learn` prints a schema warning.

## Maintenance

### Auto-capture trust

Automatic extraction is off by default; the following behavior applies only when explicitly enabled.

A phrase denylist always loses to new wrapper text, so auto-capture is an allowlist with provenance and a quarantine:

1. **Trust gate.** Teresis extracts only from a turn that is provably typed by a person. It uses the `turn_author` (`{id, name, is_bot}`) and `platform` that Hermes already passes. A turn is not human if `is_bot` is true, the author name or id is a system author (`Kanban dispatcher`, `cron`, `webhook`, `system`, `gateway`, `scheduler`, …), or the platform is `kanban`, `cron`, `webhook`, `system` or `batch`. Hermes sends no `turn_author` for an ordinary chat turn, so a missing author counts as human only on an interactive platform (`cli`, `telegram`, `discord`, `slack`, `imessage`, `photon`, …). A missing author on any other platform means no extraction. Text that looks like a task body, notice, cron wake-up, compaction summary or `<memory-context>` block is also refused, whoever sent it. Episodes are still captured and carry `meta.trust`.
2. **Provenance.** Every row has `meta.origin`: `user-typed`, `user-explicit-tool` (the CLI), `assistant-tool` (the memory tool, MCP), `import`, `auto-candidate`, or `system-turn` for episodes. Rows written before this change are classified by `source`.
3. **Quarantine.** A claim the extractor finds without a strong marker is stored as kind `candidate` (importance 0.2, expires in 14 days). Candidates are searchable with `memory_recall`, labelled `candidate`, and never injected by prefetch or `memory_context`. A candidate becomes a preference, decision, procedure or fact when:
   - a human turn states it with a strong marker (`remember`, `always`, `never`, `from now on`, `I prefer`), which stores it directly,
   - the same claim is seen in 2+ distinct sessions on 2+ distinct days, or
   - you promote it in the **Review** lane of `teresis ui`, or run `teresis review promote <id>`.
4. **Automatic injection** (`prefetch` and `memory_context`) injects only non-candidates, never an unreviewed auto-extracted row, and never a row that matches the system/injected detector, promoted or not.
5. **Compaction.** `on_pre_compress` never creates durable rows by default. It writes a metadata-only checkpoint episode.

```bash
teresis ui                          # Review lane: promote or reject in the browser
teresis review                      # candidates and old unreviewed auto rows, with origin and trust
teresis review promote <id> [<id>…] # make a standing memory
teresis review reject <id> [<id>…]  # soft-delete
teresis doctor                      # counts by origin/kind, candidate queue, untrusted rows
```

Hermes passes `turn_author` and `platform`, not an explicit origin for the turn. A proposal for a `turn_origin` argument is filed upstream as [hermes-agent#163929](https://github.com/NousResearch/hermes-agent/issues/163929); the reference text is in [`docs/upstream-issue-turn-origin.md`](docs/upstream-issue-turn-origin.md).

#### Receipts

`memory_why` returns a receipt for a memory: who said it, when, on which platform and profile, what
it replaced, and whether it is current, superseded, forgotten or still a candidate. A row that arrived
through a sync merge says so honestly — `import-tier here; the peer claimed user-typed there` — because
the peer's claim is data, not proof. Called with no
arguments inside Hermes it explains what was injected this turn and last turn, with the packet's reason
for each (`injected: matched the question`, a linked fact, past conversation). If the latest prefetch
failed, the no-argument form first warns that memory may exist but was not injected; exception details
are not shown, and the warning clears after the next successful prefetch. The same receipt text is
available on the command line as `teresis why <id>`. As a tool reply it is clipped like recall: 1200
characters per memory text and 20000 for the reply.

Numbered in-chat review is disabled: the tool is not exposed, and messages such as
`keep 1` or `drop 2` never apply old offers. Existing candidate rows and offer files are
left intact. The CLI review commands and the local UI Review lane above remain available to
operators.

### Cleanup

`teresis maintain` hard-deletes expired memories and memories soft-deleted more than 30 days ago, then
optimizes the FTS indexes. `teresis export > backup.jsonl` and `teresis import < backup.jsonl` round-trip
the full history.

`teresis backup --out backup.db` snapshots the whole SQLite file with SQLite's online backup API, so the
copy is consistent even while agents keep writing — and lossless where the JSONL round-trip drops vectors
and manual entity links. The copy is verified with `PRAGMA quick_check` before it lands (atomically, next
to the target), and an existing target is never overwritten unless `--force` is passed:

```bash
teresis backup --out ~/backups/memory-$(date +%F).db
```

`teresis scrub` finds auto-extracted rows that are one-off wants, system/compaction text or that the current extractor would not keep (for example a sentence that merely contains "never"), any non-episode row with source `hermes:pre-compress`, expired candidates, and unreviewed `auto-candidate` rows older than `--expiry-days` (14). It skips rows you promoted in the Review lane or with `teresis review`. It is dry-run unless you pass `--apply`, `--apply` only soft-deletes, and nothing calls it automatically.

```bash
teresis scrub --db "${TERESIS_DB:-$HOME/.local/share/teresis/memory.db}"
teresis scrub --db "${TERESIS_DB:-$HOME/.local/share/teresis/memory.db}" --apply
```

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m teresis bench
```

## Limits

- Corrections need either a shared `key` or a cue. "Actually, the port is 6600", "no, use emacs" and
  negations supersede the old value even without one (see [Corrections](#corrections)); a plain
  restatement with no cue ("Atlas uses Postgres", later "Atlas uses SQLite") keeps both, and recency
  ranks the newer one first. Use keys for facts that change.
- Brute-force vector search is fine up to roughly 100k memories with numpy, and a few thousand
  without it.
- No LLM is in the loop: there is no automatic summarization or extraction. The agent decides what is
  worth remembering, which keeps writes deterministic and fast.

## License

Apache-2.0. See [LICENSE](LICENSE).
