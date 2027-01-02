// Interactive-page data. Every number is copied from README.md (tables "Head-to-head: LongMemEval",
// "Head-to-head: LoCoMo", "200-fact E2E") and matches bench/results/*.json.
// Do not edit a value here without changing the README and the results file it comes from.

export type BenchRow = {
  label: string;
  teresis?: boolean;
  /** metric id -> score, 0..1 */
  scores: Record<string, number>;
  /** median query time as printed, and in ms for sorting */
  p50: string;
  p50ms: number;
};

export type Metric = {id: string; label: string; hint: string};

export const LONGMEMEVAL_METRICS: Metric[] = [
  {id: 'ndcg10', label: 'NDCG@10', hint: 'Ranking quality of the top 10'},
  {id: 'all10', label: 'recall_all@10', hint: 'Every evidence session in the top 10'},
  {id: 'any5', label: 'recall_any@5', hint: 'Any evidence session in the top 5'},
];

export const LONGMEMEVAL_ROWS: BenchRow[] = [
  {label: 'Teresis + all-minilm + reranker', teresis: true, scores: {any5: 0.99, all10: 0.96, ndcg10: 0.949}, p50: '2.8 s', p50ms: 2800},
  {label: 'Teresis + all-minilm', teresis: true, scores: {any5: 0.99, all10: 0.95, ndcg10: 0.944}, p50: '51 ms', p50ms: 51},
  {label: 'mem0 OSS hybrid (infer=False)', scores: {any5: 0.97, all10: 0.93, ndcg10: 0.932}, p50: '714 ms', p50ms: 714},
  {label: 'LanceDB hybrid', scores: {any5: 0.97, all10: 0.93, ndcg10: 0.93}, p50: '23 ms', p50ms: 23},
  {label: 'engram-search (no reranker)', scores: {any5: 0.97, all10: 0.91, ndcg10: 0.905}, p50: '120 ms', p50ms: 120},
  {label: 'ChromaDB', scores: {any5: 0.98, all10: 0.96, ndcg10: 0.904}, p50: '27 ms', p50ms: 27},
  {label: 'mem0 OSS (vector only)', scores: {any5: 0.98, all10: 0.96, ndcg10: 0.903}, p50: '366 ms', p50ms: 366},
  {label: 'total-agent-memory (no reranker)', scores: {any5: 0.97, all10: 0.92, ndcg10: 0.9}, p50: '108 ms', p50ms: 108},
  {label: 'Teresis, no model', teresis: true, scores: {any5: 0.98, all10: 0.89, ndcg10: 0.888}, p50: '19 ms', p50ms: 19},
  {label: 'SQLite FTS5 (BM25)', scores: {any5: 0.96, all10: 0.87, ndcg10: 0.881}, p50: '0.5 ms', p50ms: 0.5},
  {label: 'holographic (Hermes plugin)', scores: {any5: 0.94, all10: 0.85, ndcg10: 0.859}, p50: '23 ms', p50ms: 23},
  {label: 'bm25s (pure BM25)', scores: {any5: 0.95, all10: 0.86, ndcg10: 0.852}, p50: '0.6 ms', p50ms: 0.6},
  {label: 'Naive LIKE, newest first', scores: {any5: 0.35, all10: 0.18, ndcg10: 0.195}, p50: '6 ms', p50ms: 6},
];

export const LONGMEMEVAL_NOTE =
  'LongMemEval_s (Wu et al., ICLR 2025), 100-question test split, scored per session. All systems used the same test file. Retrieval only, no LLM calls.';

export const LOCOMO_METRICS: Metric[] = [
  {id: 'any5', label: 'recall_any@5', hint: 'Any evidence turn in the top 5'},
  {id: 'any10', label: 'recall_any@10', hint: 'Any evidence turn in the top 10'},
  {id: 'all10', label: 'recall_all@10', hint: 'Every evidence turn in the top 10'},
  {id: 'ndcg10', label: 'NDCG@10', hint: 'Ranking quality of the top 10'},
];

