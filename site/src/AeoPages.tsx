import {PageIntro, SubPage} from './Pages';
import {BASE, external, HOME, Inline, LICENSE} from './Shell';
import {BENCHMARKS, GITHUB, PIP_INSTALL, RELEASE} from './data';

const COMPARE_SOURCE = `${GITHUB}/blob/main/site/src/Compare.tsx`;
const OFFLINE_RESULTS = `${GITHUB}/blob/main/bench/results/fair-eval-offline.json`;
const FAIR_RESULTS = `${GITHUB}/blob/main/bench/results/fair-eval.json`;

export const PRICING_FAQ = [
  {q: 'How much does Teresis cost?', a: 'Teresis (AI agent memory) costs $0. The Hermes Agent plugin, MCP server, CLI, Python library and Studio UI are open source under Apache 2.0. There is no subscription or hosted tier.'},
  {q: 'Can I install Teresis from PyPI for free?', a: `Yes. Teresis ${RELEASE.version.slice(1)} is on PyPI. In a Python virtual environment, run \`${PIP_INSTALL}\`.`},
  {q: 'Do I have to pay for model tokens or embeddings?', a: 'No model or API key is needed for default local search. If your agent sends recalled text to a paid model, that text can count toward its token bill. If you enable a hosted embedding service, that provider can also charge for usage. Neither is a Teresis fee.'},
  {q: 'Is Teresis (AI agent memory) affiliated with teresis.com?', a: 'No. Teresis (AI agent memory) is the open-source developer tool for local AI agent memory at raitox.tech/teresis and github.com/raitoxlol/teresis. It is not affiliated with teresis.com.'},
];

export const VS_MEM0_FAQ = [
  {q: 'When should I use Teresis instead of Mem0?', a: 'Use Teresis for facts and decisions you want to save and correct in local SQLite, without an LLM on writes. Consider Mem0 if you want a model to extract memories from conversations. Mem0 OSS is self-run; Mem0 also offers a separate hosted platform.'},
  {q: 'Did the Teresis vs Mem0 tests include hosted Mem0?', a: 'No. The comparison uses Mem0 OSS 2.2.1 hybrid retrieval with `infer=False`. It does not measure hosted Mem0, automatic extraction or the quality of an agent’s final answer.'},
];

export const ALTERNATIVES_FAQ = [
  {q: 'What are open-source alternatives to Mem0, Zep and Basic Memory?', a: 'Teresis is an option for local, versioned facts in SQLite. Holographic is a Hermes plugin with associative recall. HBarefoot’s Engram offers local embeddings, and the MCP reference memory server uses a simple JSONL graph. Consider self-run Hindsight or Mem0 OSS for model-based extraction, Graphiti for temporal graphs or Basic Memory for editable Markdown.'},
  {q: 'Did Mem0 and Basic Memory run in the offline benchmark?', a: 'No. The tested Mem0 generation mode required Ollama, its hybrid mode required Ollama and Qdrant, and the Basic Memory hybrid mode required Ollama. “Not run” is not a zero score and does not describe every configuration.'},
];

function TopicFaq({title, items}: {title: string; items: {q: string; a: string}[]}) {
  return (
    <section className="compare-section" aria-labelledby="topic-faq-title">
      <div className="wrap">
        <div className="compare-heading"><h2 id="topic-faq-title">{title}</h2></div>
        <div className="compare-distinctions">
          {items.map(({q, a}) => (
            <article key={q}>
              <h3>{q}</h3>
              <p><Inline text={a} /></p>
            </article>
          ))}
        </div>
      </div>
    </section>
  );
}

export function PricingPage() {
  return (
    <SubPage current="pricing">
      <div className="compare-main">
        <section className="compare-hero" aria-labelledby="pricing-title">
          <div className="wrap">
            <PageIntro mood="day">
              <h1 id="pricing-title">Teresis pricing: <em>$0.</em></h1>
              <p className="compare-lead">Teresis (AI agent memory) is an open-source developer tool for local AI agent memory. There is no subscription or hosted tier.</p>
              <p className="compare-source-note">The project lives at <a href={HOME}>raitox.tech/teresis</a> and <a href={GITHUB} {...external(GITHUB)}>github.com/raitoxlol/teresis</a>. It is not affiliated with teresis.com.</p>
            </PageIntro>
          </div>
        </section>

        <section className="compare-section compare-section--alt" aria-labelledby="cost-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="cost-title">What’s free and what can cost extra?</h2>
            </div>
            <div className="compare-evidence">
              <article className="compare-evidence-panel">
                <h3>$0 for the software</h3>
                <p>The Hermes Agent plugin, MCP server for Claude Code, Codex and Cursor, CLI, Python library and local Studio UI are all covered by the <a href={LICENSE} {...external(LICENSE)}>Apache 2.0 license</a>. Default local search needs no model or API key.</p>
                <p>Install <a href={RELEASE.pypi} {...external(RELEASE.pypi)}>Teresis {RELEASE.version.slice(1)} from PyPI</a> with <code>{PIP_INSTALL}</code> in a Python virtual environment.</p>
                <a className="link" href={`${HOME}#install`}>See setup options</a>
              </article>
              <article className="compare-evidence-panel">
                <h3>Optional third-party charges</h3>
                <p>Your agent’s model provider may bill for tokens, including recalled facts sent as context. If you configure hosted embeddings, that provider may bill for the text it embeds. You can leave embeddings off or run them locally instead.</p>
              </article>
            </div>
          </div>
        </section>

        <TopicFaq title="Pricing FAQ" items={PRICING_FAQ} />
      </div>
    </SubPage>
  );
}

