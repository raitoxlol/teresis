// SQLite and experimental mmap benchmarks. Every number is copied
// from a write-up in bench/ at the revision it names, or from a script anyone can rerun. Do not add
// a number here without the file it comes from, and keep each harness in its own table.

import {GITHUB} from './data';

const BLOB = `${GITHUB}/blob/main`;

export const SOURCES = {
  sessions: `${BLOB}/bench/session_recall.md`,
  calibrated: `${BLOB}/bench/locomo_hybrid_gap.md`,
  mmap: `${BLOB}/bench/mmap_engine.md`,
  hybrid: `${BLOB}/bench/locomo_hybrid.md`,
  graph: `${BLOB}/bench/locomo_graph.md`,
  consolidation: `${BLOB}/bench/locomo_consolidation.md`,
  branches: `${BLOB}/docs/memory-branches.md`,
  downstream: `${BLOB}/bench/corrections_downstream.py`,
  ranking: `${BLOB}/src/teresis/ranking.py`,
};

export type Part = {id: string; title: string; body: string; facts: string[]};

export const PARTS: Part[] = [
  {
    id: 'hybrid',
    title: 'Offline hybrid retrieval',
    body: 'Teresis starts with a text search. A local embedding model can also find notes that use different words. If the model takes more than 50 ms, Teresis keeps the original text results.',
    facts: ['Top-50 lexical ∪ top-50 dense, 0.6 / 0.4 score blend', '`vector_deadline_ms = 50`', 'CPU only, model files staged locally, no network'],
  },
  {
    id: 'graph',
    title: 'Evidence graph and belief revision',
    body: 'Each write adds `derived` and `depends` edges in SQLite using rules, not a model. When a basis fact is superseded, forgotten or corrected, memories built on it lose 60% of their score (halved per extra hop) and are capped below the current fact. Two-hop graph propagation exists but is off by default because it did not help LoCoMo.',
    facts: ['0 LLM calls per write', '`revision = 0.6` on, `graph = 0` off', 'Revised hits are flagged in `explain` output'],
  },
  {
    id: 'branches',
    title: 'Git-style memory branches',
    body: 'Fork a scope for one task, stage writes on the branch, diff it, then merge it or delete it. Branch writes stay out of main recall until merge, and a merge can be rolled back by its `merge_id`. Claude Code, Codex and Hermes reach the same branches through `teresis branch`, the `memory_branch` MCP tool or Python.',
    facts: ['fork · remember · recall · diff · merge · rollback · delete', 'Names like `claude-code/task-42`, `codex/task-43`', 'Optional `--probe` recall checks gate a merge'],
  },
  {
    id: 'consolidation',
    title: 'Offline idle consolidation',
    body: 'An opt-in worker links related memories while the host is idle. It reuses stored vectors and entity links, writes bridge edges and candidate conflicts, and never calls an encoder, LLM or network. It never changes or retires a claim.',
    facts: ['16 rows per slice, 50 ms soft deadline', '`run_idle_consolidation()` on a host thread', 'Off by default; retrieval use is opt-in'],
  },
];

export const SINGLE_FILE =
  'One local SQLite file holds facts, earlier versions and links between them. The default search works without a model. To search by meaning as well as by words, you can add a local embedding model.';

export type ArchTable = {
  id: string;
  title: string;
  columns: string[];
  rows: {label: string; teresis?: boolean; cells: string[]}[];
  note: string;
  source: {label: string; href: string};
  /** id of the REPRO block that reruns this table */
  repro?: string;
};

