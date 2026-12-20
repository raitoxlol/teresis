# Unified retrieval evaluation

Locked before scoring. Compare 2f8de1d and the new agent engine on identical
content, ordering, input vectors, journal durability and top five. Keep plain
BM25, expanded lexical, dense only and the old top-five RRF as controls.
Report the proposed default separately from an additional sparse-vector arm.
Do not train, rerank manually, fit thresholds or drop misses after seeing labels.

* LoCoMo10, every category 1–4 question with evidence, using the existing turn
  builder and evidence parser. One journal per conversation.
* MemoryAgentBench, both RULER QA contexts, all questions, existing normalized
  answer-span criterion, including answers missing from the corpus.
* BEIR SciFact, entire test qrels, all title plus abstract records in corpus
  order. No training queries. This is the new external transfer check.
* Freeze MiniLM L6 v2 quantized ONNX, 256 tokens, masked mean pooling and
  normalized vectors. Extra sparse arm uses subword frequency vectors with
  log TF and corpus IDF, excluding special tokens. No dataset-specific rules.
* Report hit@1, hit@5, reciprocal rank through five, paired gains and losses,
  and p50/p95 search latency excluding encoding. For multi-label questions
  a hit needs one gold item. Record each outcome. No claim about task solves.
* Keep the exposed 500 issue replay as an expanded-text regression. Exercise
  50k and 250k seeded workloads on the same existing checkpoint bytes.
  Separately replay forked work, corrections, time windows, provenance,
  restart and stale publication against an independent reference. Never
  count neighboring context as an additional hit at five.

Design constraints before grading: score before top-k, enforce one view and
one scope across all signals, preserve exact key lookups, use query-local
score distributions and lexical separation to regulate semantic support.
Keep adjacent events and dependencies separate from ranked matches.