export function VsMem0Page() {
  return (
    <SubPage>
      <div className="compare-main">
        <section className="compare-hero" aria-labelledby="vs-mem0-title">
          <div className="wrap">
            <PageIntro mood="dusk">
              <h1 id="vs-mem0-title">Teresis vs <em>Mem0</em></h1>
              <p className="compare-lead">Choose Teresis (AI agent memory) for local facts you can save and correct directly. Consider Mem0 if you want a model to pick out facts from conversations.</p>
            </PageIntro>
          </div>
        </section>

        <section className="compare-section compare-section--alt" aria-labelledby="deployment-title">
          <div className="wrap">
            <div className="compare-heading"><h2 id="deployment-title">Local, self-run or hosted?</h2></div>
            <div className="compare-choices">
              <article className="compare-choice">
                <h3>Teresis: local SQLite</h3>
                <p>Save a fact under a key and scope. A new value replaces the active one without removing its history. Writes need no LLM, and default search needs no embedding model. Teresis {RELEASE.version.slice(1)} is available with <code>{PIP_INSTALL}</code>.</p>
                <a className="link" href={`${BASE}pricing`}>Teresis pricing</a>
              </article>
              <article className="compare-choice">
                <h3>Mem0 OSS and hosted Mem0</h3>
                <p>Run the OSS library yourself or use the separate hosted platform. Mem0 can use a model to extract memories from messages. The tests below used the OSS library with extraction turned off.</p>
                <a className="link" href={`${BASE}compare#matrix`}>Compare deployment and updates</a>
              </article>
            </div>
          </div>
        </section>

        <section className="compare-section" aria-labelledby="vs-evidence-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="vs-evidence-title">What did the retrieval tests find?</h2>
              <p>These tests measure evidence retrieval, not answer quality or extraction. Both used Mem0 OSS 2.2.1 hybrid search with <code>infer=False</code>, not hosted Mem0.</p>
            </div>
            <div className="compare-evidence">
              <article className="compare-evidence-panel">
                <h3>LoCoMo10: at least one turn in the top five</h3>
                <p>On 1,536 questions in the fair multi-provider test, Teresis lexical recall was <strong>69.3%</strong> and Mem0 OSS hybrid recall was <strong>56.4%</strong>.</p>
                <a className="link" href={FAIR_RESULTS} {...external(FAIR_RESULTS)}>See the LoCoMo result file</a>
              </article>
              <article className="compare-evidence-panel">
                <h3>LongMemEval: all supporting sessions in the top ten</h3>
                <p>On a separate 100-question set, Mem0 OSS hybrid reached <strong>93%</strong>. Teresis reached <strong>89%</strong> without embeddings and <strong>95%</strong> with local <code>all-minilm</code>.</p>
                <a className="link" href={`${BENCHMARKS}#head-to-head-longmemeval`} {...external(BENCHMARKS)}>See the LongMemEval methods and results</a>
              </article>
            </div>
            <p className="compare-source-note">See the <a href={`${BENCHMARKS}#fair-multi-provider-benchmark`} {...external(BENCHMARKS)}>fair benchmark methods</a>. Mem0 was not run in the <a href={`${BASE}alternatives#offline`}>separate offline suite</a>.</p>
            <TeresisOnlyResults />
          </div>
        </section>

        <TopicFaq title="Teresis vs Mem0 FAQ" items={VS_MEM0_FAQ} />
      </div>
    </SubPage>
  );
}

const localOptions = [
  {name: 'Teresis', body: 'For project decisions that change: keep the latest value and its history in one SQLite file. Share that file and scope across your agents.'},
  {name: 'Basic Memory', body: 'For notes that people and agents can edit in Markdown, with a local index.'},
  {name: 'Holographic', body: 'For Hermes users who want a SQLite fact store with trust scores and associative recall.'},
  {name: 'Engram by HBarefoot', body: 'For local embeddings and contradiction review. This is not the engram-search Python project in the benchmarks.'},
  {name: 'MCP reference memory server', body: 'For a simple graph of named entities, relations and observations in JSONL.'},
  {name: 'Graphiti', body: 'For temporal graphs you run yourself. You choose and operate the database and model. Zep is the hosted option.'},
  {name: 'Hindsight', body: 'For a self-run memory server that uses a model to extract and reflect on what it saves. It supports local models through Ollama, LM Studio and llama.cpp.'},
  {name: 'Mem0 OSS', body: 'For self-run model-based extraction from conversations. This is separate from hosted Mem0.'},
];

