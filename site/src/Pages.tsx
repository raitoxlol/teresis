// Static pages: all the questions, and the benchmark tables. Prerendered without the React bundle.
import type {ReactNode} from 'react';
import {ARCH_TABLES, BENCH_FAQ, PARTS, REPRO, SINGLE_FILE, SOURCES, type ArchTable} from './architecture';
import {FAQ} from './content';
import {
  BENCHMARKS, GITHUB, CORRECTION_METRICS, CORRECTION_NOTE, CORRECTION_ROWS, E2E,
  LOCOMO_METRICS, LOCOMO_NOTE, LOCOMO_ROWS,
  LONGMEMEVAL_METRICS, LONGMEMEVAL_NOTE, LONGMEMEVAL_ROWS,
  QA_METRICS, QA_NOTE, QA_ROWS, REPORTED_NOTE, REPORTED_ROWS, RESULTS_URL,
  type BenchRow, type Metric,
} from './data';
import {Ornament} from './Ornament';
import {artBase, BASE, external, FooterLinks, Inline, seasonal, SiteNav, type NavPage} from './Shell';

export function SubPage({current, children}: {current?: NavPage; children: ReactNode}) {
  return (
    <>
      <SiteNav current={current} />
      <main className="page" id="top">{children}</main>
      <footer className="page-foot"><div className="wrap"><FooterLinks /></div></footer>
    </>
  );
}

const HANGS = {day: 'ball', dusk: 'star', night: 'drop', meadow: 'ball'} as const;

// Use the three times of day from the home page as chapter illustrations.
export function PageIntro({mood, children}: {mood: 'day' | 'dusk' | 'night' | 'meadow'; children: ReactNode}) {
  return (
    <div className="page-intro">
      <div>{children}</div>
      <div className="page-intro__art">
        <img src={`${artBase(seasonal)}backdrop-${mood}.webp`} data-default-src={seasonal ? `${artBase(false)}backdrop-${mood}.webp` : undefined} alt="" width={mood === 'meadow' ? 2000 : 1200} height={mood === 'meadow' ? 900 : 1200} />
        <Ornament kind={HANGS[mood]} />
      </div>
    </div>
  );
}

export function QuestionsPage() {
  return (
    <SubPage current="questions">
      <div className="page__head wrap">
        <PageIntro mood="day">
          <h1>Questions about <em>Teresis.</em></h1>
          <p>What Teresis costs, what it stores and how to share facts between agents.</p>
        </PageIntro>
      </div>
      <div className="wrap">
        <div className="grid">
          <div className="faq span-8">
            {FAQ.map(({q, a, link}) => (
              <div className="faq__item" key={q}>
                <h2>{q}</h2>
                <p><Inline text={a} /></p>
                {link && <a className="link" href={link.href.startsWith('https:') ? link.href : BASE + link.href} {...external(link.href)}>{link.label}</a>}
              </div>
            ))}
          </div>
        </div>
      </div>
    </SubPage>
  );
}

// system.js marks any text node with a [bracketed] run as a leftover placeholder, so each opening
// bracket in a command goes in its own element. The copy button keeps the exact text.
function unbracket(code: string) {
  return code.split('[').map((part, index) => <span key={index}>{index ? '[' : ''}{part}</span>);
}

