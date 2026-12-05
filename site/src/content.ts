// Every claim here comes from README.md in this repo. Apache-2.0: https://github.com/raitoxlol/teresis

export type WriteStep = {title: string; body: string; out: string; tone: 'write' | 'muted' | 'read'};

// What one memory_remember call does, in order. `out` is real CLI output from data.ts DEMO_STEPS
// (or, for the correction, the message format the site already published).
export const WRITE_PATH: WriteStep[] = [
  {
    title: 'Secrets are redacted',
    body: 'Pattern rules strip API keys, Bearer and JWT tokens, private keys and inline passwords before anything is stored or embedded.',
    out: 'memory content contained openai_key; stored redacted',
    tone: 'muted',
  },
  {
    title: 'Repeats reinforce',
    body: 'Exact duplicates after normalization, and near duplicates at Jaccard 0.9 or more, strengthen the row that exists. No new row.',
    out: 'duplicate 1e02937788b74b12',
    tone: 'muted',
  },
  {
    title: 'A key supersedes',
    body: 'A key makes a memory an updatable slot. The new value wins; history and as_of keep the old one.',
    out: 'superseded 1e02937788b74b12 (replaced 992df7e44c554cc9)',
    tone: 'write',
  },
  {
    title: 'Corrections land without a key',
    body: '"Actually, the port is 6600", "no, use emacs" and negations replace the old value, and the agent is told what changed.',
    out: 'updated port 4400 → 6600',
    tone: 'write',
  },
  {
    title: 'Indexed for recall',
    body: 'BM25 over a Porter-stemmed FTS5 index, plus trigrams for typos. Embeddings from Ollama or any OpenAI-compatible server are optional.',
    out: '0 LLM calls on write',
    tone: 'read',
  },
];

export const FAQ = [
  {
    q: 'Does Teresis send anything off my machine?',
    a: 'No. Teresis stores everything in one local SQLite file. Embeddings are optional; if you turn them on, they come from an Ollama or OpenAI-compatible server you choose.',
  },
  {
    q: 'Does it need an API key, a GPU or a model?',
    a: 'No. Without embeddings it runs on keyword and fuzzy search alone, in milliseconds on a laptop CPU. Embeddings add paraphrase matching.',
  },
  {
    q: 'Which agents does Teresis work with?',
    a: 'A native memory provider for Hermes Agent, and an MCP server for Claude Code, Codex and any other MCP client, plus a CLI, a local HTTP API and a Python API. All share one store.',
  },
  {
    q: 'Can several agents share one memory?',
    a: 'Yes. Scopes keep projects apart, and SQLite WAL lets several processes write at once. Subagents and crons can run read-only.',
  },
  {
    q: 'How do I install it, and how is it licensed?',
    a: 'Install from GitHub with pipx (pipx install git+https://github.com/raitoxlol/teresis.git). It is not on PyPI. The license is Apache 2.0.',
  },
];
