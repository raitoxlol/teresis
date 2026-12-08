// Every number here comes from README.md and bench/results/*.json in this repo.
// Apache-2.0 open source: https://github.com/raitoxlol/teresis

export type BarRow = {label: string; value: number; display: string; note?: string; highlight?: boolean};

export const HERO = {
  line1: 'Your agents forget.',
  line2: 'Teresis remembers.',
  sub: 'One local memory file shared by Hermes, Claude Code, Codex, and Cursor. Fast, private, and ready out of the box.',
  proof: {teresis: '100/100', stock: '60/100'},
};

export const LIVE_TOTAL: BarRow[] = [
  {label: 'Hermes + Teresis', value: 100, display: '100/100', highlight: true},
  {label: 'Stock Hermes (built-in memory)', value: 60, display: '60/100'},
];

export const LIVE_BY_KIND = [
  {kind: 'Direct facts', asked: 40, teresis: 40, stock: 21},
  {kind: 'Paraphrased questions', asked: 20, teresis: 20, stock: 13},
  {kind: 'Preferences', asked: 10, teresis: 10, stock: 3},
  {kind: 'Changed values (newest wins)', asked: 20, teresis: 20, stock: 13},
  {kind: 'Never told (must say so)', asked: 10, teresis: 10, stock: 10},
];

export const LIVE_METHOD =
  'A real Hermes agent was told 200 facts across earlier sessions, then asked 100 questions in fresh sessions with nothing restated. Graded by string match, no AI judge.';

export const LOCOMO: BarRow[] = [
  {label: 'Teresis + all-minilm + reranker', value: 0.73, display: '0.730', note: '274 ms', highlight: true},
  {label: 'Teresis + all-minilm', value: 0.689, display: '0.689', note: '56 ms', highlight: true},
  {label: 'Teresis, no model', value: 0.703, display: '0.703', note: '16 ms', highlight: true},
  {label: 'total-agent-memory (no reranker)', value: 0.612, display: '0.612', note: '45 ms'},
  {label: 'SQLite FTS5 (BM25)', value: 0.606, display: '0.606', note: '0.5 ms'},
  {label: 'LanceDB hybrid', value: 0.589, display: '0.589', note: '19 ms'},
  {label: 'mem0 OSS hybrid (infer=False)', value: 0.564, display: '0.564', note: '221 ms'},
  {label: 'holographic (Hermes plugin)', value: 0.562, display: '0.562', note: '10 ms'},
  {label: 'bm25s (pure BM25)', value: 0.513, display: '0.513', note: '0.4 ms'},
  {label: 'engram-search (no reranker)', value: 0.484, display: '0.484', note: '71 ms'},
  {label: 'Honcho v3 (all-minilm)', value: 0.449, display: '0.449', note: '422 ms'},
  {label: 'ChromaDB', value: 0.448, display: '0.448', note: '11 ms'},
  {label: 'Naive LIKE, newest first', value: 0.025, display: '0.025', note: '0.8 ms'},
];

export const LONGMEMEVAL: BarRow[] = [
  {label: 'Teresis + all-minilm + reranker', value: 0.949, display: '0.949', note: '2.8 s', highlight: true},
  {label: 'Teresis + all-minilm', value: 0.944, display: '0.944', note: '51 ms', highlight: true},
  {label: 'mem0 OSS hybrid (infer=False)', value: 0.932, display: '0.932', note: '714 ms'},
  {label: 'LanceDB hybrid', value: 0.930, display: '0.930', note: '23 ms'},
  {label: 'engram-search (no reranker)', value: 0.905, display: '0.905', note: '120 ms'},
  {label: 'ChromaDB', value: 0.904, display: '0.904', note: '27 ms'},
  {label: 'total-agent-memory (no reranker)', value: 0.900, display: '0.900', note: '108 ms'},
  {label: 'Teresis, no model', value: 0.888, display: '0.888', note: '19 ms', highlight: true},
  {label: 'SQLite FTS5 (BM25)', value: 0.881, display: '0.881', note: '0.5 ms'},
  {label: 'holographic (Hermes plugin)', value: 0.859, display: '0.859', note: '23 ms'},
  {label: 'bm25s (pure BM25)', value: 0.852, display: '0.852', note: '0.6 ms'},
  {label: 'Naive LIKE, newest first', value: 0.195, display: '0.195', note: '6 ms'},
];

export type Step = {title: string; body: string; demo: 'remember' | 'supersede' | 'scopes' | 'channels' | 'local'};