export const LOCOMO_ROWS: BenchRow[] = [
  {label: 'Teresis + all-minilm + reranker', teresis: true, scores: {any5: 0.73, any10: 0.772, all10: 0.632, ndcg10: 0.595}, p50: '274 ms', p50ms: 274},
  {label: 'Teresis + all-minilm', teresis: true, scores: {any5: 0.689, any10: 0.76, all10: 0.624, ndcg10: 0.536}, p50: '56 ms', p50ms: 56},
  {label: 'Teresis, no model', teresis: true, scores: {any5: 0.693, any10: 0.77, all10: 0.639, ndcg10: 0.547}, p50: '14 ms', p50ms: 14},
  {label: 'total-agent-memory (no reranker)', scores: {any5: 0.612, any10: 0.696, all10: 0.572, ndcg10: 0.488}, p50: '45 ms', p50ms: 45},
  {label: 'SQLite FTS5 (BM25)', scores: {any5: 0.606, any10: 0.689, all10: 0.566, ndcg10: 0.485}, p50: '0.5 ms', p50ms: 0.5},
  {label: 'LanceDB hybrid', scores: {any5: 0.589, any10: 0.686, all10: 0.555, ndcg10: 0.457}, p50: '19 ms', p50ms: 19},
  {label: 'mem0 OSS hybrid (infer=False)', scores: {any5: 0.564, any10: 0.682, all10: 0.553, ndcg10: 0.433}, p50: '221 ms', p50ms: 221},
  {label: 'holographic (Hermes plugin)', scores: {any5: 0.562, any10: 0.638, all10: 0.53, ndcg10: 0.449}, p50: '10 ms', p50ms: 10},
  {label: 'bm25s (pure BM25)', scores: {any5: 0.513, any10: 0.587, all10: 0.486, ndcg10: 0.401}, p50: '0.4 ms', p50ms: 0.4},
  {label: 'engram-search (no reranker)', scores: {any5: 0.484, any10: 0.606, all10: 0.486, ndcg10: 0.344}, p50: '71 ms', p50ms: 71},
  {label: 'Honcho v3 (all-minilm)', scores: {any5: 0.449, any10: 0.566, all10: 0.44, ndcg10: 0.342}, p50: '422 ms', p50ms: 422},
  {label: 'mem0 OSS (vector only)', scores: {any5: 0.449, any10: 0.566, all10: 0.44, ndcg10: 0.342}, p50: '126 ms', p50ms: 126},
  {label: 'ChromaDB', scores: {any5: 0.448, any10: 0.563, all10: 0.439, ndcg10: 0.341}, p50: '11 ms', p50ms: 11},
  {label: 'Naive LIKE, newest first', scores: {any5: 0.025, any10: 0.049, all10: 0.038, ndcg10: 0.021}, p50: '0.8 ms', p50ms: 0.8},
];

export const LOCOMO_NOTE =
  'LoCoMo (Maharana et al., ACL 2024), 10 conversations, 1,536 questions, scored on the exact evidence turns. The Teresis (no model) row is from bench/results/fair-eval.json (seeds 7/13/42; a separate rerun in bench/results/locomo-teresis.json scored 0.703). The + all-minilm, + reranker, and rival rows are from the earlier v0.3.0 run in bench/results/locomo-*.json, so this table mixes two runs. Retrieval only, not answer accuracy.';

// LoCoMo answer accuracy, mem0 paper protocol: gpt-4o-mini answers, gpt-4o-mini judges, categories 1-4,
// 1,540 questions. Teresis rows: bench/results/locomo-qa-teresis*.json. Other rows quoted from the mem0
// paper (Chhikara et al., 2025, Table 2), not re-run here.
export const QA_METRICS: Metric[] = [{id: 'j', label: 'J score', hint: 'Share of answers an LLM judge marks correct'}];

export const QA_ROWS: BenchRow[] = [
  {label: 'Full conversation in context (paper)', scores: {j: 0.729}, p50: '—', p50ms: 0},
  {label: 'Teresis + all-minilm', teresis: true, scores: {j: 0.7169}, p50: '73 ms', p50ms: 73},
  {label: 'Teresis, no model', teresis: true, scores: {j: 0.7136}, p50: '33 ms', p50ms: 33},
  {label: 'Teresis + all-minilm + reranker', teresis: true, scores: {j: 0.713}, p50: '267 ms', p50ms: 267},
  {label: 'Mem0 graph (paper)', scores: {j: 0.6844}, p50: '—', p50ms: 0},
  {label: 'Mem0 (paper)', scores: {j: 0.6688}, p50: '—', p50ms: 0},
  {label: 'Zep (paper)', scores: {j: 0.6599}, p50: '—', p50ms: 0},
  {label: 'LangMem (paper)', scores: {j: 0.581}, p50: '—', p50ms: 0},
  {label: 'OpenAI memory (paper)', scores: {j: 0.529}, p50: '—', p50ms: 0},
];

export const QA_NOTE =
  'LoCoMo answer accuracy with the mem0 paper method: gpt-4o-mini answers from the top 20 results, gpt-4o-mini judges, 1,540 questions. One run per Teresis row, at v0.3.0. Rows marked (paper) are quoted from the mem0 paper, not re-run. Teresis search time is the median per query. v0.2.0 with no model scores 67.14 in the same pipeline.';

