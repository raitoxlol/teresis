// Every claim here comes from README.md in this repo. Apache-2.0: https://github.com/raitoxlol/teresis

export type WriteStep = {title: string; body: string; out: string; tone: 'write' | 'muted' | 'read'};

// What one memory_remember call does, in order. `out` is real CLI output from data.ts DEMO_STEPS
// (or, for the correction, the message format the site already published).
export const WRITE_PATH: WriteStep[] = [
  {
    title: 'Secrets get blanked out',
    body: 'API keys, tokens, private keys and passwords are removed before anything is saved.',
    out: 'memory content contained openai_key; stored redacted',
    tone: 'muted',
  },
  {
    title: "Repeats don't pile up",
    body: 'Save the same thing again, or almost the same thing, and the existing memory just gets stronger. No copy.',
    out: 'duplicate 1e02937788b74b12',
    tone: 'muted',
  },
  {
    title: 'New values replace old ones',
    body: 'Give a memory a name, like user.editor. Save a new value under that name and it wins. The old one stays in the history.',
    out: 'superseded 1e02937788b74b12 (replaced 992df7e44c554cc9)',
    tone: 'write',
  },
  {
    title: 'Corrections just work',
    body: '"Actually, the port is 6600" or "no, use emacs" replaces the old value, even without a name, and the agent is told what changed.',
    out: 'updated port 4400 → 6600',
    tone: 'write',
  },
  {
    title: 'Ready to find',
    body: 'Keyword search that also catches typos. Want it to match different wording too? Add embeddings from Ollama or any OpenAI-compatible server. Optional.',
    out: '0 LLM calls on write',
    tone: 'read',
  },
];

export const FAQ = [
  {
    q: 'Does anything leave my computer?',
    a: 'No. Everything stays in one file on your computer. If you turn on the optional embeddings, they come from a server you pick, like Ollama.',
  },
  {
    q: 'Do I need an API key, a GPU or an AI model?',
    a: 'No. It works with plain keyword search and typo matching, and it is fast on a normal laptop. An embedding model is optional and helps it match different wording.',
  },
  {
    q: 'Which agents does it work with?',
    a: "Hermes (built in), plus Claude Code, Codex and anything else that speaks MCP. There's also a command line tool, a local web API and a Python library. They all share one memory.",
  },
  {
    q: 'Can several agents share one memory?',
    a: 'Yes. Folders (scopes) keep projects apart, and several agents can save at the same time. Helpers like subagents and scheduled jobs can be read-only.',
  },
  {
    q: 'How do I install it? What does it cost?',
    a: "Run pipx install git+https://github.com/raitoxlol/teresis.git. It's not on PyPI. It's free and open source under the Apache 2.0 license.",
  },
];
