import {PageIntro, SubPage} from './Pages';
import {BASE, external} from './Shell';
import {BENCHMARKS, GITHUB, GUIDE, RESULTS_URL} from './data';

const BORROWED = `${GITHUB}/blob/main/docs/how-it-works.md#what-it-borrows-from-other-memory-providers`;

const facts = [
  {
    title: 'A few standing preferences',
    body: 'Start with the built-in Hermes notes. MEMORY.md and USER.md carry short instructions into the next session. For a search across saved facts before a reply, consider a provider.',
    label: 'Built-in Hermes memory',
    href: 'https://hermesagent.com/docs/user-guide/features/memory',
  },
  {
    title: 'Local memory for Hermes',
    body: 'Teresis and Holographic both store facts in SQLite. Holographic offers trust scores and retrieval by association. Teresis adds a shared MCP workflow for coding assistants and keyed updates from Python.',
    label: 'Holographic’s plugin guide',
    href: 'https://github.com/itpartypattaya/hermes-plugin-holographic',
  },
  {
    title: 'Recall without saving every turn',
    body: 'Use Teresis with --no-capture-turns to keep deliberate saves and imported notes. Your agent can still send recalled context to its model. Hermes keeps its own session history.',
    label: 'Set up Hermes with capture off',
    href: BASE + 'hermes-agent-memory',
  },
  {
    title: 'Share decisions across editors',
    body: 'Keep permanent repository instructions in AGENTS.md. For changing decisions, connect Claude Code, Codex and Cursor to the same Teresis file and scope. Choose Basic Memory if you prefer editable Markdown notes.',
    label: 'Check a fact in two clients',
    href: BASE + 'claude-code-codex-shared-memory',
  },
  {
    title: 'An offline Python assistant',
    body: 'Use Teresis when you already know which facts to save. No separate service, GPU or API key is required. For just one or two settings, a JSON file may be all you need.',
    label: 'Run the Python example',
    href: BASE + 'memory-without-llm',
  },
  {
    title: 'A decision that changes',
    body: 'Save both values under the same key and scope. Teresis keeps both versions and returns the current one. Without a key or an explicit correction, both values can stay active.',
    label: 'Try a correction',
    href: BASE + 'stop-stale-facts',
  },
];

const matrix = [
  {
    question: 'Best fit',
    teresis: 'Local project facts shared across agents',
    mem0: 'Model-based extraction from conversations',
    zep: 'Relationships and facts that change with time',
    letta: 'Memory that a Letta Code agent can edit as files',
  },
  {
    question: 'What gets stored',
    teresis: 'Facts and their versions in SQLite',
    mem0: 'Extracted memories or raw messages when extraction is off',
    zep: 'Entities and time-stamped facts in a graph',
    letta: 'Files in a Git repository for each agent',
  },
  {
    question: 'When facts change',
    teresis: 'A write under the same key and scope replaces the active value. History retains the old value.',
    mem0: 'The v3 algorithm adds extracted memories. To change an existing record directly, use an explicit update.',
    zep: 'The graph marks outdated facts as invalid and retains time information.',
    letta: 'Edit the file and commit it. Git records the change.',
  },
  {
    question: 'Where it runs',
    teresis: 'Local software for $0. Optional embeddings can run locally or on a server.',
    mem0: 'Run the library yourself or use the separate hosted platform.',
    zep: 'Zep is hosted. Graphiti is an open-source graph framework you can run yourself.',
    letta: 'MemFS supports local repositories and cloud-backed agents.',
  },
];

