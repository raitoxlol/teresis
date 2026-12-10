// Every number here comes from README.md and bench/results/*.json in this repo.
// Apache-2.0 open source: https://github.com/raitoxlol/teresis

export const FAQ = [
  {
    q: 'What is Teresis?',
    a: 'Teresis is local long-term memory for AI agents. It keeps facts, preferences, and decisions in one SQLite file on your machine that Hermes, Claude Code, Codex, and any MCP client can share. Writes make zero LLM calls, and a fact that changes keeps its history.',
  },
  {
    q: "Does Teresis replace Hermes's built-in memory?",
    a: "No. Hermes keeps its built-in memory and no file is moved. Teresis runs beside it as the memory provider, and follows what the built-in memory tool adds, replaces or removes.",
  },
  {
    q: 'Does Teresis save my Hermes conversations?',
    a: 'On a first install with `--activate`, yes: turns are saved to your local database. Add `--no-capture-turns` to keep that off. An install you already have keeps its setting.',
  },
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
    q: 'Is Teresis free and open source?',
    a: 'Yes, Apache 2.0 open source. Install with Homebrew (`brew install raitoxlol/tap/teresis`) or run directly with `uvx`.',
  },
  {
    q: "How do I install Teresis, and is it on PyPI?",
    a: "No, Teresis is not on PyPI. Install it with Homebrew (brew install raitoxlol/tap/teresis), or run it without installing: uvx --from git+https://github.com/raitoxlol/teresis teresis --help. Then run teresis setup.",
  },
  {
    q: "How is Teresis different from Mem0 or Zep?",
    a: "Teresis writes with no LLM call, runs on your machine, and has no hosted tier. Pick Mem0 when write-time LLM extraction is the point, and Zep or Graphiti when memory should be a temporal knowledge graph. On LoCoMo retrieval (1,536 questions, bench/results/fair-eval.json, retrieval only) Teresis with no model scored 0.693 recall_any@5, against 0.564 for mem0 OSS hybrid with infer=False. That measures retrieval, not answer accuracy.",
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

// The four shown on the home page; /questions has them all.
export const HOME_FAQ = [
  "Does Teresis replace Hermes's built-in memory?",
  'Does Teresis save my Hermes conversations?',
  'Does Teresis send my data anywhere?',
  'Do I need a GPU, API key, or extra model?',
];
