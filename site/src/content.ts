// The same answers appear in the visible FAQ and in the prerendered graph.
import {GUIDE, RELEASE} from './data';

export const WHAT_IS = {
  q: 'What is Teresis?',
  a: 'Teresis is an open-source memory provider for Hermes Agent. It stores facts and preferences locally. Existing SQLite databases stay in place. Hermes and Studio can also share a private C++ journal without SQLite. Claude Code, Codex and Cursor can use Teresis through its MCP server.',
};

// These four questions follow the install instructions on the homepage.
export const HOME_FAQ = [
  {
    q: "Does Teresis replace Hermes's built-in memory?",
    a: 'No. On a fresh install, CLI activation copies entries from `MEMORY.md` and `USER.md` and leaves the originals in place. It follows changes made with the built-in memory tool. Use `--no-import-existing` to skip the initial copy.',
  },
  {
    q: 'Does Teresis save my Hermes conversations?',
    a: 'On a fresh install, CLI activation saves future turns locally by default. Add `--no-capture-turns` to prevent or stop that capture. This leaves earlier records and Hermes’s own chat history alone.',
    link: {label: 'Set up Hermes without turn capture', href: 'hermes-agent-memory'},
  },
  {
    q: 'Does Teresis send my data anywhere?',
    a: 'Default storage and search run on your machine. If your agent uses a cloud model, it can send recalled facts to that model. A hosted embedding service receives the text you ask it to embed.',
  },
  {
    q: 'Do I need a GPU, API key, or extra model?',
    a: 'No. Teresis saves and searches facts on a laptop CPU with SQLite. It makes no LLM calls to save a fact. Optional embeddings can help when a question uses different words from the saved text.',
    link: {label: 'Run memory without a model', href: 'memory-without-llm'},
  },
  {
    q: 'Can Teresis run hybrid search fully offline?',
    a: 'Yes. Set `TERESIS_EMBED=fastembed` with BGE-small ONNX files staged on disk. Dense hits that miss the 50 ms deadline are dropped and the SQLite lexical results stand. In the paired production benchmark, calibration lifted LoCoMo10 top-five recall from 73.24% to 75.52%.',
    link: {label: 'See the calibrated hybrid benchmark', href: 'benchmarks#calibrated-hybrid'},
  },
];

export const FAQ: {q: string; a: string; link?: {label: string; href: string}}[] = [
  WHAT_IS,
  {
    q: 'How much does Teresis cost?',
    a: 'Teresis costs $0. The Apache 2.0 license covers the Hermes plugin, MCP server, CLI and Python library. There is no subscription or hosting fee. Your agent still uses model tokens, and optional hosted embeddings can cost extra.',
  },
  ...HOME_FAQ,
  {
    q: 'Which coding agents does Teresis work with?',
    a: 'Claude Code, Codex and Cursor can use the same local file over MCP. Run `teresis setup --only claude-code,codex,cursor`, then `teresis doctor --proof` and restart your clients. Hermes uses a separate provider and defaults to a profile-specific file.',
    link: {label: 'Test sharing between two clients', href: 'claude-code-codex-shared-memory'},
  },
  {
    q: 'Can several agents use it at the same time?',
    a: 'Yes. Multiple clients can read and write the same SQLite file. A search in `project/atlas` also checks its parents, including `global`. It skips sibling projects. Use separate files and permissions for clients that need strict isolation.',
  },
  {
    q: 'How do I install Teresis, and is it on PyPI?',
    a: `Teresis ${RELEASE.version.slice(1)} is on PyPI. Run \`pip install teresis\` in a Python virtual environment or \`uv tool install teresis\` for the CLI. Homebrew and the Hermes catalog can ship different versions.`,
    link: {label: 'Install the Python library and try a correction', href: `${GUIDE}#python`},
  },
  {
    q: 'How is Teresis different from Mem0 or Zep?',
    a: 'Teresis fits a local agent that saves specific facts and tracks changes by key. Consider Mem0 for model-based extraction from conversations or Zep for a hosted temporal knowledge graph.',
    link: {label: 'Compare memory tools and see the tests', href: 'compare'},
  },
  {
    q: 'How do I stop my agent using a fact I already changed?',
    a: 'Save the new value with the same key and scope. Normal recall returns the current value, and history retains the old one. Without a key, Teresis can miss a correction and keep both values active.',
    link: {label: 'Try a correction and inspect its history', href: 'stop-stale-facts'},
  },
  {
    q: 'Is there a hosted Teresis or cloud sync?',
    a: 'There is no hosted Teresis service. To share across machines, use `teresis sync` to exchange encrypted bundles through storage you control. You manage transfers and backups.',
    link: {label: 'How sync works', href: `${GUIDE}#sync-between-machines-teresis-sync`},
  },
];