export const ARCH_TABLES: ArchTable[] = [
  {
    id: 'session-recall',
    title: 'Finding past conversations',
    columns: ['Method', 'All sources found', 'All sources quoted in full', 'All sources when linking clues'],
    rows: [
      {label: 'Keyword search', cells: ['709/1,536', '409/1,536', '29/282']},
      {label: 'Session recall, same length limit', cells: ['915/1,536', '794/1,536', '39/282']},
      {label: 'Session recall, 1,200-token budget', cells: ['1,008/1,536', '1,008/1,536', '53/282']},
    ],
    note: 'Session search was already available in 0.7.1. Each LoCoMo question counts once if the first ten results include every required message. A reference can point to a shortened quote. At the same reply length limit, session recall gained 245 questions and lost 39. The default 1,200-token budget can return longer replies. Most questions that require linking several clues still lack a source. We used two of the ten conversations during development. This test scores messages retrieved, without generating answers.',
    source: {label: 'bench/session_recall.md', href: SOURCES.sessions},
  },
  {
    id: 'calibrated-hybrid',
    title: 'Text search with local embeddings on LoCoMo10',
    columns: ['Configuration', 'All 10 conversations', 'Held-out 5–9', 'Median query'],
    rows: [
      {label: 'BGE-small, before calibration', cells: ['1,125/1,536 (73.24%)', '565/776 (72.81%)', '21.20 ms']},
      {label: 'BGE-small, with calibration', teresis: true, cells: ['1,160/1,536 (75.52%)', '577/776 (74.36%)', '21.10 ms']},
    ],
    note: 'Both runs searched the same saved notes with the same local model. We counted questions with at least one supporting message in the first five results. The second run adjusted the model scores relative to their average before combining them with text matches. This change shipped in 0.7.1.',
    source: {label: 'bench/locomo_hybrid_gap.md', href: SOURCES.calibrated},
  },
  {
    id: 'mmap-scale',
    title: 'C++ memory store at 50,000 records',
    columns: ['Backend', 'Median / p95 recall', 'Disk after clean close', 'Process-crash recovery'],
    rows: [
      {label: 'SQLite NORMAL', cells: ['1,280.668 / 1,575.050 ms', '133.39 MiB', '2.34 ms']},
      {label: 'Native hybrid mmap', teresis: true, cells: ['24.5 / 53.0 ms', '23.9 MiB', '732.58 ms']},
    ],
    note: 'The opt-in C++20 engine stores text, vectors and evidence edges in one `.teresis` file. This run used 50,000 synthetic records with shared lexical terms and deterministic fixture vectors. Latency is end to end on this workload, not a general speedup. This build rebuilt metadata and postings on open; recovery measured a process crash, not power loss. SQLite remains the default.',
    source: {label: 'bench/mmap_engine.md', href: SOURCES.mmap},
  },
  {
    id: 'mmap-retrieval',
    title: 'Experimental mmap retrieval on LoCoMo10 and RULER',
    columns: ['Top-five retrieval', 'SQLite + BGE-small', 'Native hybrid + BGE-small'],
    rows: [
      {label: 'LoCoMo10', cells: ['1,150/1,536', '1,120/1,536 (72.9%)']},
      {label: 'LoCoMo10, held-out 5–9', cells: ['572/776', '554/776']},
      {label: 'MemoryAgentBench RULER QA1', cells: ['96/100', '99/100']},
      {label: 'MemoryAgentBench RULER QA2', cells: ['58/100', '66/100']},
    ],
    note: 'In this separate offline run, native hybrid retrieved fewer exact gold LoCoMo turns than its paired SQLite baseline and more answer spans on both RULER contexts. RULER counts an answer alias in the top five, not a generated answer. These are end-to-end configurations with different ranking logic; this is not the paired SQLite calibration run.',
    source: {label: 'bench/mmap_engine.md', href: SOURCES.mmap},
  },
  {
    id: 'offline-hybrid',
    title: 'Offline hybrid retrieval on LoCoMo',
    columns: ['Configuration', 'All 10 conversations', 'Held-out 5–9', 'Median / p95 query', 'Peak RSS'],
    rows: [
      {label: 'Lexical, no model', cells: ['1,078/1,536 (70.18%)', '532/776 (68.56%)', '9.80 / 13.42 ms', '51.06 MiB']},
      {label: 'Hybrid, BGE-small ONNX', teresis: true, cells: ['1,181/1,536 (76.89%)', '587/776 (75.64%)', '10.70 / 15.57 ms', '302.02 MiB']},
    ],
    note: 'recall_any@5 over exact gold dialogue turns, 1,536 questions. Fusion settings were chosen on conversations 0–4 only; 5–9 were held out. The 50 ms deadline sent 3 of 1,536 queries to lexical fallback. Four-vCPU Xeon, CPU only, run inside a network namespace with no route out. This is the benchmark prototype at revision 3aa40d42, not production SQLite hybrid.',
    source: {label: 'bench/locomo_hybrid.md', href: SOURCES.hybrid},
    repro: 'repro-hybrid',
  },
  {
    id: 'consolidation',
    title: 'Idle consolidation on LoCoMo',
    columns: ['Configuration', 'All 10 conversations', 'Held-out 5–9'],
    rows: [
      {label: 'Lexical store, no model', cells: ['1,078/1,536 (70.18%)', '532/776 (68.56%)']},
      {label: 'Store hybrid, cached vectors', cells: ['1,114/1,536 (72.53%)', '552/776 (71.13%)']},
      {label: 'Store hybrid + idle bridges', teresis: true, cells: ['1,115/1,536 (72.59%)', '554/776 (71.39%)']},
      {label: 'Store hybrid + bridges + feedback tuning', cells: ['1,116/1,536 (72.66%)', '552/776 (71.13%)']},
    ],
    note: 'recall_any@5 at revision b0c93b9, a different harness from the prototype table above. Across the 10 databases the idle worker processed 5,882 rows and wrote 35,190 bridge edges in 439 slices: 22.65 s of active work, slowest slice 73.17 ms, peak RSS 26.89 MiB. Bridges moved recall by one or two questions; both features stay off by default.',
    source: {label: 'bench/locomo_consolidation.md', href: SOURCES.consolidation},
    repro: 'repro-consolidation',
  },
  {
    id: 'evidence-graph',
    title: 'Evidence graph propagation on LoCoMo',
    columns: ['Configuration', 'All 10 conversations', 'Held-out 5–9', 'Median / p95 query'],
    rows: [
      {label: 'Lexical', cells: ['1,078/1,536 (70.18%)', '532/776 (68.56%)', '8.83 / 13.49 ms']},
      {label: 'Lexical + graph 0.1', cells: ['1,088/1,536 (70.83%)', '538/776 (69.33%)', '12.72 / 18.81 ms']},
      {label: 'Hybrid prototype', teresis: true, cells: ['1,181/1,536 (76.89%)', '587/776 (75.64%)', '14.12 / 20.40 ms']},
      {label: 'Hybrid prototype + graph 0.1', cells: ['1,174/1,536 (76.43%)', '580/776 (74.74%)', '16.71 / 23.19 ms']},
    ],
    note: 'recall_any@5. The graph setting was tuned on conversations 0–4 and applied unchanged to 5–9. It helped lexical search and hurt hybrid search, so `graph` stays 0 by default. Latency here includes this harness re-scoring every query through `MemoryStore.propagate`, so compare rows within this table only.',
    source: {label: 'bench/locomo_graph.md', href: SOURCES.graph},
    repro: 'repro-graph',
  },
  {
    id: 'belief-revision',
    title: 'Belief revision',
    columns: ['Suite', 'Revision off', 'Revision on (default)'],
    rows: [
      {label: 'Downstream revision, 15 cases', teresis: true, cells: ['7/15', '15/15']},
      {label: 'Corrections, 30 cases', cells: ['29/30', '29/30']},
      {label: 'Corrections held-out, 20 cases', cells: ['17/20', '17/20']},
      {label: 'Corrections held-out 2, 17 cases', cells: ['13/17', '13/17']},
    ],
    note: 'A downstream case writes a basis fact, a memory built on it, then a correction. It passes when the current fact outranks the stale dependent, or the two-hop dependent is flagged as revised. Five control cases with no correction must keep the dependent first, so revision cannot just demote everything. The correction suites were run before and after the change and did not move.',
    source: {label: 'bench/locomo_graph.md', href: SOURCES.graph},
    repro: 'repro-graph',
  },
];

