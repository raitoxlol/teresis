import type React from 'react';
import {Arrow, BASE, GITHUB, SiteFooter, SiteNav, type NavLink} from './components/Chrome';

const RESULTS = `${GITHUB}/tree/main/bench/results`;
const LONGMEMEVAL = `${GITHUB}#head-to-head-longmemeval`;
const BORROWED = `${GITHUB}#what-it-borrows-from-other-memory-providers`;
const BASIC_MEMORY_NOTES = `${GITHUB}/blob/main/docs/minimal-hermes-candidate.md`;

const facts = [
  {
    title: 'One file on your computer',
    body: 'Facts, preferences, decisions and their history live in one SQLite file on your machine. No server, account, extra software or cloud needed.',
  },
  {
    title: 'Saving never calls an AI',
    body: 'Plain rules decide what gets saved, so the same input always gives the same result. They catch preferences, corrections and decisions. Embeddings only help search, and they are optional.',
  },
  {
    title: 'The latest value, plus its history',
    body: 'A new value under the same name replaces the old one without deleting it. Look-ups give the latest value; history and as_of show what it used to be.',
  },
  {
    title: 'Folders, not one big pile',
    body: "Memories go in folders like global, user and project/atlas. An agent reads its own folder and the ones above it, never a neighbour's. For a hard wall between projects, use separate files.",
  },
  {
    title: 'Works with the agents you have',
    body: 'The same memory is reachable from Hermes (built in), an MCP server, a local web API, a command line tool and a Python library.',
  },
  {
    title: 'No managed cloud sync',
    body: 'Teresis has no hosted sync service. An optional sync command moves encrypted bundles that you control. Nothing goes to a company account by default.',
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
    name: 'Pick Teresis if memory must stay on your computer, readable and predictable',
    body: "It fits when several agents share memory split into folders, when you don't want an AI call on every save, or when you need to see how facts changed. It does one thing: no hosted service, no account, and no AI pulling facts out when you save.",
  },
  {
    name: 'Pick Mem0 if you want an AI to pull facts out as you save',
    body: "Mem0's infer=True mode extracts structured memories with a model; infer=False stores raw messages. If you want a hosted platform or model-mediated extraction on writes, Mem0 is the closer fit. In this repo's 200-fact end-to-end run, mem0 OSS with infer=True matched Teresis's clean accuracy, at the cost of 88 write-time LLM calls and 321 seconds of ingest versus zero calls and 23 seconds for no-model Teresis. That was one run with one answer model.",
  },
  {
    name: 'Pick Zep or Graphiti if memory should be a knowledge graph that tracks time',
    body: "The repo's design notes describe Graphiti as entity and edge extraction with a bi-temporal model, fact invalidation and hybrid retrieval. Teresis borrows the usefulness of validity intervals, but it is not a graph database or a hosted graph platform. Its typed relations are deterministic, local and tied back to evidence rows.",
  },
  {
    name: 'Pick Letta if you want core memory always in the prompt, with an archive behind it',
    body: 'Teresis borrows that distinction as pinned/context() versus recall(). The repository has no same-harness Letta benchmark and no deployment comparison, so choose Letta for architectural fit rather than on evidence from this page.',
  },
];

const NAV: NavLink[] = [
  {href: '#facts', label: 'Facts'},
  {href: '#matrix', label: 'Matrix'},
  {href: '#choose', label: 'When to choose'},
  {href: '#evidence', label: 'Evidence'},
  {href: BASE, label: 'Product'},
  {href: GITHUB, label: 'GitHub', external: true},
];

const NOT_EVALUATED = 'Not evaluated in this repository';

