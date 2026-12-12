// Buyer-question pages, one per question. The first two sentences of `answer` answer the question.
// Cite repository benchmarks separately from setup checks run with the released CLI.

import {BENCHMARKS, BREW, GUIDE, UVX} from './data';

const PIPX = 'pipx install git+https://github.com/raitoxlol/teresis.git';

export type AnswerLink = {label: string; href: string};

export type AnswerPageData = {
  slug: string;
  /** <title>, kept under ~70 characters */
  title: string;
  /** meta description */
  description: string;
  question: string;
  /** Two sentences that answer the question. Rendered first, as the lead. */
  answer: [string, string];
  command: {label: string; code: string; note: string};
  output?: {label: string; lines: string[]};
  how: {title: string; body: string}[];
  evidence?: {title: string; rows: {label: string; value: string}[]; note: string; source: AnswerLink};
  limits: string[];
  related: AnswerLink[];
};

export const ANSWERS: AnswerPageData[] = [
  {
    slug: 'hermes-agent-memory',
    title: 'Hermes Agent memory without saving every chat | Teresis',
    description: 'Use Teresis with Hermes Agent to recall local facts, keep MEMORY.md and USER.md, and turn off conversation capture. No extra model or API key required.',
    question: 'Can Hermes Agent remember facts without saving every chat?',
    answer: [
      'Yes. Teresis can look up saved facts in local SQLite before Hermes replies, even with conversation capture off.',
      'Use \`--no-capture-turns\` when you activate Teresis. Hermes still keeps its own session history.',
    ],
    command: {
      label: 'Keep notes and skip turn capture',
      code: `${BREW}\nteresis hermes install --activate --profile default --no-capture-turns\nhermes --profile default memory status`,
      note: 'Use Homebrew on macOS or Linux with an existing Hermes profile. Replace \`default\` in both commands if needed. Look for \`Provider: teresis\` and start a new session.',
    },
    how: [
      {
        title: 'Keep your existing notes',
        body: 'First CLI activation imports \`MEMORY.md\` and \`USER.md\` and leaves both files in place. Add \`--no-import-existing\` to skip the copy. Teresis follows later changes made through the built-in memory tool.',
      },
      {
        title: 'Choose what to record',
        body: 'The CLI turns capture on at first activation unless you opt out. You can run the activation command above again to turn it off. Omit both capture flags to keep your current setting. The marketplace plugin alone starts with capture off.',
      },
      {
        title: 'Try a decision in a new chat',
        body: 'Ask Hermes to save “Atlas uses PostgreSQL 16” as a fact. Start a new chat and ask which database Atlas uses. Check the saved entry in \`teresis ui\` using the profile database path if you want to see the source.',
      },
      {
        title: 'Know where facts live',
        body: 'A new profile uses \`$HERMES_HOME/teresis/memory.db\` by default. Run \`teresis doctor --proof\` to check the provider, capture setting and file. Claude Code and Codex use a separate file unless you set up sharing.',
      },
    ],
    evidence: {
      title: 'What happened in a clean profile',
      note: 'We activated the v0.6.5 CLI with one test entry in each notes file, then switched capture on and off. We checked the database and the original files without calling a chat model.',
      rows: [
        {label: 'Notes imported', value: '2 of 2'},
        {label: 'Original files changed', value: '0 of 2'},
        {label: 'After running --no-capture-turns again', value: 'Capture off'},
      ],
      source: {label: 'How to check your profile', href: `${GUIDE}#hermes-agent`},
    },
    limits: [
      'For a few standing preferences, try the built-in Hermes notes first. Add Teresis for searchable facts, corrections and version history. It skips trivial prompts and can miss paraphrases.',
      'With turn capture off, deliberately saved facts remain available. Turning it off leaves old records in place. It does not disable other Hermes features or change what your model provider receives.',
      'Teresis costs $0. Local search needs no GPU, embedding model or API key. Recalled text still uses model context and optional hosted embeddings may incur charges.',
      'The CLI respects existing database paths and will not replace another active external provider. The marketplace pins a separate version. Choose one install method for a profile.',
    ],
    related: [
      {label: 'Hermes marketplace entry and version', href: 'https://hermesagent.com/marketplace/teresis'},
      {label: 'Share local memory with Claude Code and Codex', href: 'claude-code-codex-shared-memory'},
      {label: 'Correct a fact and keep its history', href: 'stop-stale-facts'},
      {label: 'Compare local memory options', href: 'compare'},
    ],
  },
  {
    slug: 'claude-code-codex-shared-memory',
    title: 'Make Claude Code and Codex remember the same project facts',
    description:
      'Point Claude Code and Codex at one local Teresis memory file: teresis setup registers the same MCP server in both, so a fact either agent saves can be recalled by the other.',
    question: 'How do I make Claude Code and Codex remember the same project facts?',
    answer: [
      'Point your agents at one local Teresis file. Run `teresis setup` once for Claude Code, Codex, and Cursor (or `teresis hermes install --activate` for Hermes) so they all read and write the same shared memory.',
      'Everything lives in `~/.local/share/teresis/memory.db` on your machine — no cloud account, server, or vendor sync required.',
    ],
    command: {
      label: 'Install, wire every client, then check',
      code: `${PIPX} && teresis setup && teresis doctor`,
      note: 'Run `teresis setup --dry-run` first to see what would change. Setup edits only its own teresis entry in each client config.',
    },
    how: [
      {
        title: 'One server entry, one file',
        body: 'Setup resolves the database path once and writes it into each detected client, so a desktop app launched with a different environment does not open a different file. Pass the same --db to setup and doctor to use another path.',
      },
      {
        title: 'Scopes keep projects apart',
        body: 'Scopes are paths such as global, user and project/atlas. Recall reads a scope and its parents, never its siblings, so facts about one repository do not surface in another.',
      },
      {
        title: 'Keys keep the latest value',
        body: 'Save a fact that can change with a stable key, such as atlas.database. The next value saved under that key replaces it for both agents, and history keeps the old one.',
      },
      {
        title: 'doctor checks the wiring',
        body: 'teresis doctor runs a write, recall and forget probe against the database and checks that each saved launcher points at it. It does not start the agents or verify a running session.',
      },
    ],
    limits: [
      'Claude Code and Codex save only when the agent calls the memory tools. Automatic capture of conversation turns exists only in the Hermes provider. The MCP server sends usage instructions when it starts; a line in CLAUDE.md or AGENTS.md ("call memory_context at the start of a task, save durable facts with memory_remember") makes the habit explicit.',
      'To prove the round trip, save a disposable fact in one agent, recall it in the other, then forget it.',
      'Updating an existing Codex TOML config needs Python 3.11 or later, or the optional tomli package on Python 3.10.',
      'One file per machine. To share across machines, teresis sync moves encrypted bundles that you host; there is no managed sync.',
      'Scopes are namespaces, not access control. Anyone who can open the file can read every scope; use separate files when you need isolation.',
    ],
    related: [
      {label: 'Stop an agent using a fact you already changed', href: 'stop-stale-facts'},
      {label: 'Agent memory with no LLM call on write', href: 'memory-without-llm'},
      {label: 'Setup and doctor in the guide', href: `${GUIDE}#wire-every-agent-at-once-teresis-setup--teresis-doctor`},
    ],
  },
  {
    slug: 'stop-stale-facts',
    title: 'Stop an agent using a fact you already changed',
    description:
      'Give facts that change a stable key, or state the change with a cue such as "actually": Teresis supersedes the old value, recall returns only the current one, and history keeps the old one.',
    question: 'How do I stop my agent using a fact I already changed?',
    answer: [
      'Save facts that change under a stable key, or state the change with a cue such as "actually" or "no, it is": Teresis then supersedes the old value, so recall returns only the current one while history keeps the old one.',
      'This happens on write, with rules and no model call, so the same correction gives the same result every time.',
    ],
    command: {
      label: 'Save a changed fact under a key',
      code: `${UVX} remember "Atlas deploys on Mondays" -s project/atlas --key atlas.deploy_day`,
      note: 'Inside an agent, the same thing is memory_remember with a key, or memory_update on the current id.',
    },
    output: {
      label: 'Output after "Fridays", then "Mondays", then a cue-only correction',
      lines: [
        '$ teresis remember "Atlas deploys on Fridays" -s project/atlas --key atlas.deploy_day',
        'created 3ad84b7cbb384830',
        '$ teresis remember "Atlas deploys on Mondays" -s project/atlas --key atlas.deploy_day',
        'superseded f088f28c97f24ce2 (replaced 3ad84b7cbb384830)',
        '$ teresis history -s project/atlas --key atlas.deploy_day',
        '3ad84b7cbb384830  [fact · project/atlas · key=atlas.deploy_day · SUPERSEDED]',
        '    Atlas deploys on Fridays',
        'f088f28c97f24ce2  [fact · project/atlas · key=atlas.deploy_day]',
        '    Atlas deploys on Mondays',
        '$ teresis remember "Atlas uses port 4400" -s project/atlas',
        'created 3d5635fc97604a0f',
        '$ teresis remember "Actually, Atlas uses port 6600" -s project/atlas',
        'superseded abbe435ac50643e0 (replaced 3d5635fc97604a0f)',
      ],
    },
    how: [
      {
        title: 'Keys make a fact an updatable slot',
        body: 'A key such as user.editor or atlas.database names one fact. A new value under the same key supersedes the old one instead of sitting next to it.',
      },
      {
        title: 'Cues correct without a key',
        body: '"Actually, the port is 6600", "no, use emacs" and negations supersede the matching old value even when no key was given.',
      },
      {
        title: 'Old values stay out of the context',
        body: 'Superseded facts are not recalled. A saved conversation turn that quotes the replaced value, including a short echo such as "Noted, port 4400.", is left out of the injected context.',
      },
      {
        title: 'History is kept, not deleted',
        body: 'teresis history and memory_history show every version, and recall with as_of answers what was believed at a given time.',
      },
    ],
    evidence: {
      title: 'What the repository measures',
      rows: [
        {label: 'Corrections, main set', value: '29/30'},
        {label: 'Corrections, holdout 1', value: '17/20'},
        {label: 'Corrections, holdout 2 (written before results)', value: '13/17'},
        {label: 'Integrity: current value shown first, Teresis', value: '6/6'},
        {label: 'Integrity: current value shown first, holographic / mem0 infer=False', value: '3/6 · 3/6'},
        {label: 'Integrity: stale conversation excerpt injected, Teresis / mem0', value: '0/3 · 3/3'},
      ],
      note: 'bench/corrections.py and bench/integrity.py, scored on exact strings with no LLM judge. Integrity reruns are byte-identical. These are the repository author\'s own scenarios.',
      source: {label: 'Correction tests and results', href: `${BENCHMARKS}#corrections`},
    },
    limits: [
      'A plain restatement with no cue and no key ("Atlas uses Postgres", later "Atlas uses SQLite") keeps both facts, because the first may still be true. Recency ranks the newer one first. Use keys for facts that change.',
      'Teresis cannot correct a fact the agent never saves. In Claude Code and Codex, writes happen when the agent calls the memory tools.',
      'Misses in the corrections sets are changes stated with no cue. No look-alike fact about a different subject was merged in any set.',
    ],
    related: [
      {label: 'Make Claude Code and Codex remember the same facts', href: 'claude-code-codex-shared-memory'},
      {label: 'Agent memory with no LLM call on write', href: 'memory-without-llm'},
      {label: 'How the integrity benchmark works', href: `${BENCHMARKS}#integrity-does-memory-stay-honest`},
    ],
  },
  {
    slug: 'memory-without-llm',
    title: 'Agent memory with no LLM call on write, no GPU, no API key',
    description:
      'Teresis writes agent memory with deterministic rules and zero LLM calls, and recalls with BM25 and typo-tolerant search over one local SQLite file: no GPU, model or API key needed.',
    question: 'Is there agent memory with no LLM call on write, no GPU and no API key?',
    answer: [
      'Yes. Teresis saves and searches memory right on your laptop CPU using one local file — no GPU, no model download, and no API key needed.',
      'If you later want semantic search for paraphrased questions, you can point `TERESIS_EMBED` at Ollama or any OpenAI-compatible server anytime.',
    ],
    command: {
      label: 'Save a fact with no model, no key and no install',
      code: `${UVX} remember "Atlas uses PostgreSQL 16" -s project/atlas --key atlas.database`,
      note: 'Needs uv and Python 3.10 or later. Teresis has no required Python dependencies; it uses the standard library and SQLite FTS5.',
    },
    how: [
      {
        title: 'Rules on write',
        body: 'Exact and near duplicates reinforce the existing memory, keyed writes supersede, and rules catch explicit preferences, corrections and decisions. Secrets such as API keys and tokens are redacted before storage.',
      },
      {
        title: 'Three channels on read',
        body: 'BM25 over a Porter-stemmed FTS5 index, trigram matching for typos, and, only when configured, cosine similarity over embeddings. Scores are combined, then recency, importance and pinning act as tie-breakers.',
      },
      {
        title: 'The agent decides what to save',
        body: 'There is no extraction or summarization step. The agent saves what matters through the memory tools; that keeps writes exact and repeatable.',
      },
    ],
    evidence: {
      title: 'What the repository measures',
      rows: [
        {label: 'Model calls per write, Teresis no model', value: '0'},
        {label: 'Model calls per write, mem0 2.2.1 infer=False (embedding)', value: '1.005'},
        {label: '200-fact run: write LLM calls, Teresis / mem0 infer=True', value: '0 · 88'},
        {label: '200-fact run: ingest time, Teresis no model / mem0 infer=True', value: '23 s · 321 s'},
        {label: 'LoCoMo retrieval top-5 recall, Teresis no model', value: '0.693'},
        {label: 'LoCoMo retrieval recall_any@5, mem0 OSS hybrid infer=False', value: '0.564'},
      ],
      note: 'In the 200-fact run, mem0 with infer=True matched Teresis on clean accuracy; the difference is the write cost. One run with one answer model. LoCoMo retrieval uses bench/results/fair-eval.json (1,536 questions).',
      source: {label: 'Benchmark methods and results', href: `${BENCHMARKS}#benchmarks-at-a-glance`},
    },
    limits: [
      'Without embeddings, paraphrased questions are harder. On LongMemEval_s recall_all@10, no-model Teresis scored 0.89 and 0.95 with the all-minilm embedding model.',
      'No LLM means no automatic summarization or extraction. If the agent never saves a fact, Teresis does not invent one.',
      'A hosted embedding endpoint, if you choose one, sends text off the machine; credential-shaped text is redacted first on a best-effort basis. Writes still succeed if the embedder is down.',
    ],
    related: [
      {label: 'Make Claude Code and Codex remember the same facts', href: 'claude-code-codex-shared-memory'},
      {label: 'Stop an agent using a fact you already changed', href: 'stop-stale-facts'},
      {label: 'Teresis compared with Mem0, Zep, Letta and others', href: 'compare'},
    ],
  },
];
