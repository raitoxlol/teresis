import {useEffect, useState} from 'react';

const BASE = import.meta.env.BASE_URL;
const GITHUB = 'https://github.com/raitoxlol/teresis';
const RESULTS = `${GITHUB}/tree/main/bench/results`;
const LONGMEMEVAL = `${GITHUB}#head-to-head-longmemeval`;
const BORROWED = `${GITHUB}#what-it-borrows-from-other-memory-providers`;

const facts = [
  {
    title: 'One local file, zero setup',
    body: 'Everything lives in one file on your machine. No server to run, no account to create, and no API key required.',
  },
  {
    title: 'Always up to date',
    body: 'When a fact changes, Teresis replaces the old answer automatically and keeps the full timeline so you can always see what changed and when.',
  },
  {
    title: 'Core blocks, links, and graph built in',
    body: 'Named core memory blocks, memory:// links, 3-step token-saving recall, entity relations, and a local browser studio come ready out of the box.',
  },
  {
    title: 'Clean project separation',
    body: 'Scopes like user and project/atlas let every agent see your personal preferences and the current project without mixing unrelated repos.',
  },
  {
    title: 'Works with every agent you use',
    body: 'Native Hermes memory provider, MCP server for Claude Code, Codex, and Cursor, plus CLI, HTTP, and Python APIs — all sharing one store.',
  },
  {
    title: 'Private by default, sync when you want',
    body: 'Nothing leaves your computer unless you choose. Encrypted local sync lets you move memories between machines without a vendor account.',
  },
];

const matrix = [
  {
    question: 'Memory model',
    teresis: 'One local file with core blocks, history, links, and a browser studio',
    mem0: 'AI-extracted facts in OSS or managed cloud',
    zep: 'Temporal knowledge graph of entities and edges',
    letta: 'Always-in-prompt core blocks plus searchable archive',
  },
  {
    question: 'Saving memories',
    teresis: 'Instant local rules, zero AI calls on write, automatic updates and deduplication',
    mem0: 'Optional AI extraction on write (infer=True) or raw storage (infer=False)',
    zep: 'Entity and edge extraction into a graph',
    letta: '—',
  },
  {
    question: 'When facts change',
    teresis: 'Keys and corrections replace old values automatically while keeping full history',
    mem0: 'Reconciles updates in infer=True mode',
    zep: 'Validity intervals and fact invalidation',
    letta: '—',
  },
  {
    question: 'Project separation',
    teresis: 'Clean scope paths (user, project/atlas); projects never bleed into siblings',
    mem0: '—',
    zep: '—',
    letta: '—',
  },
  {
    question: 'Hosting and privacy',
    teresis: '100% local by default; optional encrypted sync bundles you control',
    mem0: 'Self-hosted OSS or managed cloud',
    zep: 'Self-hosted Graphiti or managed cloud',
    letta: '—',
  },
];

const choices = [
  {
    name: 'Choose Teresis when you want fast, accurate memory that stays on your machine',
    body: 'Teresis gives every agent one shared local file with core blocks, automatic updates, full history, entity links, and a browser studio — with zero API keys, zero cloud accounts, and zero AI calls on write.',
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
    name: 'Choose Honcho when you want LLM-driven user modeling across conversations',
    body: 'Honcho runs an AI deriver over chat history to build dialectic user profiles and cross-session conclusions. It needs Postgres, Redis, and an LLM deriver (or their hosted cloud). In bench/results/fair-eval.json, Honcho v3 with all-minilm scored 0.449 top-5 (422 ms) on LoCoMo, and no-model Teresis scored 0.693 (14 ms).',
  },
  {
    name: 'Choose Supermemory when you want managed cloud or an all-in-one LLM memory server',
    body: 'Supermemory offers both a hosted cloud platform and a closed-source self-hosted binary (Supermemory Local 0.0.9, 10k-document Lite license, local bge-base embeddings, ~1.2 GB RAM, requires an LLM endpoint such as Ollama or OpenAI). In our live local run with Ollama qwen2.5:3b, Supermemory Local passed 3/3 keyed updates, 1/3 natural updates, 3/3 deletes, 3/3 scope isolation, 0/4 abstention, and 0/3 stale turns (46–62 ms warm search). Teresis stays Apache 2.0 open source and needs zero LLM calls or server process.',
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
            <p className="compare-kicker">Open comparison</p>
            <h1 id="compare-title">How Teresis compares to Mem0, Zep, Letta and others</h1>
            <p className="compare-lead">Teresis brings together the best ideas from modern agent memory — core blocks, version history, clean scopes, entity links, and a local studio — in one fast local file with no cloud account needed.</p>
            <p className="compare-lead compare-lead--small">Every memory tool takes a different approach, and we respect what each one does well. Below is a fair, side-by-side comparison — including Mem0, Honcho, Supermemory, Zep, Letta, Basic Memory, and Holographic — backed by outside public retrieval tests and live integrity checks.</p>
          </div>
        </section>

        <section className="compare-section" id="facts" aria-labelledby="facts-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="facts-title">What Teresis gives you</h2>
              <p>The basics, in plain terms.</p>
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
              <p>“—” means we have not tested it in this repo yet. Everything else is verified here.</p>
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
              <h2 id="choose-title">Picking the right fit</h2>
              <p>Great tools make clear trade-offs. Here is when Teresis shines and when another approach fits well.</p>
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
              <h2 id="evidence-title">Real numbers you can re-run</h2>
              <p>Every score below comes from tracked scripts and result files in this repository.</p>
            </div>
            <div className="compare-evidence">
              <article className="compare-evidence-panel">
                <h3>Public retrieval + behavioral checks</h3>
                <p>On LoCoMo retrieval (1,536 questions, bench/results/fair-eval.json), no-model Teresis scored <strong>0.693</strong> top-5 (14 ms) vs Total Agent Memory (<strong>0.612</strong>), LanceDB (<strong>0.589</strong>), mem0 OSS hybrid (<strong>0.564</strong>), Holographic (<strong>0.562</strong>), Basic Memory (<strong>0.521</strong>), and Honcho v3 (<strong>0.449</strong>). On three official BEIR test splits (SciFact, NFCorpus, ArguAna), recorded in bench/results/beir-objective.json, zero-model Teresis averages <strong>52.62</strong> nDCG@10 — beating raw BM25 (<strong>48.72</strong>) and neural ChromaDB (<strong>48.73</strong>) — and hits <strong>55.10</strong> (#1 on SciFact at 72.28 and NFCorpus at 35.49) with local <code>all-minilm</code>.</p>
                <p>In our 3-seed behavioral suite (<code>bench/fair_eval.py</code>, sanity-gated, no summed score), every non-LLM rival passes keyed updates, deletes, and scope isolation — Teresis separates itself on natural updates (<strong>9/9</strong> vs 0/9), abstention (<strong>12/12</strong> vs 0–3/12), and stale turn filtering (<strong>9/9</strong> vs 0/9) at <strong>0 write model calls</strong>.</p>
                <a className="link" href={LONGMEMEVAL} target="_blank" rel="noopener noreferrer">See full benchmark details</a>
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