export function ComparePage() {
  return (
    <>
      <a className="skip-link" href="#compare-main">Skip to content</a>
      <SiteNav home={BASE} links={NAV} />
      <main id="compare-main">
        <section className="cmp-hero" aria-labelledby="compare-title">
          <div className="wrap">
            <h1 id="compare-title" className="enter">Teresis vs <span>Mem0, Zep and Letta</span></h1>
            <p className="lead enter" style={{'--d': '.1s'} as React.CSSProperties}>Teresis keeps memory on your computer, in one file, and never calls an AI to save. It keeps the history of every change and keeps projects apart. It is not a hosted service, a graph database, or a tool that runs an AI over everything you save.</p>
            <p className="lead enter" style={{'--d': '.16s'} as React.CSSProperties}>Mem0, Zep/Graphiti and Letta are built for different jobs. Pick one of them if you want an AI to pull facts out of chats, a knowledge graph that tracks time, or core memory that always sits in the prompt.</p>
          </div>
        </section>

        <section className="section" id="facts" aria-labelledby="facts-title">
          <div className="wrap">
            <div className="section-head">
              <h2 id="facts-title">What Teresis is</h2>
              <p className="lead">Plain facts, not a leaderboard.</p>
            </div>
            <dl className="cmp-facts">
              {facts.map((fact) => (
                <div className="cmp-fact" key={fact.title}>
                  <dt>{fact.title}</dt>
                  <dd>{fact.body}</dd>
                </div>
              ))}
            </dl>
          </div>
        </section>

        <section className="section section--plate" id="matrix" aria-labelledby="matrix-title">
          <div className="wrap">
            <div className="section-head">
              <h2 id="matrix-title">Side by side</h2>
              <p className="lead">Where this repo has no evidence, the cell says so instead of guessing.</p>
            </div>
            <div className="table-wrap">
              <table className="table cmp-table">
                <thead>
                  <tr><th scope="col">Question</th><th scope="col">Teresis</th><th scope="col">Mem0</th><th scope="col">Zep/Graphiti</th><th scope="col">Letta</th></tr>
                </thead>
                <tbody>
                  {matrix.map((row) => (
                    <tr key={row.question}>
                      <th scope="row">{row.question}</th>
                      {[row.teresis, row.mem0, row.zep, row.letta].map((cell, i) => (
                        <td key={i} className={cell === NOT_EVALUATED ? 'na' : undefined}>{cell}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </section>

        <section className="section" id="choose" aria-labelledby="choose-title">
          <div className="wrap">
            <div className="section-head">
              <h2 id="choose-title">When to pick something else</h2>
              <p className="lead">Teresis does one thing on purpose. Here is when another tool is the better fit.</p>
            </div>
            <div className="cmp-choices">
              {choices.map((choice) => (
                <article className="cmp-choice" key={choice.name}>
                  <h3>{choice.name}</h3>
                  <p>{choice.body}</p>
                </article>
              ))}
            </div>
          </div>
        </section>

        <section className="section" id="evidence" aria-labelledby="evidence-title">
          <div className="wrap">
            <div className="section-head">
              <h2 id="evidence-title">What the repository's own numbers say</h2>
              <p className="lead">Search tests and full answer tests measure different things. Neither one is a clean win.</p>
            </div>
            <div className="cmp-evidence">
              <article className="cmp-panel">
                <h3>LongMemEval_s retrieval</h3>
                <p>In the repository's 100-question LongMemEval_s retrieval test, Teresis with no embedding model scored <strong>0.98 recall_any@5</strong>. Mem0 OSS vector-only scored <strong>0.98</strong>, and mem0 OSS hybrid scored <strong>0.97</strong>. Teresis is therefore within 0.01 of mem0 OSS at recall_any@5 on the same test file.</p>
                <p>The stricter metrics are less flattering and matter: no-model Teresis scored <strong>0.89 recall_all@10</strong> and <strong>0.888 NDCG@10</strong>, while mem0 OSS vector-only scored <strong>0.96</strong> and <strong>0.903</strong>, and mem0 OSS hybrid scored <strong>0.93</strong> and <strong>0.932</strong>. The test was retrieval-only, used no LLM calls, and mem0 ran with infer=False.</p>
                <a className="link" href={LONGMEMEVAL} target="_blank" rel="noopener noreferrer">Read the full benchmark caveats <Arrow /></a>
              </article>
              <article className="cmp-panel">
                <h3>LoCoMo answer accuracy, carefully</h3>
                <p>Teresis, no model scored <strong>71.36</strong> in one run of the mem0 paper's LoCoMo answer-accuracy method. The often-compared Mem0 figure of <strong>66.88</strong> is quoted from the mem0 paper and was not re-run in this repository. Zep's <strong>65.99</strong> is also quoted from that paper. Newer self-reported provider figures use different models, judges or harnesses, so they are not a ranking.</p>
                <a className="link" href={RESULTS} target="_blank" rel="noopener noreferrer">Inspect the result files <Arrow /></a>
              </article>
            </div>
            <div className="cmp-notes">
              <article>
                <h3>Local does not mean isolated forever</h3>
                <p>Teresis is local by default. Optional embeddings can come from Ollama or any OpenAI-compatible server you choose. A hosted embedding endpoint can send redacted-best-effort text off the machine; writes still succeed if the embedder is down.</p>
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
                <h3>What about Basic Memory?</h3>
                <p>Repository notes describe Basic Memory as AGPL-3.0-or-later, built around Markdown notes with a searchable index and MCP note operations, and say it was not demonstrated as a native Hermes memory provider. Its index-only adapter scored <strong>0.5208 recall_any@5</strong> on LoCoMo retrieval; the complete note workflow was not what that adapter exercised.</p>
                <a className="link" href={BASIC_MEMORY_NOTES} target="_blank" rel="noopener noreferrer">Read the repository notes <Arrow /></a>
              </article>
            </div>
            <p className="cmp-source">Sources inside this repository: <a href={BORROWED} target="_blank" rel="noopener noreferrer">borrowed design ideas</a>, <a href={LONGMEMEVAL} target="_blank" rel="noopener noreferrer">benchmark methodology</a>, and <a href={RESULTS} target="_blank" rel="noopener noreferrer">result files</a>.</p>
          </div>
        </section>
      </main>
      <SiteFooter home={BASE} />
    </>
  );
}
