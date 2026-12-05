// Interactive-page data. Every number is copied from README.md (tables "Head-to-head: LongMemEval",
// "Head-to-head: LoCoMo", "200-fact E2E", "Live in Hermes") and matches bench/results/*.json.
// Every terminal line is real CLI output captured from one session against an empty store.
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
  'LongMemEval_s (Wu et al., ICLR 2025), 100 test questions, scored per session. Every system used the same test file. Search only, no AI calls.';

export const LOCOMO_METRICS: Metric[] = [
  {id: 'any5', label: 'recall_any@5', hint: 'Any evidence turn in the top 5'},
  {id: 'any10', label: 'recall_any@10', hint: 'Any evidence turn in the top 10'},
  {id: 'all10', label: 'recall_all@10', hint: 'Every evidence turn in the top 10'},
  {id: 'ndcg10', label: 'NDCG@10', hint: 'Ranking quality of the top 10'},
];

export const LOCOMO_ROWS: BenchRow[] = [
  {label: 'Teresis + all-minilm + reranker', teresis: true, scores: {any5: 0.73, any10: 0.772, all10: 0.632, ndcg10: 0.595}, p50: '274 ms', p50ms: 274},
  {label: 'Teresis + all-minilm', teresis: true, scores: {any5: 0.689, any10: 0.76, all10: 0.624, ndcg10: 0.536}, p50: '56 ms', p50ms: 56},
  {label: 'Teresis, no model', teresis: true, scores: {any5: 0.684, any10: 0.76, all10: 0.625, ndcg10: 0.54}, p50: '17 ms', p50ms: 17},
  {label: 'total-agent-memory (no reranker)', scores: {any5: 0.612, any10: 0.696, all10: 0.572, ndcg10: 0.488}, p50: '45 ms', p50ms: 45},
  {label: 'SQLite FTS5 (BM25)', scores: {any5: 0.606, any10: 0.689, all10: 0.566, ndcg10: 0.485}, p50: '0.5 ms', p50ms: 0.5},
  {label: 'LanceDB hybrid', scores: {any5: 0.589, any10: 0.686, all10: 0.555, ndcg10: 0.457}, p50: '19 ms', p50ms: 19},
  {label: 'mem0 OSS hybrid (infer=False)', scores: {any5: 0.564, any10: 0.682, all10: 0.553, ndcg10: 0.433}, p50: '221 ms', p50ms: 221},
  {label: 'holographic (Hermes plugin)', scores: {any5: 0.562, any10: 0.638, all10: 0.53, ndcg10: 0.449}, p50: '10 ms', p50ms: 10},
  {label: 'bm25s (pure BM25)', scores: {any5: 0.513, any10: 0.587, all10: 0.486, ndcg10: 0.401}, p50: '0.4 ms', p50ms: 0.4},
  {label: 'engram-search (no reranker)', scores: {any5: 0.484, any10: 0.606, all10: 0.486, ndcg10: 0.344}, p50: '71 ms', p50ms: 71},
  {label: 'mem0 OSS (vector only)', scores: {any5: 0.449, any10: 0.566, all10: 0.44, ndcg10: 0.342}, p50: '126 ms', p50ms: 126},
  {label: 'ChromaDB', scores: {any5: 0.448, any10: 0.563, all10: 0.439, ndcg10: 0.341}, p50: '11 ms', p50ms: 11},
  {label: 'Naive LIKE, newest first', scores: {any5: 0.025, any10: 0.049, all10: 0.038, ndcg10: 0.021}, p50: '0.8 ms', p50ms: 0.8},
];

export const LOCOMO_NOTE =
  'LoCoMo (Maharana et al., ACL 2024): 10 conversations, 1,536 questions, scored on the exact messages that hold the answer. Same settings as LongMemEval except one (the reply-after-a-question setting), tuned on conversations 0-4. Search only.';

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
  'LoCoMo answer accuracy, scored the way the mem0 paper does it: gpt-4o-mini answers from the top 20 results and gpt-4o-mini grades, 1,540 questions. One run per Teresis row, at v0.3.0. Rows marked (paper) are copied from the mem0 paper, not re-run. Teresis search time is the median per question. v0.2.0 with no model scores 67.14 the same way.';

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
  "Each company ran its own test, with different answer models, graders and questions. Newer answer models score much higher on the same memory, so this is not a fair ranking. Only the gpt-4o-mini rows are roughly comparable to Teresis.";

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
  'Tests changed values, "not X" after "X", "no, it is Y", named updates, and look-alike facts that must both be kept. No AI on save: plain rules read the claim. It misses changes said with no hint ("uses Postgres", then "uses SQLite"): Teresis keeps both rather than delete a fact that may still be true. No look-alikes were wrongly merged in any set.';