// Scores each provider published about itself on LoCoMo (categories 1-4). Different answer models,
// judges and harnesses, so these are not a ranking. Sources: Zep blog (6 May 2025, corrected figure),
// Letta blog (12 Aug 2025), memobase docs/experiments/locomo-benchmark, EverMemOS (arXiv:2601.02163),
// supermemory.ai/research/runs/locomo, mem0.ai and MemOS pages as summarised by memhouse.org.
export type ReportedRow = {label: string; score: number; model: string; teresis?: boolean};

export const REPORTED_ROWS: ReportedRow[] = [
  {label: 'Supermemory', score: 93.0, model: 'Claude Sonnet 5.5 answers'},
  {label: 'Mem0 platform (2026)', score: 92.5, model: 'not stated'},
  {label: 'MemOS', score: 88.8, model: 'not stated'},
  {label: 'EverMemOS', score: 86.76, model: 'gpt-4o-mini'},
  {label: 'Memobase v0.0.37', score: 75.78, model: 'gpt-4o-mini'},
  {label: 'Zep (corrected)', score: 75.14, model: 'not stated'},
  {label: 'Letta filesystem agent', score: 74.0, model: 'gpt-4o-mini, own harness'},
  {label: 'Teresis, no model', score: 71.36, model: 'gpt-4o-mini, mem0 harness', teresis: true},
  {label: 'Mem0 (paper, 2025)', score: 66.88, model: 'gpt-4o-mini'},
];

export const REPORTED_NOTE =
  'Each provider ran its own test. Answer models, judges and question sets differ, and newer answer models score much higher on the same memory. Only the gpt-4o-mini rows are close to comparable with Teresis.';

// Corrections: bench/corrections.py. "X", then a change or "not X", then a question; the old value must
// not come back. Holdout 2 was written before results and scored once.
export const CORRECTION_METRICS: Metric[] = [{id: 'pass', label: 'Cases passed', hint: 'Newest value wins, look-alikes survive'}];

export const CORRECTION_ROWS: BenchRow[] = [
  {label: 'Teresis now: main set (30)', teresis: true, scores: {pass: 29 / 30}, p50: '29/30', p50ms: 0},
  {label: 'Teresis now: holdout 1 (20)', teresis: true, scores: {pass: 17 / 20}, p50: '17/20', p50ms: 0},
  {label: 'Teresis now: holdout 2 (17)', teresis: true, scores: {pass: 13 / 17}, p50: '13/17', p50ms: 0},
  {label: 'Teresis before: main set (30)', scores: {pass: 17 / 30}, p50: '17/30', p50ms: 0},
];

export const CORRECTION_NOTE =
  'Value changes, "not X" after "X", "no, it is Y", keyed updates, and look-alike facts that must both survive. No model on save: rules parse the claim. Misses are changes stated with no cue ("uses Postgres", then "uses SQLite"): Teresis keeps both rather than delete a fact that may still be true. No look-alike was merged in any set.';

// 200-fact end-to-end run: same 220 turns in, same 100 questions, same answer model, string-match grading.
export const E2E = {
  method:
    'The same 200 facts and 20 updates go into each system, then 100 questions with the same answer model at temperature 0. Graded by exact string match.',
  rows: [
    {label: 'Teresis + all-minilm', teresis: true, right: 100, answered: 100, updates: 20, paraphrase: 20, writeLlmCalls: 0, ingest: '56 s', ingestS: 56},
    {label: 'Teresis, no model', teresis: true, right: 99, answered: 99, updates: 20, paraphrase: 20, writeLlmCalls: 0, ingest: '23 s', ingestS: 23},
    {label: 'mem0 OSS (infer=True, LLM on write)', right: 93, answered: 93, updates: 20, paraphrase: 19, writeLlmCalls: 88, ingest: '321 s', ingestS: 321},
    {label: 'holographic (Hermes plugin)', right: 64, answered: 98, updates: 0, paraphrase: 5, writeLlmCalls: 0, ingest: '7 s', ingestS: 7},
  ],
  note: 'Answered excludes questions lost to transient HTTP 429 errors from the answer model (1 for Teresis no model, 7 for mem0, 2 for holographic).',
};

export const GITHUB = 'https://github.com/raitoxlol/teresis';
export const GUIDE = `${GITHUB}/blob/main/docs/guide.md`;
export const BENCHMARKS = `${GITHUB}/blob/main/docs/benchmarks.md`;
export const RESULTS_URL = `${GITHUB}/tree/main/bench/results`;

// Latest published tag, independent of development versions.
const version = 'v0.9.1';
export const INSTALL = 'uv tool install teresis';
export const PIP_INSTALL = 'pip install teresis';
export const PRACTICE = 'uv tool run teresis ui --demo';
export const SETUP_MCP = 'teresis setup --only claude-code,codex,cursor';
export const RELEASE = {version, date: '2027-01-02', url: `${GITHUB}/releases/tag/${version}`, pypi: `https://pypi.org/project/teresis/${version.slice(1)}/`};