const choices = [
  {
    name: 'Mem0 for extracting facts',
    body: 'Use Mem0 when you want a model to choose which facts to keep from conversations. Our retrieval comparison used Mem0 2.2.1 with extraction turned off, so it cannot tell you how well Mem0 chooses those facts.',
    label: 'Mem0 extraction changes',
    href: 'https://docs.mem0.ai/migration/oss-v2-to-v3',
  },
  {
    name: 'Zep or Graphiti for relationships',
    body: 'If you need to answer “Who was on this team in March?”, consider a temporal graph. Zep runs the service. With Graphiti you choose and operate the database and model.',
    label: 'Graphiti requirements',
    href: 'https://github.com/getzep/graphiti',
  },
  {
    name: 'Letta Code for file history',
    body: 'MemFS gives each agent a Git-backed directory. Choose it if you want to review changes as file edits and commits within Letta Code.',
    label: 'Letta MemFS',
    href: 'https://docs.letta.com/letta-code/memfs/',
  },
  {
    name: 'Honcho for modeling a user',
    body: 'Honcho draws conclusions about people over time from their interactions. Consider it if inferred preferences matter more than tracking the latest value of a named setting.',
    label: 'Honcho project',
    href: 'https://github.com/plastic-labs/honcho',
  },
  {
    name: 'Hindsight for synthesis',
    body: 'Hindsight can extract facts from conversations and combine them into observations. It supports a local Hermes setup with a model as well as a managed service.',
    label: 'Hindsight for Hermes',
    href: 'https://hindsight.ai/oss/sdks/integrations/hermes',
  },
  {
    name: 'Supermemory for hosted memory',
    body: 'Supermemory connects new information with earlier facts and tracks updates in its graph. Consider it when several tools need access to a managed service.',
    label: 'Supermemory graph memory',
    href: 'https://supermemory.ai/docs/concepts/graph-memory',
  },
];

// These are the projects described in the local comparison. Other packages use similar names.
const LOCAL_SOURCES = [
  {name: 'Basic Memory', href: 'https://github.com/basicmachines-co/basic-memory'},
  {name: 'MCP reference server', href: 'https://github.com/modelcontextprotocol/servers/tree/main/src/memory'},
  {name: 'Engram by HBarefoot', href: 'https://github.com/HBarefoot/engram'},
  {name: 'Holographic', href: 'https://github.com/itpartypattaya/hermes-plugin-holographic'},
  {name: 'Mnemosyne', href: 'https://github.com/mnemosyne-oss/mnemosyne'},
];

const localMatrix = [
  {
    question: 'Storage',
    teresis: 'One SQLite file with optional vectors',
    basic: 'Markdown files with a local index',
    official: 'A JSONL file for entities, relations and observations',
    engram: 'SQLite with embeddings and full-text search',
    holographic: 'Local SQLite fact store with trust scores',
    mnemosyne: 'SQLite with optional vector search',
  },
  {
    question: 'Saving facts',
    teresis: 'Explicit saves and local rules. Zero LLM calls on write.',
    basic: 'The agent or a person edits a note.',
    official: 'Tools add entities, relations and observations.',
    engram: 'Rules by default with optional local model extraction',
    holographic: 'Tools with optional automatic extraction',
    mnemosyne: 'Direct saves with optional LLM extraction',
  },
  {
    question: 'Retrieval',
    teresis: 'BM25 and typo matching, with optional embeddings',
    basic: 'Full-text and vector search, plus wiki links',
    official: 'Search names, types and observations',
    engram: 'Local semantic search and FTS5',
    holographic: 'FTS5 and associative queries',
    mnemosyne: 'Text, vector similarity and importance',
  },
  {
    question: 'Changed facts',
    teresis: 'Replace the active value by key, then inspect old versions by date.',
    basic: 'Edit the note. Git can track changes to local files.',
    official: 'Delete old observations and add new ones.',
    engram: 'Review flagged conflicts in the dashboard.',
    holographic: 'Keep past versions for a change or correct a mistaken fact.',
    mnemosyne: 'Version chains for temporal triples',
  },
  {
    question: 'How to group facts',
    teresis: 'Scopes and their parent paths',
    basic: 'Projects',
    official: 'One graph per file',
    engram: 'Namespaces',
    holographic: 'A database per Hermes profile by default',
    mnemosyne: 'Memory banks',
  },
  {
    question: 'Local runtime',
    teresis: 'Python 3.10+ with SQLite FTS5',
    basic: 'Python 3.12+',
    official: 'Node.js 24+ with npx',
    engram: 'Node.js 20+',
    holographic: 'Community plugin for Hermes',
    mnemosyne: 'Python 3.10+',
  },
  {
    question: 'LoCoMo retrieval in our test',
    teresis: '69.3% with no model',
    basic: '52.1% with Basic Memory 1.0 hybrid search',
    official: 'Not evaluated',
    engram: 'Not evaluated',
    holographic: '56.2% for the plugin tested',
    mnemosyne: 'Not evaluated',
  },
];