// Live in Hermes: a real Hermes agent, 200 facts told in earlier sessions, 100 questions in fresh sessions.
export const LIVE = {
  teresis: {label: 'Hermes + Teresis', right: 100, asked: 100},
  stock: {label: 'Hermes on its own (built-in memory)', right: 60, asked: 100},
  byKind: [
    {kind: 'Direct facts', asked: 40, teresis: 40, stock: 21},
    {kind: 'Reworded questions', asked: 20, teresis: 20, stock: 13},
    {kind: 'Preferences', asked: 10, teresis: 10, stock: 3},
    {kind: 'Changed facts (newest wins)', asked: 20, teresis: 20, stock: 13},
    {kind: 'Never told (must say so)', asked: 10, teresis: 10, stock: 10},
  ],
  method:
    'A real Hermes agent was told 200 facts over earlier chats, then asked 100 questions in new chats, without repeating anything. Checked by exact text match, no AI grader.',
  // README caveats, kept on the page so the claim stays honest.
  caveats: [
    'One run each, seed 42.',
    "With only 30 facts it was a tie, 29 of 30 each. The gap shows up once memory outgrows Hermes' built-in 3,200-character file.",
  ],
  lookup: 'A look-up in Teresis took 6.6 ms (median), and 95% took under 8.5 ms.',
};

// 200-fact end-to-end run: same 220 turns in, same 100 questions, same answer model, string-match grading.
export const E2E = {
  method:
    'Each system gets the same 200 facts and 20 changes, then the same 100 questions, answered by the same model at temperature 0. Checked by exact text match.',
  rows: [
    {label: 'Teresis + all-minilm', teresis: true, right: 100, answered: 100, updates: 20, paraphrase: 20, writeLlmCalls: 0, ingest: '56 s', ingestS: 56},
    {label: 'Teresis, no model', teresis: true, right: 99, answered: 99, updates: 20, paraphrase: 20, writeLlmCalls: 0, ingest: '23 s', ingestS: 23},
    {label: 'mem0 OSS (infer=True, LLM on write)', right: 93, answered: 93, updates: 20, paraphrase: 19, writeLlmCalls: 88, ingest: '321 s', ingestS: 321},
    {label: 'holographic (Hermes plugin)', right: 64, answered: 98, updates: 0, paraphrase: 5, writeLlmCalls: 0, ingest: '7 s', ingestS: 7},
  ],
  note: '"Answered" leaves out questions lost to temporary rate-limit errors from the answer model (1 for Teresis no model, 7 for mem0, 2 for holographic).',
};

export const RESULTS_URL = 'https://github.com/raitoxlol/teresis/tree/main/bench/results';
export const README_BENCH_URL = 'https://github.com/raitoxlol/teresis#head-to-head-longmemeval';

// ---------------------------------------------------------------------------------------------
// Guided terminal. One real session, run in order against an empty store. `rows` is the state of
// memory.db after the step, derived from the same output (ids are the real ones the CLI printed).

export type DemoRow = {id: string; scope: string; fact: string; key?: string; state: 'current' | 'superseded'};
export type DemoStep = {
  id: string;
  /** short label for the step button */
  label: string;
  /** one sentence: what this step proves */
  point: string;
  cmd: string;
  out: string[];
  /** ids touched by this step, to highlight in the table */
  touched: string[];
};

