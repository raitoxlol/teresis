// Only this small index is needed in the browser. The full guides render on the server.
export const GUIDES = {
  hermes: {slug: 'hermes-agent-memory', label: 'Hermes Agent memory'},
  shared: {slug: 'claude-code-codex-shared-memory', label: 'Shared memory over MCP'},
  alternative: {slug: 'claude-mem-alternative', label: 'claude-mem alternative'},
  corrections: {slug: 'stop-stale-facts', label: 'Correct a saved fact'},
  local: {slug: 'memory-without-llm', label: 'Memory without an LLM'},
  projects: {slug: 'separate-client-projects', label: 'Separate client projects'},
  sync: {slug: 'sync-agent-memory-between-computers', label: 'Sync between computers'},
};
