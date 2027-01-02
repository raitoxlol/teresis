import {Fragment, useEffect, useRef, useState, type CSSProperties} from 'react';
import {FAQ, HOME_FAQ, WHAT_IS} from './content';
import {INSTALL, LOCOMO_ROWS, PIP_INSTALL, PRACTICE, RELEASE, SETUP_MCP} from './data';
import {MemoryDemo} from './MemoryDemo';
import {Garden, useGarden} from './Garden';
import {PETALS} from './lotus';
import {BASE, CopyButton, FooterLinks, Inline, LotusPrint, SiteNav} from './Shell';

function Opening({flowers, plant}: ReturnType<typeof useGarden>) {
  return (
    <section className="opening" id="hero" aria-labelledby="hero-title">
      <div className="wrap">
        <div className="opening__copy">
          <h1 id="hero-title">Local memory<br />for AI agents.</h1>
          <p>Teresis saves decisions on your machine. Hermes Agent, Claude Code and Codex can recall the latest version and look back at what changed.</p>
          <div className="btn-row">
            <a className="btn btn--primary" href="#install">Install Teresis</a>
            <a className="demo-link" href="#how">Try the demo</a>
          </div>
          <Garden flowers={flowers} plant={plant} />
        </div>
        <LotusPrint hero />
      </div>
    </section>
  );
}