const localChoices = [
  {
    name: 'Basic Memory for editable notes',
    body: 'Choose it if you want people and agents to edit the same Markdown notes. For multiple clients watching the same folder, check its guidance on indexing and read-only access.',
  },
  {
    name: 'MCP reference server for a simple graph',
    body: 'Start here for named entities and their relationships in a JSONL file. Set a stable storage path outside the installed package and give every client that path.',
  },
  {
    name: 'Engram for local embeddings',
    body: 'The @hbarefoot/engram package includes a local embedding model and tools for reviewing contradictions. It is distinct from the engram-search Python project in the benchmarks.',
  },
  {
    name: 'Holographic for associative recall in Hermes',
    body: 'Choose it to score how helpful a fact was and to explore relationships through associative queries. Its current plugin distinguishes a change over time from a correction to something that was always wrong.',
  },
  {
    name: 'Mnemosyne for time-based queries',
    body: 'Mnemosyne combines memory banks, optional semantic search and temporal triples. Consider it if you want to ask when a relationship was true.',
  },
  {
    name: 'Teresis for a fact that keeps changing',
    body: 'Save one key such as atlas.port under a project scope. Each new value replaces the current answer and leaves a readable history. Use the same file and scope in every client that needs the decision.',
  },
];

export function ComparePage() {
  return (
    <SubPage current="compare">
      <div className="compare-main">
        <section className="compare-hero" aria-labelledby="compare-title">
          <div className="wrap">
            <PageIntro mood="dusk">
              <h1 id="compare-title">How does Teresis compare with other memory tools?</h1>
              <p className="compare-lead">Choose Teresis for local facts you can correct and share across agents for $0. For editable notes, try Basic Memory. For automatic extraction from conversations, consider Mem0.</p>
              <p className="compare-source-note">Read the <a href={`${BASE}vs-mem0`}>Teresis vs Mem0 comparison</a>, the guide to <a href={`${BASE}alternatives`}>open-source local alternatives</a> or <a href={`${BASE}pricing`}>Teresis pricing</a>.</p>
            </PageIntro>
          </div>
        </section>

        <section className="compare-section" id="facts" aria-labelledby="facts-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="facts-title">Which memory tool fits the task?</h2>
              <p>Start with what your agent needs to remember.</p>
            </div>
            <div className="compare-facts">
              {facts.map((fact) => (
                <article className="compare-card" key={fact.title}>
                  <h3>{fact.title}</h3>
                  <p>{fact.body}</p>
                  <a className="link" href={fact.href} {...external(fact.href)}>{fact.label}</a>
                </article>
              ))}
            </div>
          </div>
        </section>

        <section className="compare-section compare-section--alt" id="matrix" aria-labelledby="matrix-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="matrix-title">Teresis, Mem0, Zep and Letta Code</h2>
              <p>These features come from project documentation. The benchmark results below describe the versions and settings tested.</p>
            </div>
            <div className="compare-table-wrap" tabIndex={0} role="region" aria-label="Compare memory tools">
              <table className="compare-table">
                <thead>
                  <tr><th scope="col">Question</th><th scope="col">Teresis</th><th scope="col">Mem0 OSS</th><th scope="col">Zep and Graphiti</th><th scope="col">Letta Code</th></tr>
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
            <p className="compare-source-note">See <a href={GUIDE} {...external(GUIDE)}>Teresis setup</a>, <a href="https://docs.mem0.ai/migration/oss-v2-to-v3">Mem0 extraction</a>, <a href="https://docs.mem0.ai/core-concepts/memory-operations/update">explicit updates</a>, <a href="https://help.getzep.com/facts">Zep fact history</a> and <a href="https://docs.letta.com/letta-code/memfs/">Letta MemFS</a>.</p>
          </div>
        </section>

        <section className="compare-section" id="local" aria-labelledby="local-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="local-title">Local memory and MCP servers</h2>
              <p>LoCoMo percentages measure how often a supporting turn appeared in the first five results. We tested retrieval only. Software and defaults can change after a benchmark.</p>
            </div>
            <div className="compare-table-wrap" tabIndex={0} role="region" aria-label="Compare local memory servers">
              <table className="compare-table compare-table--wide">
                <thead>
                  <tr><th scope="col">Question</th><th scope="col">Teresis</th><th scope="col">Basic Memory</th><th scope="col">MCP reference server</th><th scope="col">Engram</th><th scope="col">Holographic (Hermes)</th><th scope="col">Mnemosyne</th></tr>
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
            <p className="compare-source-note">Project sources checked on 12 December 2026 include {LOCAL_SOURCES.map((source, index) => (
              <span key={source.name}>{index > 0 && ', '}<a href={source.href} target="_blank" rel="noopener noreferrer">{source.name}</a></span>
            ))}. See the <a href={`${BENCHMARKS}#fair-multi-provider-benchmark`}>retrieval methods</a>.</p>
          </div>
        </section>

        <section className="compare-section compare-section--alt" id="choose" aria-labelledby="choose-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="choose-title">Extraction, graphs and hosted options</h2>
              <p>If you need more than a local store, consider how each tool interprets what your users say.</p>
            </div>
            <div className="compare-choices">
              {choices.map((choice) => (
                <article className="compare-choice" key={choice.name}>
                  <h3>{choice.name}</h3>
                  <p>{choice.body}</p>
                  <a className="link" href={choice.href} {...external(choice.href)}>{choice.label}</a>
                </article>
              ))}
            </div>
          </div>
        </section>

        <section className="compare-section" id="evidence" aria-labelledby="evidence-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="evidence-title">How often did each tool find the evidence?</h2>
              <p>We ran two different retrieval tests. Neither measures the quality of a final answer. The Mem0 rows use OSS 2.2.1 hybrid search with <code>infer=False</code>.</p>
            </div>
            <div className="compare-evidence">
              <article className="compare-evidence-panel">
                <h3>At least one turn in the first five</h3>
                <p>On 1,536 LoCoMo questions, Teresis without an embedding model found a supporting turn <strong>69.3%</strong> of the time. Mem0 scored <strong>56.4%</strong>. This run used the same retrieval protocol for both.</p>
                <a className="link" href={`${BENCHMARKS}#fair-multi-provider-benchmark`} {...external(BENCHMARKS)}>Check the LoCoMo method</a>
              </article>
              <article className="compare-evidence-panel">
                <h3>Every supporting session in the first ten</h3>
                <p>On a 100-question LongMemEval set, Mem0 found all supporting sessions <strong>93%</strong> of the time. Teresis reached <strong>89%</strong> without embeddings and <strong>95%</strong> with the local <code>all-minilm</code> model.</p>
                <a className="link" href={`${BASE}benchmarks`}>See the benchmark tables</a>
              </article>
            </div>
            <div className="compare-distinctions">
              <article>
                <h3>What leaves the machine?</h3>
                <p>Default search runs locally. A remote agent model may receive recalled facts and a hosted embedding service receives the text it embeds. Your model provider may charge for that context.</p>
              </article>
              <article>
                <h3>How do corrections work?</h3>
                <p>Teresis replaces a keyed value and keeps its history. Its rules can also detect some conversational corrections. In the repository’s two holdout sets, the rules got 17 of 20 and 13 of 17 cases right.</p>
                <a className="link" href={`${BASE}stop-stale-facts`}>Inspect a correction</a>
              </article>
              <article>
                <h3>What about two laptops?</h3>
                <p>Use <code>teresis sync</code> to exchange encrypted bundles through storage you control. You manage the transfers. For hands-off syncing, choose a managed service.</p>
                <a className="link" href={`${GUIDE}#sync-between-machines-teresis-sync`} {...external(GUIDE)}>Read the sync guide</a>
              </article>
              <article>
                <h3>Shared with Everett</h3>
                <p>Everett coordinates coding sessions. From version 2.6.1 it can read and write Teresis schema 4 files. Point both tools at the same file and scope to share facts saved with <code>everett learn</code>.</p>
                <a className="link" href={`${GUIDE}#everett--teresis`} target="_blank" rel="noopener noreferrer">Everett + Teresis</a>
              </article>
            </div>
            <p className="compare-source-note">Explore the project’s <a href={BORROWED} target="_blank" rel="noopener noreferrer">borrowed design ideas</a>, <a href={`${BENCHMARKS}#fair-multi-provider-benchmark`} target="_blank" rel="noopener noreferrer">benchmark methodology</a>, and <a href={RESULTS_URL} target="_blank" rel="noopener noreferrer">result files</a>.</p>
          </div>
        </section>
      </div>
    </SubPage>
  );
}
