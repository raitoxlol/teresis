import {useEffect, useState} from 'react';

const BASE = import.meta.env.BASE_URL;
const GITHUB = 'https://github.com/raitoxlol/teresis';
const RESULTS = `${GITHUB}/tree/main/bench/results`;
const LONGMEMEVAL = `${GITHUB}#head-to-head-longmemeval`;
const BORROWED = `${GITHUB}#what-it-borrows-from-other-memory-providers`;

const facts = [
  {
    title: 'One local SQLite file',
    body: "Facts, preferences, decisions and history live in one SQLite database on the operator's machine. There is no required server, account, dependency or cloud service.",
  },
  {
    title: 'Zero LLM calls on write',
    body: 'Writes are deterministic. Rules catch explicit preferences, corrections and decisions; embeddings are optional retrieval indexing, not a requirement for saving memory.',
  },
  {
    title: 'Current value plus history',
    body: 'Keyed facts supersede older values without deleting them. Recall returns the current value, while history and as_of queries expose the timeline.',
  },
  {
    title: 'Scope paths, not shared soup',
    body: 'Scopes are paths such as global, user and project/atlas. Recall reads the selected scope and its parents, never its siblings. Separate database files remain the hard isolation boundary.',
  },
  {
    title: 'Built for existing agents',
    body: 'The same store is available through a native Hermes memory provider, an MCP stdio server, a local HTTP API, a CLI and a Python API.',
  },
  {
    title: 'No managed cloud sync',
    body: "Teresis has no hosted sync service. Its optional sync command moves encrypted bundles under the operator's control; nothing synchronizes to a vendor account by default.",
  },
];

const matrix = [
  {
    question: 'Memory model',
    teresis: 'Inspectable rows in one local SQLite file',
    mem0: 'Memory extraction and reconciliation; OSS and a managed platform are both discussed in this repo',
    zep: 'Temporal knowledge graph with entity and edge extraction',
    letta: 'Always-in-context core memory versus searchable archive',
  },
  {
    question: 'Write path',
    teresis: 'Deterministic rules; zero write-time LLM calls; duplicates reinforce and keyed writes supersede',
    mem0: 'infer=True extracts structured memories with a model; infer=False stores raw messages',
    zep: 'Entity and edge extraction feed the graph',
    letta: 'Not evaluated in this repository',
  },
  {
    question: 'Changed facts',
    teresis: 'Keys make updatable slots; history and as_of preserve the timeline',
    mem0: 'Mem0 inspired write reconciliation; its history model is not independently evaluated here',
    zep: 'Validity intervals and fact invalidation are central to the design Teresis borrowed from',
    letta: 'The core/archive split is documented here; correction behavior is not evaluated',
  },
  {
    question: 'Project isolation',
    teresis: 'Scope paths: recall reads a scope and its parents, never siblings',
    mem0: 'Not evaluated in this repository',
    zep: 'Not evaluated in this repository',
    letta: 'Not evaluated in this repository',
  },
  {
    question: 'Operations',
    teresis: 'No hosted service or managed cloud sync; optional user-operated encrypted sync bundles',
    mem0: 'OSS can be embedded locally; the managed platform is outside the local-first boundary',
    zep: 'The managed service is outside the local-first boundary',
    letta: 'Not evaluated in this repository',
  },
];

const choices = [
  {
    name: 'Choose Teresis when memory must stay local, inspectable and deterministic',
    body: "Teresis fits when several agents share scoped memory, write-time model calls are unacceptable, or corrections need visible history. It is deliberately narrow: no hosted memory service, no vendor account, and no automatic LLM extraction in the write loop.",
  },
  {
    name: 'Choose Mem0 when write-time LLM extraction is the point',
    body: "Mem0's infer=True mode extracts structured memories with a model; infer=False stores raw messages. If you want a hosted platform or model-mediated extraction on writes, Mem0 is the closer fit. In this repo's 200-fact end-to-end run, mem0 OSS with infer=True matched Teresis's clean accuracy, at the cost of 88 write-time LLM calls and 321 seconds of ingest versus zero calls and 23 seconds for no-model Teresis. That was one run with one answer model.",
  },
  {
    name: 'Choose Zep or Graphiti when the memory itself should be a temporal knowledge graph',
    body: "The repo's design notes describe Graphiti as entity and edge extraction with a bi-temporal model, fact invalidation and hybrid retrieval. Teresis borrows the usefulness of validity intervals, but it is not a graph database or a hosted graph platform. Its typed relations are deterministic, local and tied back to evidence rows.",
  },
  {
    name: 'Choose Letta when an always-in-context core/archive split is the model you want',
    body: 'Teresis borrows that distinction as pinned/context() versus recall(). The repository has no same-harness Letta benchmark and no deployment comparison, so choose Letta for architectural fit rather than on evidence from this page.',
  },
];