export const DEMO_STEPS: DemoStep[] = [
  {
    id: 'create',
    label: 'Remember a fact',
    point: 'A named fact becomes one line in the memory file.',
    cmd: 'teresis remember "Editor is VS Code" -s user --key user.editor',
    out: ['created 992df7e44c554cc9'],
    touched: ['992df7e44c554cc9'],
  },
  {
    id: 'supersede',
    label: 'Change it',
    point: 'Same name, new value. The old value moves to the history.',
    cmd: 'teresis remember "Editor is Neovim" -s user --key user.editor',
    out: ['superseded 1e02937788b74b12 (replaced 992df7e44c554cc9)'],
    touched: ['1e02937788b74b12', '992df7e44c554cc9'],
  },
  {
    id: 'duplicate',
    label: 'Say it again',
    point: "Saying it again doesn't add a copy. The same line just gets stronger.",
    cmd: 'teresis remember "Editor is Neovim" -s user --key user.editor',
    out: ['duplicate 1e02937788b74b12'],
    touched: ['1e02937788b74b12'],
  },
  {
    id: 'recall',
    label: 'Recall it',
    point: 'Looking it up gives only the latest value.',
    cmd: 'teresis recall "which editor" -s user',
    out: ['1e02937788b74b12  [fact · user · key=user.editor · 1.014]', '    Editor is Neovim'],
    touched: ['1e02937788b74b12'],
  },
  {
    id: 'history',
    label: 'Read its history',
    point: 'The old value is still there, marked as replaced.',
    cmd: 'teresis history -s user --key user.editor',
    out: [
      '992df7e44c554cc9  [fact · user · key=user.editor · SUPERSEDED]',
      '    Editor is VS Code',
      '1e02937788b74b12  [fact · user · key=user.editor]',
      '    Editor is Neovim',
    ],
    touched: ['992df7e44c554cc9', '1e02937788b74b12'],
  },
  {
    id: 'project',
    label: 'Add a project fact',
    point: 'Memories go in folders. This one goes in project/atlas.',
    cmd: 'teresis remember "Atlas uses PostgreSQL 16" -s project/atlas --key atlas.database',
    out: ['created 41204422ca6a4eda'],
    touched: ['41204422ca6a4eda'],
  },
  {
    id: 'typo',
    label: 'Misspell the query',
    point: 'It still finds the answer through the typo.',
    cmd: 'teresis recall "postgress" -s project/atlas --explain',
    out: [
      '41204422ca6a4eda  [fact · project/atlas · key=atlas.database · 1.000]',
      '    Atlas uses PostgreSQL 16',
      "    why: {'channels': {'trigram': 1.0}, 'relevance': 1.0, 'recency': 1.0}",
    ],
    touched: ['41204422ca6a4eda'],
  },
  {
    id: 'sibling',
    label: 'Add a sibling project',
    point: 'Helios is a separate project, next to Atlas.',
    cmd: 'teresis remember "Helios runs on MySQL 8" -s project/helios --key helios.database',
    out: ['created a665c5b0ce5d428d'],
    touched: ['a665c5b0ce5d428d'],
  },
  {
    id: 'isolate',
    label: 'Ask from Atlas',
    point: "Atlas can't see Helios. Only the Atlas database fact comes back.",
    cmd: 'teresis recall "which database" -s project/atlas',
    out: ['41204422ca6a4eda  [fact · project/atlas · key=atlas.database · 1.014]', '    Atlas uses PostgreSQL 16'],
    touched: ['41204422ca6a4eda'],
  },
  {
    id: 'redact',
    label: 'Paste a secret',
    point: "The secret key is blanked out before it's saved.",
    cmd: 'teresis remember "Deploy key is sk-proj-abc123def456ghi789jkl012mno345pqr678" -s project/atlas',
    out: ['memory content contained openai_key; stored redacted', 'created 09370dc64487445d'],
    touched: ['09370dc64487445d'],
  },
];

/** memory.db after step index i (0-based). Derived from the outputs above. */
export function demoRows(stepIndex: number): DemoRow[] {
  const rows: DemoRow[] = [];
  if (stepIndex >= 0) rows.push({id: '992df7e44c554cc9', scope: 'user', fact: 'Editor is VS Code', key: 'user.editor', state: stepIndex >= 1 ? 'superseded' : 'current'});
  if (stepIndex >= 1) rows.push({id: '1e02937788b74b12', scope: 'user', fact: 'Editor is Neovim', key: 'user.editor', state: 'current'});
  if (stepIndex >= 5) rows.push({id: '41204422ca6a4eda', scope: 'project/atlas', fact: 'Atlas uses PostgreSQL 16', key: 'atlas.database', state: 'current'});
  if (stepIndex >= 7) rows.push({id: 'a665c5b0ce5d428d', scope: 'project/helios', fact: 'Helios runs on MySQL 8', key: 'helios.database', state: 'current'});
  if (stepIndex >= 9) rows.push({id: '09370dc64487445d', scope: 'project/atlas', fact: 'Deploy key is [REDACTED:openai_key]', state: 'current'});
  return rows;
}

// ---------------------------------------------------------------------------------------------
// Scope explorer. The rule is store.py scope_chain(): a scope, each of its parents, then global.

export const SCOPES = ['global', 'user', 'project', 'project/atlas', 'project/atlas/agent-x', 'project/helios'] as const;

