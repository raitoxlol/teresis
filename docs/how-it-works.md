# How Teresis works

Design notes behind the write path, retrieval and what was borrowed from other memory systems.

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

`as_of` selects the versions active at a particular instant. `since` and `until` then
restrict the version's `created_at` to a half-open range. The store applies these conditions
before it ranks candidates, expands entities or adds a reply from the same conversation.
With an empty query and either time bound, creation time determines the order. Without
time bounds, browsing gives pins and important records priority.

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

### Prompt and reply budgets

The CLI and MCP request ranked candidates before applying a budget. This preserves rank
order when a short preview of a long record fits. Each renderer counts the text it will
send, including the labels and separators. Historical reads do not update access counts.

For prompt context, each readable scope has an ordered SQLite cursor. Teresis merges the
cursors as it fills the prompt, so a short request can stop after a few rows. It reserves
space for the wrapper and adds a section heading only when a record in that section fits.
A record that is both pinned and relevant appears once.

The browse index groups conversation turns and review candidates separately so the default
prompt can skip them, even after a long conversation. The timeline index seeks by scope
and creation time. For equal timestamps, timeline reads use the ID to order records.
The extra indexes take disk space and add work to writes. Teresis adds them on a writable
open and can still read the store if another writer delays installation.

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