// Local and MCP-first alternatives buyers are pointed to. Facts come from each project's own README or
// docs (linked below), read on 2026-12-06; "not stated" means the source does not say. Numbers come
// only from this repository's bench/results files.
const LOCAL_SOURCES = [
  {name: 'Basic Memory', href: 'https://github.com/basicmachines-co/basic-memory'},
  {name: 'MCP memory server', href: 'https://github.com/modelcontextprotocol/servers/tree/main/src/memory'},
  {name: 'Engram', href: 'https://github.com/HBarefoot/engram'},
  {name: 'Holographic', href: 'https://hermes-agent.nousresearch.com/docs/user-guide/features/memory-providers'},
  {name: 'Mnemosyne', href: 'https://github.com/mnemosyne-oss/mnemosyne'},
];

const localMatrix = [
  {
    question: 'Storage',
    teresis: 'One SQLite file (FTS5, optional vectors)',
    basic: 'Markdown files plus a local SQLite index; Postgres optional',
    official: 'One JSONL file holding a knowledge graph of entities, relations and observations',
    engram: 'One SQLite file with embeddings and an FTS5 index',
    holographic: 'Local SQLite fact store with FTS5 and trust scores',
    mnemosyne: 'One SQLite file with sqlite-vec and FTS5',
  },
  {
    question: 'Write path',
    teresis: 'Deterministic rules; zero LLM calls on write',
    basic: 'The connected agent writes and edits notes through MCP tools',
    official: 'Direct tool calls that add entities, relations and observations',
    engram: 'Rule-based extraction with no LLM calls by default; an optional local LLM is off by default',
    holographic: 'Tool calls; optional auto-extract at session end, off by default',
    mnemosyne: 'Direct writes; optional LLM fact extraction per write',
  },
  {
    question: 'Retrieval',
    teresis: 'BM25 + trigram typo matching; embeddings optional',
    basic: 'Full-text plus vector (FastEmbed); follows wiki links',
    official: 'search_nodes over names, types and observations; no vectors stated',
    engram: 'Hybrid semantic (all-MiniLM-L6-v2) + FTS5',
    holographic: 'FTS5 keyword search plus HRR probe and reason queries',
    mnemosyne: 'Weighted vector + FTS5 + importance; temporal triple queries',
  },
  {
    question: 'Changed facts',
    teresis: 'Keys and cue-based corrections supersede; history and as_of kept',
    basic: 'Edit the note; local history is up to you (the paid cloud has restore)',
    official: 'Delete and re-add observations; no version history stated',
    engram: 'Contradictions are flagged for keep-one, keep-both or dismiss; history not stated',
    holographic: 'Contradiction detection; history not stated in the Hermes docs',
    mnemosyne: 'Version chains on triples; conflict resolution is off by default',
  },
  {
    question: 'Projects',
    teresis: 'Scope paths: a scope and its parents, never siblings',
    basic: 'Projects',
    official: 'None; one graph per file',
    engram: 'Namespaces',
    holographic: 'Not stated (one store per Hermes home)',
    mnemosyne: 'Memory banks',
  },
  {
    question: 'Runtime and licence',
    teresis: 'Python 3.10+, no dependencies; Apache 2.0',
    basic: 'Python 3.12+; AGPL-3.0',
    official: 'Node.js; Apache 2.0 for new contributions, MIT for older ones',
    engram: 'Node.js 20+ (npm); MIT',
    holographic: 'Hermes plugin, maintained outside Hermes',
    mnemosyne: 'Python 3.10+; MIT',
  },
  {
    question: 'Measured in this repo',
    teresis: 'LoCoMo retrieval recall_any@5 0.684 with no model',
    basic: 'Index-only adapter: 0.521 LoCoMo recall_any@5; the note workflow was not exercised',
    official: 'Not evaluated',
    engram: 'Not evaluated (the engram-search rows in the benchmarks are a different Python project)',
    holographic: '0.562 LoCoMo recall_any@5; 0/20 changed values in the 200-fact run',
    mnemosyne: 'Not evaluated',
  },
];