export function scopeChain(scope: string): string[] {
  const parts = scope.split('/').filter(Boolean);
  const chain = parts.map((_, i) => parts.slice(0, parts.length - i).join('/'));
  if (!chain.includes('global')) chain.push('global');
  return chain;
}

// ---------------------------------------------------------------------------------------------
// Works with. Hermes is the native integration; the others connect over MCP.

export const HERMES_HOOKS = [
  {hook: 'prefetch', does: 'Before each reply, looks things up in the Hermes profile, your user notes and global notes.'},
  {hook: 'sync_turn', does: 'Saves each turn, but only if you turn that on. Pulling rules out of turns is a separate opt-in.'},
  {hook: 'on_memory_write', does: "Keeps Hermes' own memory tool in sync: add, replace, remove."},
  {hook: 'on_pre_compress', does: 'Saves the lasting facts from old messages before Hermes compresses them.'},
  {hook: 'on_delegation', does: 'Saves what a subagent was asked to do and what it did.'},
  {hook: 'subagent · cron · flush', does: 'Read-only. Nothing gets saved.'},
];

export const PIPX = 'pipx install git+https://github.com/raitoxlol/teresis.git';

export const INSTALL = {
  tabs: [
    {
      id: 'hermes',
      label: 'Hermes',
      text: 'Adds Teresis to one Hermes profile and turns it on. Check that it says Provider: teresis, then start a new chat.',
      code: `${PIPX}\nteresis hermes install --activate --profile default\nhermes --profile default memory status`,
    },
    {
      id: 'claude',
      label: 'Claude Code',
      text: 'Starts the MCP server. New memories go in the first scope; look-ups search every scope you list, plus the ones above them.',
      code: `${PIPX}\nclaude mcp add teresis -- teresis serve --scope project/atlas --scope user`,
    },
    {
      id: 'codex',
      label: 'Codex',
      text: 'Points Codex at one memory file, then tests a save, a look-up and a delete. It only changes its own entry.',
      code: `${PIPX}\nteresis setup --only codex\nteresis doctor`,
    },
    {
      id: 'mcp',
      label: 'Any MCP client',
      text: 'Any app that speaks MCP can start the same server. Add more --scope flags if you need them.',
      code: `${PIPX}\n{ "mcpServers": { "teresis": {\n    "command": "teresis", "args": ["serve", "--scope", "global"] } } }`,
    },
    {
      id: 'cli',
      label: 'CLI',
      text: 'The command line tool uses the same file. Saving under the same name replaces the old value and keeps it in the history.',
      code: `${PIPX}\nteresis remember "Atlas uses PostgreSQL 16" -s project/atlas --key atlas.database\nteresis recall "atlas db" -s project/atlas`,
    },
    {
      id: 'python',
      label: 'Python',
      text: 'MemoryStore opens the same file as everything else.',
      code: 'from teresis import MemoryStore\nm = MemoryStore()\nm.remember("Editor is Neovim", scope="user", key="user.editor")\nm.recall("which editor?", scope=["project/atlas", "user"])',
    },
  ],
};

// ---------------------------------------------------------------------------------------------
// Hero replay. Two agent sessions on one memory.db. Tool names, arguments and result text use the
// exact MCP output format (captured from `teresis serve` against an empty store: memory_remember
// returns "<status>: <id> (replaced <id>)", memory_recall returns "[id] (kind, scope, key=…, agent · day) text").

export const SESSION = {
  oldId: 'f493f599f3744745',
  newId: '15f0b5a3300f4cbb',
  file: '~/.local/share/teresis/memory.db',
  write: {
    agent: 'Claude Code',
    when: 'Wed 18 Nov',
    user: 'Atlas is on PostgreSQL 16 now. The upgrade from 15 is done.',
    args: '{"content": "Atlas moved to PostgreSQL 16", "key": "atlas.database"}',
    result: 'superseded: 15f0b5a3300f4cbb (replaced f493f599f3744745)',
    reply: 'Saved. The PostgreSQL 15 entry stays in history.',
  },
  read: {
    agent: 'Codex',
    when: 'Sat 21 Nov · new chat',
    user: 'Write the migration for the new users table in Atlas.',
    args: '{"query": "atlas database"}',
    result: '[15f0b5a3300f4cbb] (fact, project/atlas, key=atlas.database, claude-code · 2026-11-18) Atlas moved to PostgreSQL 16',
    reply: 'Atlas runs PostgreSQL 16, saved by Claude Code on 18 Nov. Writing the migration for 16.',
  },
};