const STAGE = `git clone https://github.com/raitoxlol/teresis && cd teresis
mkdir -p .data/locomo-hybrid/bge-small
curl -fsSL -o .data/locomo10.json https://raw.githubusercontent.com/snap-research/locomo/3eb6f2c585f5e1699204e3c3bdf7adc5c28cb376/data/locomo10.json
echo "79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4  .data/locomo10.json" | sha256sum -c
python3.12 -m venv .venv && . .venv/bin/activate
pip install fastembed==0.10.0 onnxruntime==1.32.0 numpy==2.5.5
BGE=https://huggingface.co/Qdrant/bge-small-en-v1.5-onnx-Q/resolve/aa8f8b060edb00e03bfdd08813a2949946c8ba55
for f in model_optimized.onnx config.json special_tokens_map.json tokenizer.json tokenizer_config.json; do
  curl -fsSL -o ".data/locomo-hybrid/bge-small/$f" "$BGE/$f"
done
echo "51f1bd0addd6e859e42c2c8021a5e5461385bb676a649f4b269aa445449f2431  .data/locomo-hybrid/bge-small/model_optimized.onnx" | sha256sum -c`;

export type Repro = {id: string; label: string; code: string; note: string; source: string};

export const REPRO: Repro[] = [
  {
    id: 'stage',
    label: 'Stage the data and encoder once (online)',
    code: STAGE,
    note: 'Linux with Python 3.12. Pins the LoCoMo10 file and the BGE-small ONNX snapshot by hash. Everything after this step runs offline.',
    source: SOURCES.hybrid,
  },
  {
    id: 'repro-hybrid',
    label: 'Offline hybrid retrieval',
    code: `unshare -Urn env HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1 sh -eux <<'SH'
python bench/locomo.py --data .data/locomo10.json --system teresis --out .data/baseline
python bench/locomo_hybrid.py lexical all
python bench/locomo_hybrid.py encode dev
python bench/locomo_hybrid.py tune dev
python bench/locomo_hybrid.py encode holdout
python bench/locomo_hybrid.py serve all --selected '["context","score",0.4,0.15,false]'
SH`,
    note: '`unshare -Urn` drops the network, so the run proves the encoder is offline; it needs unprivileged user namespaces. Add `--inject-fallback model|index|deadline` to `serve` to check that each failure returns the lexical result.',
    source: SOURCES.hybrid,
  },
  {
    id: 'repro-graph',
    label: 'Evidence graph and belief revision',
    code: `unshare -Urn env HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1 sh -eux <<'SH'
python bench/locomo_hybrid.py encode dev
python bench/locomo_hybrid.py encode holdout
python bench/locomo_graph.py tune dev
python bench/locomo_graph.py serve all --selected '{"graph": 0.1, "graph_seeds": 10, "graph_alpha": 0.3}'
SH
PYTHONPATH=src python bench/corrections_downstream.py
PYTHONPATH=src python bench/corrections_downstream.py --revision 0`,
    note: 'The two revision commands need no data, model or network and finish in seconds: expect `"passed": 15` and then `"passed": 7` out of 15.',
    source: SOURCES.graph,
  },
  {
    id: 'repro-consolidation',
    label: 'Idle consolidation',
    code: `test -d .data/historical || git worktree add --detach .data/historical 3aa40d4282b28ea4b272b075312f72491dc87a27
test -d .data/current || git worktree add --detach .data/current b0c93b9
unshare -Urn env HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1 sh -eux <<'SH'
python .data/historical/bench/locomo.py --data .data/locomo10.json --system teresis --out .data/historical-report
python .data/current/bench/locomo.py --data .data/locomo10.json --system teresis --out .data/main-report
python bench/locomo_hybrid.py encode all
rm -rf .data/locomo-consolidation
python bench/locomo_consolidation.py prepare
python bench/locomo_consolidation.py profile
python bench/locomo_consolidation.py eval
python bench/locomo_consolidation.py compare --historical .data/historical-report/locomo-teresis.json --main .data/main-report/locomo-teresis.json
SH`,
    note: 'Safe to rerun: it reuses the worktrees and rebuilds the work directory. Prepares one database per conversation, profiles the idle worker, then compares recall with and without bridge edges.',
    source: SOURCES.consolidation,
  },
  {
    id: 'repro-branches',
    label: 'Memory branches from a source checkout',
    code: `env PYTHONPATH=src TERESIS_DB=/tmp/branch-demo.db sh -eux <<'SH'
python -m teresis remember "Atlas release bundles are signed." -s project/atlas
python -m teresis branch fork codex/task-43 --scope project/atlas
python -m teresis branch remember codex/task-43 "Atlas release bundles include a checksum." --scope project/atlas
python -m teresis recall "release checksum" -s project/atlas
python -m teresis branch diff codex/task-43 --scope project/atlas
python -m teresis branch merge codex/task-43 --scope project/atlas
python -m teresis recall "release checksum" -s project/atlas
SH`,
    note: 'The first recall prints only the signed-bundles fact because the checksum is still on the branch. After the merge, recall lists both. Branches are included in 0.8.0.',
    source: SOURCES.branches,
  },
];