function ArchTableSection({table}: {table: ArchTable}) {
  return (
    <section className="bench wrap" id={table.id} aria-labelledby={`${table.id}-title`}>
      <h2 id={`${table.id}-title`}>{table.title}</h2>
      <div className="table-scroll" tabIndex={0} role="region" aria-label={`${table.title} table`}>
        <table>
          <thead><tr>{table.columns.map((column) => <th scope="col" key={column}>{column}</th>)}</tr></thead>
          <tbody>
            {table.rows.map((row) => (
              <tr className={row.teresis ? 'is-teresis' : undefined} key={row.label}>
                <th scope="row">{row.label}</th>
                {row.cells.map((cell, index) => <td key={index}>{cell}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="bench__note"><Inline text={table.note} /></p>
      <p className="bench__note"><a className="link" href={table.source.href} {...external(table.source.href)}>Source: {table.source.label}</a>{table.repro && <> · <a className="link" href={`#${table.repro}`}>Reproduce</a></>}</p>
    </section>
  );
}

const percentage = new Intl.NumberFormat('en', {style: 'percent', maximumFractionDigits: 2});

function Table({title, rows, metrics, note, time = true}: {title: string; rows: BenchRow[]; metrics: Metric[]; note: string; time?: boolean}) {
  return (
    <section className="bench wrap" aria-label={title}>
      <h2>{title}</h2>
      <div className="table-scroll" tabIndex={0} role="region" aria-label={`${title} table`}>
        <table>
          <thead>
            <tr><th scope="col">System</th>{metrics.map((m) => <th scope="col" key={m.id} title={m.label}>{m.hint}</th>)}{time && <th scope="col">Median query</th>}</tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr className={row.teresis ? 'is-teresis' : undefined} key={row.label}>
                <th scope="row">{row.label}</th>
                {metrics.map((m) => <td key={m.id}>
                  {m.id === 'ndcg10' ? row.scores[m.id].toFixed(3) : percentage.format(row.scores[m.id])}
                </td>)}
                {time && <td>{row.p50}</td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="bench__note">{note}</p>
    </section>
  );
}

export function BenchmarksPage() {
  return (
    <SubPage current="benchmarks">
      <div className="page__head wrap">
        <PageIntro mood="night">
          <h1>Teresis <em>benchmarks.</em></h1>
          <p>How often does Teresis find the evidence an agent needs? See results for past conversations, saved facts and the optional C++ store.</p>
          <p className="bench-toc">
            <a className="link" href="#session-recall">Past conversations</a>
            <a className="link" href="#retrieval">LoCoMo and LongMemEval</a>
            <a className="link" href="#architecture">How search works</a>
            <a className="link" href="#calibrated-hybrid">Text and embeddings</a>
            <a className="link" href="#mmap-scale">C++ storage</a>
            <a className="link" href="#reproduce">Reproduce</a>
            <a className="link" href="#benchmark-questions">Questions</a>
            <a className="link" href={RESULTS_URL} {...external(RESULTS_URL)}>Result files</a>
          </p>
        </PageIntro>
      </div>
      <div className="compare-main">
        <section className="compare-section compare-section--alt" id="architecture" aria-labelledby="architecture-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="architecture-title">How Teresis searches saved facts</h2>
              <p>{SINGLE_FILE}</p>
            </div>
            <div className="compare-evidence">
              {PARTS.map((part) => (
                <article className="compare-card" id={`part-${part.id}`} key={part.id}>
                  <h3>{part.title}</h3>
                  <p><Inline text={part.body} /></p>
                  <ul className="arch-facts">
                    {part.facts.map((fact) => <li key={fact}><Inline text={fact} /></li>)}
                  </ul>
                </article>
              ))}
            </div>
            <p className="bench__note">SQLite is the default. The optional C++ tools store their data separately. <a className="link" href={`${GITHUB}#which-file-do-i-need`}>Which file do I need?</a></p>
          </div>
        </section>
        {ARCH_TABLES.map((table) => <ArchTableSection key={table.id} table={table} />)}
        <section className="compare-section compare-section--alt" id="reproduce" aria-labelledby="reproduce-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="reproduce-title">Reproduce these numbers</h2>
              <p>Follow the <a href={`${SOURCES.sessions}#reproduce`} {...external(SOURCES.sessions)}>session search</a>, <a href={`${SOURCES.calibrated}#reproduction`} {...external(SOURCES.calibrated)}>text and embedding</a> and <a href={`${SOURCES.mmap}#reproduce`} {...external(SOURCES.mmap)}>C++ storage</a> methods. Run the blocks below at the repository root for the other SQLite tables. Outputs land in <code>.data/</code>, which git ignores. Latency and RSS will differ with hardware, and deadline-based recall can vary.</p>
            </div>
            {REPRO.map((step) => (
              <div className="repro" id={step.id} key={step.id}>
                <h3>{step.label}</h3>
                <div className="code-window">
                  <div className="code-window-bar">
                    <span>sh</span>
                    <button className="btn btn--secondary copy-button" type="button" data-copy={step.code} aria-label={`Copy: ${step.label}`}>Copy</button>
                  </div>
                  <pre><code>{unbracket(step.code)}</code></pre>
                </div>
                <p className="answer-note"><Inline text={step.note} /></p>
                <a className="link answer-source" href={step.source} {...external(step.source)}>Method and expected output</a>
              </div>
            ))}
          </div>
        </section>
      </div>
      <section className="bench wrap" id="local" aria-labelledby="local-title">
        <h2 id="local-title">Teresis 0.7.0 vs 0.6.5</h2>
        <div className="table-scroll" tabIndex={0} role="region" aria-label="Local performance by release">
          <table>
            <thead><tr><th scope="col">Local workload</th><th scope="col">0.6.5</th><th scope="col">0.7.0</th></tr></thead>
            <tbody>
              <tr><th scope="row">Timeline lookup · 20,000 records</th><td>38.10 ms</td><td>0.41 ms</td></tr>
              <tr><th scope="row">Review queue · 20,000 records</th><td>1,504.04 ms</td><td>70.83 ms</td></tr>
              <tr><th scope="row">Vector search · 30,000 × 256</th><td>431.91 ms</td><td>387.56 ms</td></tr>
              <tr><th scope="row">Peak Python allocations during vector search</th><td>69.00 MiB</td><td>2.22 MiB</td></tr>
            </tbody>
          </table>
        </div>
        <p className="bench__note">We ran both published apps on the same machine with synthetic data. Times are medians of seven warm runs. Both versions returned the same seven timeline IDs and five vector matches. Peak allocations measure one separate query and exclude the existing index and some native memory. Results depend on hardware and workload.</p>
        <p className="bench__note"><a className="link" href={`${BENCHMARKS}#release-comparison`}>Reproduce the test</a> · <a className="link" href={`${GITHUB}/blob/main/bench/results/local-0.7.0.json`}>Raw results</a></p>
      </section>
      <div id="retrieval">
        <Table title="LoCoMo retrieval" rows={LOCOMO_ROWS} metrics={LOCOMO_METRICS} note={LOCOMO_NOTE} />
        <Table title="LongMemEval retrieval" rows={LONGMEMEVAL_ROWS} metrics={LONGMEMEVAL_METRICS} note={LONGMEMEVAL_NOTE} />
      </div>
      <Table title="LoCoMo answer accuracy" rows={QA_ROWS} metrics={QA_METRICS} note={QA_NOTE} />
      <section className="bench wrap" aria-label="200 facts, end to end">
        <h2>200 facts, end to end</h2>
        <div className="table-scroll" tabIndex={0} role="region" aria-label="200 facts table">
          <table>
            <thead><tr><th scope="col">System</th><th scope="col">Right / answered</th><th scope="col">Updates (20)</th><th scope="col">Paraphrased (20)</th><th scope="col">LLM calls to save</th><th scope="col">Time to save</th></tr></thead>
            <tbody>
              {E2E.rows.map((row) => (
                <tr className={row.teresis ? 'is-teresis' : undefined} key={row.label}>
                  <th scope="row">{row.label}</th><td>{row.right}/{row.answered}</td><td>{row.updates}</td><td>{row.paraphrase}</td><td>{row.writeLlmCalls}</td><td>{row.ingest}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="bench__note">{E2E.method} {E2E.note}</p>
      </section>
      <Table title="Corrections" rows={CORRECTION_ROWS} metrics={CORRECTION_METRICS} note={CORRECTION_NOTE} time={false} />
      <section className="bench wrap" aria-label="What each provider reports about itself">
        <h2>What each provider reports about itself</h2>
        <div className="table-scroll" tabIndex={0} role="region" aria-label="Self-reported scores table">
          <table>
            <thead><tr><th scope="col">System</th><th scope="col">LoCoMo score</th><th scope="col">Answer model</th></tr></thead>
            <tbody>
              {REPORTED_ROWS.map((row) => (
                <tr className={row.teresis ? 'is-teresis' : undefined} key={row.label}><th scope="row">{row.label}</th><td>{row.score.toFixed(1)}%</td><td>{row.model}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="bench__note">{REPORTED_NOTE}</p>
      </section>
      <section className="wrap" id="benchmark-questions" aria-labelledby="benchmark-questions-title">
        <div className="grid">
          <div className="faq span-8">
            <h2 className="bench-faq__title" id="benchmark-questions-title">Benchmark questions</h2>
            {BENCH_FAQ.map(({q, a}) => (
              <div className="faq__item" key={q}>
                <h3>{q}</h3>
                <p><Inline text={a} /></p>
              </div>
            ))}
          </div>
        </div>
      </section>
    </SubPage>
  );
}