function WhatIs() {
  const [first, ...rest] = WHAT_IS.a.split(/(?<=\.) /);
  return (
    <section className="section what" id="what-is" aria-labelledby="what-is-title">
      <div className="wrap">
        <h2 id="what-is-title">What is Teresis?</h2>
        <div className="what__answer">
          <p className="what__first">{first.split(/(open-source)/).map((part) => part === 'open-source' ? <span className="nowrap" key={part}>{part}</span> : part)}</p>
          <p>{rest.join(' ')}</p>
          <ul className="also">
            <li>Also works with</li>
            {[['claude-code', 'Claude Code'], ['codex', 'Codex'], ['cursor', 'Cursor'], ['mcp', 'any MCP client']].map(([icon, name]) => (
              <li key={icon}><img loading="lazy" src={`${BASE}assets/icons/${icon}.svg`} alt="" width="20" height="20" />{name}</li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  );
}

function Shared() {
  return (
    <section className="section scene scene--deep" id="shared" aria-labelledby="shared-title">
      <div className="wrap">
        <div className="scene__say">
          <h2 id="shared-title">Tell Claude Code. <em>Ask Codex.</em></h2>
          <p>Claude Code, Codex and Cursor can share one local file over MCP. Hermes keeps a file for each profile unless you choose to share one.</p>
          <a className="link" href={`${BASE}claude-code-codex-shared-memory`}>Share memory between agents</a>
        </div>
        <ol className="relay" aria-label="Example of a fact shared between two agents">
          <li className="relay__card">
            <p className="relay__who"><img src={`${BASE}assets/icons/claude-code.svg`} alt="" width="26" height="26" loading="lazy" />Claude Code</p>
            <p className="bubble bubble--you">The Atlas review moved from Friday to Saturday at 10.</p>
          </li>
          <li className="relay__file">
            <p className="relay__chip"><img src={`${BASE}logos/teresis-mark.svg`} alt="" width="22" height="22" loading="lazy" /><code>memory.db</code></p>
          </li>
          <li className="relay__card">
            <p className="relay__who"><img src={`${BASE}assets/icons/codex.svg`} alt="" width="26" height="26" loading="lazy" />Codex</p>
            <p className="bubble bubble--you">When is the Atlas review?</p>
            <p className="bubble">Saturday at 10.</p>
          </li>
        </ol>
      </div>
    </section>
  );
}

function Studio() {
  return (
    <section className="section studio" id="studio" aria-labelledby="studio-title">
      <div className="wrap">
        <div className="scene__say">
          <h2 id="studio-title">See what your agents saved.</h2>
          <p>Teresis Studio runs locally in your browser. Check a note’s source and fix mistakes. Try a practice project with uv.</p>
          <div className="studio__command">
            <code>{PRACTICE}</code>
            <CopyButton text={PRACTICE} label="Copy the Studio practice command" />
          </div>
        </div>
        <picture className="studio__shot">
          <source media="(max-width: 700px)" srcSet={`${BASE}studio/studio-phone.webp`} width="960" height="731" />
          <img src={`${BASE}studio/studio.webp`} width="2000" height="1112" loading="lazy"
            alt="Teresis Studio showing the Atlas practice project: pinned and recent notes with their dates, and a saved checkpoint called before-fieldwork." />
        </picture>
      </div>
    </section>
  );
}

function Release() {
  const film = useRef<HTMLVideoElement>(null);
  // Defer the poster as well as the film when the browser supports it.
  const filmLoading = {loading: 'lazy', preload: 'none'} as const;
  const [started, setStarted] = useState(false);
  const [failed, setFailed] = useState(false);
  const [interactive, setInteractive] = useState(false);
  useEffect(() => setInteractive(true), []);
  useEffect(() => {
    if (started) film.current?.focus({preventScroll: true});
  }, [started]);
  return (
    <section id="release" className="section" aria-labelledby="release-title">
      <div className="wrap">
        <div className="release-film">
          <video ref={film} controls={!interactive || started} playsInline {...filmLoading} width="1920" height="1080"
            aria-label="Teresis 0.7 in 33 seconds" onPlay={() => setStarted(true)} onError={() => setFailed(true)}
            poster={`${BASE}release/north-pier.webp`} src={`${BASE}release/teresis-0.7.0.mp4`}>
            <track kind="captions" srcLang="en" label="English" src={`${BASE}release/teresis-0.7.0.vtt`} />
          </video>
          {interactive && !started && (
            <button className="btn btn--primary film-play" type="button" onClick={() => {
              setStarted(true);
              film.current?.play().catch(() => {/* The native controls are visible now. */});
            }}>
              <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><path d="M3 1.5l9 5.5-9 5.5z" fill="currentColor" /></svg>
              Play the 0.7 film
            </button>
          )}
        </div>
        {failed && <p className="film-error" role="alert">The film couldn’t load. <a className="link" href="#transcript">Read the transcript</a></p>}
        <div className="release-copy">
          <h2 id="release-title">Return to a checkpoint.</h2>
          <div>
            <p>Save a checkpoint before you step away. When you return, see what changed, check the source and review another agent’s draft.</p>
            <p>You can try changes on a separate memory branch. Review the differences before you merge.</p>
            <div className="release-tools">
              <a className="link" href={RELEASE.url}>Release notes for {RELEASE.version.slice(1)}</a>
              <a className="link" href={`${BASE}release/teresis-0.7.0.mp4`} download>Download the film</a>
            </div>
            <details className="fold" open={failed}>
              <summary>Film transcript</summary>
              <p id="transcript">Friday or Saturday? In Studio, compare the Atlas project with its saved checkpoint. One meeting changed. Ask “Where do we meet?” and open the cited record. Friday at 9 am was replaced by Saturday at 10 am at North Pier.</p>
              <p>On 20,000 synthetic records, the same seven timeline results took 38.10 ms in 0.6.5 and 0.41 ms in 0.7.0. These are medians of seven runs.</p>
            </details>
          </div>
        </div>
      </div>
    </section>
  );
}

// A selection of the LoCoMo table on the benchmarks page, at the metric its headline uses.
const PROOF = ['Teresis, no model', 'total-agent-memory (no reranker)', 'SQLite FTS5 (BM25)', 'LanceDB hybrid', 'mem0 OSS hybrid (infer=False)', 'ChromaDB']
  .map((label) => LOCOMO_ROWS.find((row) => row.label === label)!);
const percent = (score: number) => `${(score * 100).toFixed(1)}%`;

function Proof() {
  return (
    <section className="section proof" id="benchmarks" aria-labelledby="proof-title">
      <div className="wrap">
        <div className="proof__say">
          <h2 id="proof-title">Search without a model.</h2>
          <p>Teresis found a supporting passage in its top five results for 69.3% of 1,536 LoCoMo questions, using no model.</p>
          <a className="link" href={`${BASE}benchmarks`}>See every result</a>
        </div>
        <div className="proof__chart">
          <h3>Supporting passage in the top five</h3>
          <dl>
            {PROOF.map((row) => (
              <div key={row.label} className={row.teresis ? 'is-teresis' : undefined}>
                <dt>{row.label.replace(/ \((?!BM25).*\)/, '')}</dt>
                <dd style={{'--score': row.scores.any5} as CSSProperties}>
                  <i aria-hidden="true" />
                  <svg viewBox="0 0 156 135" aria-hidden="true"><path d={PETALS.join('')} /></svg>
                  <span>{percent(row.scores.any5)}</span>
                </dd>
              </div>
            ))}
          </dl>
          <p>Six of 14 setups. This measures search, not answer accuracy. The Teresis score comes from a later run than the others.</p>
        </div>
      </div>
    </section>
  );
}

function Keeps() {
  return (
    <section className="section keeps" id="local" aria-labelledby="keeps-title">
      <div className="wrap">
        <h2 id="keeps-title">What Hermes remembers</h2>
        <dl>
          <div>
            <dt>Existing notes</dt>
            <dd>On a fresh install, CLI activation copies entries from <code>MEMORY.md</code> and <code>USER.md</code>. The originals stay in place. <a className="link" href={`${BASE}hermes-agent-memory`}>Control what gets saved</a></dd>
          </div>
          <div>
            <dt>Corrections</dt>
            <dd>Give the review date a key, such as <code>atlas.review</code>. Save Saturday under that same key and Teresis returns Saturday on the next lookup. Friday stays in the history.</dd>
          </div>
          <div>
            <dt>Local storage</dt>
            <dd>By default, Teresis saves facts in SQLite without calling a model. Your agent uses tokens when it reads a fact and may send it to its model provider.</dd>
          </div>
        </dl>
      </div>
    </section>
  );
}

const METHODS = ['Hermes Agent', 'MCP clients', 'Try with uv'] as const;

function Install() {
  const [method, setMethod] = useState<typeof METHODS[number]>('Hermes Agent');
  const [skipTurns, setSkipTurns] = useState(false);
  const [interactive, setInteractive] = useState(false);
  useEffect(() => setInteractive(true), []);
  const commands = {
    'Hermes Agent': [INSTALL, `teresis hermes install --activate --profile default${skipTurns ? ' --no-capture-turns' : ''}`, 'hermes --profile default memory status'],
    'MCP clients': [INSTALL, SETUP_MCP, 'teresis doctor --proof'],
    'Try with uv': [PRACTICE],
  }[method];

  return (
    <section className="section scene install" id="install" aria-labelledby="install-title">
      <div className="wrap">
        <div className="scene__say">
          <h2 id="install-title">Install Teresis</h2>
          <p>Free on macOS and Linux. <a className="link" href="https://docs.astral.sh/uv/">Get uv</a></p>
        </div>
        <div className="terminal">
          <div className="terminal__bar">
            <div className="methods" role="group" aria-label="Installation method">
              {METHODS.map((name) => (
                <button key={name} type="button" onClick={() => setMethod(name)} aria-pressed={name === method} aria-label={name}>
                  {name === 'Hermes Agent' ? <>Hermes<span> Agent</span></> : name}
                </button>
              ))}
            </div>
            <div className="terminal__tools">
              <noscript>Hermes Agent</noscript>
              <span>{commands.length === 1 ? '1 command' : `${commands.length} commands`}</span>
              <CopyButton key={commands.join()} text={commands.join('\n')} label="Copy the install commands" />
            </div>
          </div>
          <div className="terminal__steps" aria-live="polite" aria-atomic="true">
            <pre><code>{commands.map((line) => <span key={line}>{line.split(' ').map((word, index) => <Fragment key={index}>{index > 0 && ' '}<span>{word}</span></Fragment>)}</span>)}</code></pre>
            {method === 'Try with uv' && (
              <p>In the Atlas practice project, ask “Where do we meet?” Open the source to see how the plan changed.</p>
            )}
          </div>
          <div className="terminal__footer">
            {method === 'Hermes Agent' ? (
              <label className="capture">
                <input type="checkbox" checked={skipTurns} disabled={!interactive} onChange={(event) => setSkipTurns(event.target.checked)} />
                Turn off conversation capture
              </label>
            ) : method === 'MCP clients' ? (
              <p>Restart the clients after setup.</p>
            ) : <p>Your own database stays closed.</p>}
          </div>
        </div>
      </div>
      <div className="wrap install__notes">
        {method === 'Hermes Agent' ? (
          <>
            <p>Put the uv tools directory on your PATH. Look for <code className="nowrap">Provider: teresis</code>, then start a new session.</p>
            <p>{skipTurns ? 'Teresis will skip future conversation capture. Existing records stay in place.' : 'A fresh install saves conversations locally by default.'}{!interactive && <> To stop future capture, add <code>--no-capture-turns</code> to the second command.</>}</p>
          </>
        ) : method === 'MCP clients' ? (
          <p>The setup command lists Claude Code, Codex and Cursor. Keep only the clients you use. Then <a className="link" href={`${BASE}claude-code-codex-shared-memory`}>test a shared fact</a>.</p>
        ) : (
          <p>Studio opens a temporary project. Practice changes disappear when you stop Studio.</p>
        )}
        <p>Using a Python virtual environment? Run <code className="nowrap">{PIP_INSTALL}</code>. <a className="link" href={RELEASE.pypi}>View Teresis on PyPI</a></p>
      </div>
    </section>
  );
}

function Questions() {
  return (
    <section className="section questions" id="questions" aria-labelledby="questions-title">
      <div className="wrap">
        <div className="grid">
          <div className="questions__head span-5">
            <h2 id="questions-title">Questions</h2>
            <a className="link" href={`${BASE}questions`}>Read all {FAQ.length} questions</a>
          </div>
          <div className="folds span-7">
            {HOME_FAQ.map((item, index) => (
              <details className="fold" key={item.q} open={index === 0}>
                <summary><h3>{item.q}</h3></summary>
                <p><Inline text={item.a} /></p>
              </details>
            ))}
          </div>
        </div>
      </div>
    </section>
  );
}

function Closing({flowers}: Pick<ReturnType<typeof useGarden>, 'flowers'>) {
  return (
    <footer className="closing" id="contact" aria-labelledby="close-title">
      <div className="wrap">
        <div className="closing__say">
          {flowers.length > 0 && <Garden flowers={flowers} />}
          <h2 id="close-title">
            {flowers.length === 0 ? 'Keep your next decision.'
              : flowers.length === 1 ? 'Your flower is still here.' : 'Your flowers are still here.'}
          </h2>
          <a className="btn btn--primary" href="#install">Install Teresis</a>
        </div>
        <FooterLinks home />
      </div>
    </footer>
  );
}

export function App() {
  const garden = useGarden();
  useEffect(() => {
    window.dispatchEvent(new Event('teresis:hydrated'));
  }, []);

  return (
    <>
      <SiteNav home />
      <main id="top">
        <Opening {...garden} />
        <MemoryDemo />
        <WhatIs />
        <Keeps />
        <Shared />
        <Studio />
        <Release />
        <Proof />
        <Install />
        <Questions />
      </main>
      <Closing flowers={garden.flowers} />
    </>
  );
}