export type QA = {q: string; a: string};

export const BENCH_FAQ: QA[] = [
  {
    q: 'Does Teresis hybrid retrieval need the network or a GPU?',
    a: 'No. The encoder is a local BGE-small ONNX file run on CPU with `local_files_only`. The repository benchmark ran in a network namespace with no route out. Without staged model files, Teresis uses lexical SQLite search.',
  },
  {
    q: 'What happens when the embedding model is slow or missing?',
    a: 'Teresis keeps the text matches in their original order. It only adds matches from the model if they arrive within the time limit, 50 ms by default. In the LoCoMo run, 3 of 1,536 queries used text search alone.',
  },
  {
    q: 'How much does hybrid retrieval improve LoCoMo recall?',
    a: 'In the paired production run with local BGE-small, calibrating the SQLite hybrid scores lifted LoCoMo10 recall_any@5 from 73.24% to 75.52% (1,160 of 1,536 questions). The separate 76.89% result is from the benchmark prototype, not the production store.',
  },
  {
    q: 'Does Teresis 0.8.0 include the mmap engine?',
    a: 'Yes. Compatible Linux and Apple Silicon wheels include the opt-in C++20 engine. SQLite remains the default for the CLI, MCP, Hermes and MemoryStore.',
  },
  {
    q: 'Does the evidence graph or belief revision call an LLM?',
    a: 'No. Edges are written by rules at save time and revision is a score adjustment in SQLite. Revision lifted the downstream suite from 7/15 to 15/15 with no change on the correction suites. Graph propagation is off by default because it lowered hybrid LoCoMo recall from 1,181 to 1,174.',
  },
  {
    q: 'Can Claude Code, Codex and Hermes work on separate memory branches?',
    a: 'Yes. Each task can use its own branch in the same SQLite file, for example `codex/task-43`. Branch writes stay out of main recall until `teresis branch merge`, which can require `--probe` recall checks to pass. `delete` drops an unmerged branch and `rollback` undoes a merge. MCP clients and Hermes use the `memory_branch` tool.',
  },
  {
    q: 'What does idle consolidation do, and does it cost model calls?',
    a: 'It links related memories with bridge edges and lists candidate conflicts while the host is idle, 16 rows per slice under a 50 ms soft deadline. It uses stored vectors and entity links only: no encoder, LLM or network call. On LoCoMo it moved recall by one or two questions, so it is opt-in.',
  },
  {
    q: 'Are these numbers comparable with Mem0, Zep or other providers?',
    a: 'Only within one table. The architecture tables compare Teresis configurations from one harness each. Cross-provider tables below name the protocol and version of each system, and self-reported scores use different answer models and are not a ranking.',
  },
];