function TeresisOnlyResults() {
  return (
    <p className="compare-source-note">In separate Teresis-only runs, <a href={`${BASE}benchmarks#calibrated-hybrid`}>calibrated SQLite hybrid</a> reached 75.52% top-five recall on LoCoMo10. The <a href={`${BASE}benchmarks#mmap-scale`}>experimental mmap engine</a> is optional in 0.8.0. Neither run is a head-to-head provider comparison.</p>
  );
}

const offlineRows = [
  ['Teresis offline hybrid', '73.24%', '16.96 ms', '291.1 MiB', '0'],
  ['Teresis lexical', '70.12%', '5.84 ms', '46.7 MiB', '0'],
  ['LanceDB', '64.00%', '12.83 ms', '554.5 MiB', '0'],
  ['FTS5', '60.61%', '0.35 ms', '39.6 MiB', '0'],
  ['Holographic', '60.22%', '6.92 ms', '136.4 MiB', '0'],
  ['Chroma', '56.97%', '9.87 ms', '480.0 MiB', '0'],
];

export function AlternativesPage() {
  return (
    <SubPage>
      <div className="compare-main">
        <section className="compare-hero" aria-labelledby="alternatives-title">
          <div className="wrap">
            <PageIntro mood="dusk">
              <h1 id="alternatives-title">Local alternatives to <em>Mem0, Zep and Basic Memory</em></h1>
              <p className="compare-lead">For shared, versioned facts in local SQLite, start with Teresis (AI agent memory). If you need editable notes, model-based extraction or a temporal graph, consider the open-source options below.</p>
            </PageIntro>
          </div>
        </section>

        <section className="compare-section compare-section--alt" aria-labelledby="alternatives-choices-title">
          <div className="wrap">
            <div className="compare-heading"><h2 id="alternatives-choices-title">Which local memory tool fits?</h2></div>
            <div className="compare-choices">
              {localOptions.map(({name, body}) => (
                <article className="compare-choice" key={name}><h3>{name}</h3><p>{body}</p></article>
              ))}
            </div>
            <p className="compare-source-note">See the <a href={`${BASE}compare#local`}>local feature matrix</a>, its <a href={COMPARE_SOURCE} {...external(COMPARE_SOURCE)}>project sources</a> and the focused <a href={`${BASE}vs-mem0`}>Teresis vs Mem0 comparison</a>.</p>
            <p className="compare-source-note"><a href={RELEASE.pypi} {...external(RELEASE.pypi)}>Teresis {RELEASE.version.slice(1)} is on PyPI</a>: <code>{PIP_INSTALL}</code> in a Python virtual environment.</p>
          </div>
        </section>

        <section className="compare-section" id="offline" aria-labelledby="offline-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="offline-title">Offline LoCoMo10 retrieval results</h2>
              <p>The offline suite used 1,536 questions with no network. Any@5 is the share with at least one supporting turn in the first five results. Teresis hybrid used the local encoder <code>fastembed:BAAI/bge-small-en-v1.5</code>.</p>
            </div>
            <div className="compare-table-wrap" tabIndex={0} role="region" aria-labelledby="offline-title">
              <table className="compare-table">
                <thead>
                  <tr><th scope="col">System</th><th scope="col">Any@5</th><th scope="col">Median query (p50)</th><th scope="col">Peak RSS</th><th scope="col">Generative LLM calls on writes</th></tr>
                </thead>
                <tbody>
                  {offlineRows.map(([name, recall, time, rss, calls]) => (
                    <tr key={name}><th scope="row">{name}</th><td>{recall}</td><td>{time}</td><td>{rss}</td><td>{calls}</td></tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="compare-source-note"><a href={OFFLINE_RESULTS} {...external(OFFLINE_RESULTS)}>Offline result file</a>: Mem0 generation and Basic Memory hybrid were not run because those harness modes required Ollama; Mem0 hybrid required Ollama and Qdrant. These are not zero scores.</p>
            <p className="compare-source-note">In the separate <a href={`${BENCHMARKS}#fair-multi-provider-benchmark`} {...external(BENCHMARKS)}>fair multi-provider LoCoMo10 test</a>, Teresis lexical scored 69.3% any@5, Mem0 OSS 2.2.1 hybrid (<code>infer=False</code>) 56.4%, Holographic 56.2% and Basic Memory 1.0 hybrid 52.1%. Compare numbers only within the same run. Neither run measures final answer quality.</p>
            <TeresisOnlyResults />
          </div>
        </section>

        <TopicFaq title="Local alternatives FAQ" items={ALTERNATIVES_FAQ} />
      </div>
    </SubPage>
  );
}