// The five petals, in assembly order: centre, middle pair, outer pair.
export const STEPS: Step[] = [
  {
    title: 'One file, every agent.',
    body: 'Facts, preferences, and decisions live in one local file on your machine. Claude Code, Codex, Hermes, and Cursor all share it with no server or account to set up.',
    demo: 'remember',
  },
  {
    title: 'Updates replace old facts.',
    body: 'When a port, preference, or schedule changes, Teresis swaps in the latest answer automatically and keeps the old version in history so agents never repeat stale info.',
    demo: 'supersede',
  },
  {
    title: 'Projects stay cleanly separate.',
    body: 'Organize memory by scope (user, project/atlas). Each agent sees your personal preferences and the current project, never unrelated repos.',
    demo: 'scopes',
  },
  {
    title: 'Finds what you meant, fast.',
    body: 'Smart built-in search handles word endings and typos in milliseconds with no model required. Add local embeddings anytime for deeper semantic matching.',
    demo: 'channels',
  },
  {
    title: 'Clear, inspectable, and yours.',
    body: 'Named core blocks, memory:// links, timeline history, entity graph, and a local browser studio let you see and edit everything your agents know.',
    demo: 'local',
  },
];

export const SNIPPETS = {
  Hermes: `brew install raitoxlol/tap/teresis
teresis hermes install && hermes config set memory.provider teresis`,
  MCP: `brew install raitoxlol/tap/teresis
claude mcp add teresis -- teresis serve --scope project/atlas --scope user`,
  HTTP: `teresis http --port 7077 --scope global &
curl -s localhost:7077/tools/memory_recall \\
  -H "Authorization: Bearer $TERESIS_HTTP_TOKEN" -d '{"query":"deploy"}'`,
  Python: `from teresis import MemoryStore
m = MemoryStore()
m.remember("Editor is Neovim", scope="user", key="user.editor")
m.recall("which editor?", scope=["project/atlas", "user"])`,
} as const;

// One plain-language definition, shown under the hero and as the first FAQ answer, so both read the same
// when an answer engine lifts either one on its own.
export const WHAT_IS = {
  q: 'What is Teresis?',
  a: 'Teresis is local long-term memory for AI agents. It keeps facts, preferences, and decisions in one SQLite file on your machine that Hermes, Claude Code, Codex, Cursor, and any MCP client can share. Writes make zero LLM calls, and a fact that changes keeps its history.',
  install: 'brew install raitoxlol/tap/teresis',
} as const;

export const FAQ = [
  {q: WHAT_IS.q, a: WHAT_IS.a},
  {
    q: 'Does Teresis send my data anywhere?',
    a: 'No. Everything stays in one local file on your computer. Optional local embeddings work offline with Ollama, or you can point them at any server you choose.',
  },
  {
    q: 'Do I need a GPU, API key, or extra model?',
    a: 'No. Teresis works right after install on a normal laptop CPU with no API key or model download. Optional embeddings are there whenever you want them.',
  },
  {
    q: 'Which coding agents does Teresis work with?',
    a: 'Hermes Agent, Claude Code, Codex, Cursor, and any MCP client, plus HTTP, CLI, and Python APIs. One command (`teresis setup`) wires them all to the same memory.',
  },
  {
    q: 'Can several agents use it at the same time?',
    a: 'Yes. Multiple agents can read and write together safely, with scopes keeping projects separate and read-only mode available for background workers.',
  },
  {
    q: 'Is it free and open source?',
    a: 'Yes, Apache 2.0 open source. Install with Homebrew (`brew install raitoxlol/tap/teresis`) or run directly with `uvx`.',
  },
  {
    q: "How do I install Teresis, and is it on PyPI?",
    a: "No, Teresis is not on PyPI. Install it with Homebrew (brew install raitoxlol/tap/teresis), or run it without installing: uvx --from git+https://github.com/raitoxlol/teresis teresis --help. Then run teresis setup.",
  },
  {
    q: "How is Teresis different from Mem0 or Zep?",
    a: "Teresis writes with no LLM call, runs on your machine, and has no hosted tier. Pick Mem0 when write-time LLM extraction is the point, and Zep or Graphiti when memory should be a temporal knowledge graph. On LoCoMo retrieval (1,536 questions, same harness, retrieval only) Teresis with no model scored 0.703 recall_any@5 in v0.6.1, against 0.564 for mem0 OSS hybrid with infer=False. That measures retrieval, not answer accuracy.",
  },
  {
    q: "How do I stop my agent using a fact I already changed?",
    a: "Give a fact that changes a stable key, or state the change with a cue such as actually. The new value supersedes the old one, recall returns only the current one, and history keeps the old one.",
  },
  {
    q: "Is there a hosted Teresis or cloud sync?",
    a: "No. There is no hosted Teresis service and no managed cloud sync. Memory stays in one SQLite file on your machine, by default at ~/.local/share/teresis/memory.db.",
  },
];