const localChoices = [
  {
    name: 'Choose Basic Memory when you want notes you can read and edit',
    body: 'Basic Memory keeps knowledge as Markdown files that you, Obsidian and the agent all edit, with links between notes. That suits long-form notes and documentation better than short facts. Teresis stores short facts as rows, with keys and history, and is not a note editor. Basic Memory is AGPL-3.0; Teresis is Apache 2.0.',
  },
  {
    name: 'Choose the official MCP memory server for the smallest possible start',
    body: 'It is the reference server from the MCP project: one npx command, one JSONL file, and an explicit graph of entities and relations. If a handful of facts and a Node.js runtime are all you need, it is the shortest path. Its README warns that cost grows with file size, and it has no scopes or version history; Teresis adds those.',
  },
  {
    name: 'Choose Engram when you want an npm install with embeddings on by default',
    body: 'Engram is a Node.js package with a local embedding model, rule-based writes with no LLM by default, an MCP server and a REST API in one process. Teresis is Python, keeps embeddings optional, and adds keyed supersession with history. Neither has been benchmarked against the other here.',
  },
  {
    name: 'Choose Holographic when you want trust scores and HRR queries in Hermes',
    body: 'Holographic rates facts helpful or unhelpful to train trust scores, and answers compositional probe and reason queries with holographic reduced representations. Teresis borrowed its feedback and conflict tools. In this repo, Holographic kept old values in the 200-fact run (0 of 20 changed values) and showed the current value first in 3 of 6 integrity cases, against 6 of 6 for Teresis.',
  },
  {
    name: 'Choose Mnemosyne when you want vector-first recall and a temporal triple store',
    body: 'Mnemosyne weights vector similarity first, then FTS5 rank and importance, keeps temporal triples with as_of queries, and can extract facts with an LLM on write. Per its README, remote embeddings send memory text to the configured endpoint. Teresis is lexical first, needs no embedding service, and makes no model call on write. Mnemosyne is not benchmarked here.',
  },
];

export function ComparePage() {
  const [menuOpen, setMenuOpen] = useState(false);

  useEffect(() => {
    if (!menuOpen) return;
    const closeOnEscape = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') setMenuOpen(false);
    };
    document.addEventListener('keydown', closeOnEscape);
    return () => document.removeEventListener('keydown', closeOnEscape);
  }, [menuOpen]);

  return (
    <>
      <a className="skip-link" href="#compare-main">Skip to content</a>
      <header className={`nav nav--centre compare-nav${menuOpen ? ' is-open' : ''}`}>
        <div className="wrap nav__bar">
          <a className="brand-lockup" href={BASE} aria-label="Teresis home">
            <img src={`${BASE}logos/teresis-lockup-white.svg`} alt="Teresis" />
          </a>
          <nav className="nav__links" id="compare-navigation" aria-label="Comparison sections">
            <div className="nav__item"><a className="nav__link" href="#facts" onClick={() => setMenuOpen(false)}>Facts</a></div>
            <div className="nav__item"><a className="nav__link" href="#matrix" onClick={() => setMenuOpen(false)}>Matrix</a></div>
            <div className="nav__item"><a className="nav__link" href="#local" onClick={() => setMenuOpen(false)}>Local and MCP</a></div>
            <div className="nav__item"><a className="nav__link" href="#choose" onClick={() => setMenuOpen(false)}>When to choose</a></div>
            <div className="nav__item"><a className="nav__link" href="#evidence" onClick={() => setMenuOpen(false)}>Evidence</a></div>
            <div className="nav__item"><a className="nav__link" href={GITHUB} target="_blank" rel="noopener noreferrer" onClick={() => setMenuOpen(false)}>GitHub</a></div>
          </nav>
          <div className="nav__actions"><a className="btn btn--primary" href={`${BASE}#install`} onClick={() => setMenuOpen(false)}>Install Teresis</a></div>
          <button className="nav__toggle btn btn--secondary" type="button" aria-expanded={menuOpen} aria-controls="compare-navigation" aria-label={menuOpen ? 'Close menu' : 'Open menu'} onClick={() => setMenuOpen((open) => !open)}><span aria-hidden="true">{menuOpen ? 'Close' : 'Menu'}</span></button>
        </div>
      </header>
      <main className="compare-main" id="compare-main">
        <section className="compare-hero" aria-labelledby="compare-title">
          <div className="wrap">
            <p className="compare-kicker">Honest comparison</p>
            <h1 id="compare-title">Teresis vs Mem0, Zep, Letta and others</h1>
            <p className="compare-lead">Teresis is the local, deterministic choice: one SQLite file, zero LLM calls on write, keyed history and strict scope paths. It is not a hosted memory service, a graph platform or a write-time extraction pipeline.</p>
            <p className="compare-lead compare-lead--small">Mem0, Zep/Graphiti and Letta are not versions of the same product with different polish. They optimize for different memory models. Pick them when model extraction, a temporal knowledge graph, or always-in-context core memory is the requirement. Further down: Basic Memory, the official MCP memory server, Engram, and the Hermes Holographic and Mnemosyne providers.</p>
          </div>
        </section>

        <section className="compare-section" id="facts" aria-labelledby="facts-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="facts-title">What Teresis is</h2>
              <p>Concrete properties, not a leaderboard.</p>
            </div>
            <div className="compare-facts">
              {facts.map((fact) => (
                <article className="compare-card" key={fact.title}>
                  <h3>{fact.title}</h3>
                  <p>{fact.body}</p>
                </article>
              ))}
            </div>
          </div>
        </section>

        <section className="compare-section compare-section--alt" id="matrix" aria-labelledby="matrix-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="matrix-title">The comparison matrix</h2>
              <p>Cells say “not evaluated” where this repository does not contain evidence, rather than filling gaps with marketing claims.</p>
            </div>
            <div className="compare-table-wrap">
              <table className="compare-table">
                <thead>
                  <tr><th scope="col">Question</th><th scope="col">Teresis</th><th scope="col">Mem0</th><th scope="col">Zep/Graphiti</th><th scope="col">Letta</th></tr>
                </thead>
                <tbody>
                  {matrix.map((row) => (
                    <tr key={row.question}>
                      <th scope="row">{row.question}</th>
                      <td>{row.teresis}</td>
                      <td>{row.mem0}</td>
                      <td>{row.zep}</td>
                      <td>{row.letta}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </section>

        <section className="compare-section" id="local" aria-labelledby="local-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="local-title">Local and MCP-first alternatives</h2>
              <p>Smaller tools that also run on your machine. Facts come from each project's own README or docs; “not stated” means the source does not say.</p>
            </div>
            <div className="compare-table-wrap">
              <table className="compare-table compare-table--wide">
                <thead>
                  <tr><th scope="col">Question</th><th scope="col">Teresis</th><th scope="col">Basic Memory</th><th scope="col">Official MCP memory server</th><th scope="col">Engram</th><th scope="col">Holographic (Hermes)</th><th scope="col">Mnemosyne (Hermes)</th></tr>
                </thead>
                <tbody>
                  {localMatrix.map((row) => (
                    <tr key={row.question}>
                      <th scope="row">{row.question}</th>
                      <td>{row.teresis}</td>
                      <td>{row.basic}</td>
                      <td>{row.official}</td>
                      <td>{row.engram}</td>
                      <td>{row.holographic}</td>
                      <td>{row.mnemosyne}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="compare-choices compare-choices--local">
              {localChoices.map((choice) => (
                <article className="compare-choice" key={choice.name}>
                  <h3>{choice.name}</h3>
                  <p>{choice.body}</p>
                </article>
              ))}
            </div>
            <p className="compare-source-note">Sources, read on 2026-12-06: {LOCAL_SOURCES.map((source, index) => (
              <span key={source.name}>{index > 0 && ', '}<a href={source.href} target="_blank" rel="noopener noreferrer">{source.name}</a></span>
            ))}. Engram here is the npm package @hbarefoot/engram; the engram-search rows in this repository's benchmark tables are a different Python project.</p>
          </div>
        </section>

        <section className="compare-section compare-section--alt" id="choose" aria-labelledby="choose-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="choose-title">When another system fits better</h2>
              <p>Teresis is deliberately narrow. These are the trade-offs documented in the repository.</p>
            </div>
            <div className="compare-choices">
              {choices.map((choice) => (
                <article className="compare-choice" key={choice.name}>
                  <h3>{choice.name}</h3>
                  <p>{choice.body}</p>
                </article>
              ))}
            </div>
          </div>
        </section>

        <section className="compare-section" id="evidence" aria-labelledby="evidence-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="evidence-title">What the repository's own numbers say</h2>
              <p>Retrieval and end-to-end tests measure different things. Neither row is a blanket win.</p>
            </div>
            <div className="compare-evidence">
              <article className="compare-evidence-panel">
                <h3>Like-for-like retrieval</h3>
                <p>On LoCoMo retrieval (1,536 questions, every system run in this repository's harness, no LLM calls), Teresis with no model scored <strong>0.684 recall_any@5</strong>. Mem0 OSS hybrid scored <strong>0.564</strong> and mem0 OSS vector-only <strong>0.449</strong>, both with infer=False.</p>
                <p>In the repository's 100-question LongMemEval_s retrieval test, Teresis with no embedding model scored <strong>0.98 recall_any@5</strong>. Mem0 OSS vector-only scored <strong>0.98</strong>, and mem0 OSS hybrid scored <strong>0.97</strong>. Teresis is therefore within 0.01 of mem0 OSS at recall_any@5 on the same test file.</p>
                <p>The stricter metrics are less flattering and matter: no-model Teresis scored <strong>0.89 recall_all@10</strong> and <strong>0.888 NDCG@10</strong>, while mem0 OSS vector-only scored <strong>0.96</strong> and <strong>0.903</strong>, and mem0 OSS hybrid scored <strong>0.93</strong> and <strong>0.932</strong>. The test was retrieval-only, used no LLM calls, and mem0 ran with infer=False.</p>
                <a className="link" href={LONGMEMEVAL} target="_blank" rel="noopener noreferrer">Read the full benchmark caveats</a>
              </article>
              <article className="compare-evidence-panel">
                <h3>LoCoMo answer accuracy, carefully</h3>
                <p>Teresis, no model scored <strong>71.36</strong> in one run of the mem0 paper's LoCoMo answer-accuracy method, against <strong>66.88</strong> for Mem0 (vs Mem0 paper, 2025; Mem0 now self-reports <strong>92.5</strong>). The 66.88 is quoted from the paper and was not re-run here; Zep's <strong>65.99</strong> comes from the same paper. The 92.5 is Mem0's own figure from its own harness with an answer model it does not state. None of these is a like-for-like ranking; the retrieval test on the left is.</p>
                <a className="link" href={RESULTS} target="_blank" rel="noopener noreferrer">Inspect the result files</a>
              </article>
            </div>
            <div className="compare-distinctions">
              <article>
                <h3>Local does not mean isolated forever</h3>
                <p>Teresis is local by default. Optional embeddings can come from Ollama or any OpenAI-compatible server chosen by the operator. A hosted embedding endpoint can send redacted-best-effort text off the machine; writes still succeed if the embedder is down.</p>
              </article>
              <article>
                <h3>No graph database does not mean no links</h3>
                <p>Teresis has deterministic entity links and typed relations, extracted without an LLM. It is not a Zep-style temporal knowledge graph, and it does not try to be one.</p>
              </article>
              <article>
                <h3>No managed sync does not mean no sync</h3>
                <p>Teresis has encrypted, user-operated sync bundles and merge commands. It has no managed cloud sync service.</p>
              </article>
              <article>
                <h3>Shared with Everett</h3>
                <p>Everett, the coordination layer for coding-agent sessions, is built to save every fact learned with everett learn to the Teresis memory.db. Everett 2.6.0 writes only the older schema 1, so with Teresis v0.4.0 or later it currently skips that copy with a warning.</p>
                <a className="link" href={`${BASE}#everett`}>Everett + Teresis</a>
              </article>
            </div>
            <p className="compare-source-note">Sources inside this repository: <a href={BORROWED} target="_blank" rel="noopener noreferrer">borrowed design ideas</a>, <a href={LONGMEMEVAL} target="_blank" rel="noopener noreferrer">benchmark methodology</a>, and <a href={RESULTS} target="_blank" rel="noopener noreferrer">result files</a>.</p>
          </div>
        </section>
      </main>
      <footer className="compare-footer">
        <div className="wrap">
          <a className="brand-lockup brand-lockup--footer" href={BASE} aria-label="Teresis home">
            <img src={`${BASE}logos/teresis-lockup-white.svg`} alt="Teresis" />
          </a>
          <p>Apache 2.0 · One SQLite file · τήρησις, faithful keeping.</p>
          <div className="compare-footer-links">
            <a href={BASE}>Product overview</a>
            <a href={`${BASE}#benchmarks`}>Benchmarks</a>
            <a href={GITHUB} target="_blank" rel="noopener noreferrer">GitHub</a>
          </div>
        </div>
      </footer>
    </>
  );
}
