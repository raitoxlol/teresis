import {Fragment, useEffect, useRef, useState, type CSSProperties} from 'react';
import {FAQ, HOME_FAQ, WHAT_IS} from './content';
import {INSTALL, LOCOMO_ROWS, PIP_INSTALL, RELEASE, SETUP_MCP, UVX} from './data';
import {MemoryDemo} from './MemoryDemo';
import {useMeadow} from './MeadowArt';
import {PETALS} from './lotus';
import {Ornament} from './Ornament';
import {artBase, BASE, CopyButton, FooterLinks, Inline, seasonal, seasonKey, SiteNav} from './Shell';


function Opening({winter, switchSeason}: {winter: boolean; switchSeason: () => void}) {
  const meadow = useMeadow('hero', winter);
  return (
    <section className="opening" id="hero" aria-labelledby="hero-title" data-winter={winter || undefined}>
      {meadow.layer}
      <h1 className="opening__title" id="hero-title">
        <span className="opening__agent">Hermes Agent{!winter && meadow.butterfly}</span>{' '}
        <em className="opening__word"><span>remembers.</span></em>
      </h1>
      <div className="opening__side">
        <p>Teresis saves your preferences, corrections and decisions in one local SQLite file.</p>
        <div className="btn-row">
          <a className="btn btn--primary" href="#install">Install Teresis</a>
          <a className="btn btn--secondary" href="#release">New in {RELEASE.version.slice(1)}</a>
        </div>
      </div>
      <div className="opening__controls" role="group" aria-label="Meadow controls">
        {meadow.plant}
        <div className="meadow-settings">
          {seasonal && <button type="button" className="season" role="switch" aria-checked={winter} onClick={switchSeason}>Christmas</button>}
          {meadow.pause}
        </div>
      </div>
    </section>
  );
}

function WhatIs() {
  const [first, ...rest] = WHAT_IS.a.split(/(?<=\.) /);
  return (
    <section className="section what" id="what-is" aria-labelledby="what-is-title">
      <div className="wrap">
        <h2 id="what-is-title">What is <em>Teresis?</em></h2>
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

// A string of lights between two agents. The curve and the lamps share one formula.
const LAMPS = Array.from({length: 11}, (_, i) => i / 10);
const sag = (t: number) => 38 + 96 * t * (1 - t);

function Shared({winter}: {winter: boolean}) {
  return (
    <section className="section scene scene--deep" id="shared" aria-labelledby="shared-title">
      <img className="scene__sky" src={`${artBase(winter)}backdrop-night-wide.webp`} alt="" width="2000" height="900" loading="lazy" />
      <div className="wrap">
        <div className="scene__say">
          <h2 id="shared-title">Tell Claude Code. <em>Ask Codex.</em></h2>
          <p>Claude Code, Codex and Cursor can share one local file over MCP. Hermes keeps a file for each profile unless you choose to share one.</p>
          <a className="link" href={`${BASE}claude-code-codex-shared-memory`}>Share memory between agents</a>
        </div>
        <ol className="relay planted" aria-label="Example of a fact shared between two agents">
          <li className="relay__card">
            <p className="relay__who"><img src={`${BASE}assets/icons/claude-code.svg`} alt="" width="26" height="26" loading="lazy" />Claude Code</p>
            <p className="bubble bubble--you">Atlas moved to PostgreSQL 16.</p>
          </li>
          <li className="relay__file">
            <svg className="relay__wire" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
              <path d={`M0 38 ${LAMPS.map((t) => `L${t * 100} ${sag(t)}`).join(' ')}`} fill="none" stroke="#d9af5b" strokeWidth="2" vectorEffect="non-scaling-stroke" />
            </svg>
            {LAMPS.slice(1, -1).map((t, i) => <i className="lamp" key={t} style={{left: `${t * 100}%`, top: `${sag(t)}%`, '--i': i} as CSSProperties} aria-hidden="true" />)}
            <p className="relay__chip"><img src={`${BASE}logos/teresis-mark.svg`} alt="" width="22" height="22" loading="lazy" /><code>memory.db</code></p>
          </li>
          <li className="relay__card">
            <p className="relay__who"><img src={`${BASE}assets/icons/codex.svg`} alt="" width="26" height="26" loading="lazy" />Codex</p>
            <p className="bubble bubble--you">What database does Atlas use?</p>
            <p className="bubble">PostgreSQL 16.</p>
          </li>
        </ol>
      </div>
    </section>
  );
}

const PRACTICE = `${UVX} ui --demo`;

function Studio() {
  return (
    <section className="section studio" id="studio" aria-labelledby="studio-title">
      <div className="wrap">
        <div className="scene__say">
          <h2 id="studio-title">Read what your agents <em>wrote down.</em></h2>
          <p>Teresis Studio runs locally in your browser. Check a note’s source and fix mistakes. Try a practice project with uv.</p>
          <div className="studio__command">
            <code>{PRACTICE}</code>
            <CopyButton text={PRACTICE} label="Copy the Studio practice command" />
          </div>
        </div>
        <picture className="studio__shot">
          <source media="(max-width: 700px)" srcSet={`${BASE}studio/studio-phone.webp`} width="960" height="731" />
          <img className="planted" src={`${BASE}studio/studio.webp`} width="2000" height="1112" loading="lazy"
            alt="Teresis Studio showing the Atlas practice project: pinned and recent notes with their dates, and a saved checkpoint called before-fieldwork." />
        </picture>
      </div>
    </section>
  );
}

function Release({winter}: {winter: boolean}) {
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
            poster={`${BASE}release/${winter ? 'winter-' : ''}north-pier.webp`} src={`${BASE}release/teresis-0.7.0.mp4`}>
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
          <h2 id="release-title">Checkpoints for <em>project memory.</em></h2>
          <div>
            <p>Save a checkpoint before you step away. When you return, see what changed, check the source and review another agent’s draft.</p>
            <p>Teresis {RELEASE.version.slice(1)} lets you try changes on a separate memory branch. Review the differences before you merge.</p>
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
          <h2 id="proof-title">Find a note <em>without a model.</em></h2>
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

function sources(winter: boolean, name: string, sizes: string) {
  const src = `${artBase(winter)}${name}`;
  return {src: `${src}.webp`, srcSet: `${src}-640.webp 640w, ${src}.webp ${name === 'still-faq' ? 753 : 1200}w`, sizes};
}

function Keeps({winter}: {winter: boolean}) {
  return (
    <section className="section keeps" id="local" data-moment="letters-assemble" aria-labelledby="keeps-title">
      <div className="wrap">
        <h2 className="mo-la__type" id="keeps-title">Tell Hermes once.</h2>
        <div className="keeps__grid">
          <article className="keep keep--lead">
            <div className="keep__art" aria-hidden="true">
              <img className="keep__ground" {...sources(winter, 'backdrop-day', '(max-width: 1023px) 90vw, 735px')} alt="" width="1200" height="1200" loading="lazy" />
              <Ornament kind="ball" />
              <div className="recall">
                <p className="bubble bubble--you">Open my config</p>
                <ul className="facts">
                  <li><span>I use Neovim now</span><b>recalled</b></li>
                </ul>
              </div>
            </div>
            <h3>What Hermes recalls</h3>
            <p>Teresis finds relevant facts from earlier sessions before Hermes answers your message.</p>
          </article>
          <article className="keep">
            <div className="keep__art" aria-hidden="true">
              <img className="keep__ground" {...sources(winter, 'backdrop-dusk', '(max-width: 1023px) 90vw, 520px')} alt="" width="1200" height="1200" loading="lazy" />
              <Ornament kind="star" />
              <ul className="scopes">
                <li><code>MEMORY.md</code><b>imported</b></li>
                <li><code>USER.md</code><b>imported</b></li>
              </ul>
            </div>
            <h3>Keep your Hermes notes</h3>
            <p>A fresh CLI install copies both files when you activate it. The originals stay in place. <a className="link" href={`${BASE}hermes-agent-memory`}>Control what gets saved</a></p>
          </article>
          <article className="keep">
            <div className="keep__art" aria-hidden="true">
              <img className="keep__ground" {...sources(winter, 'backdrop-night', '(max-width: 1023px) 90vw, 520px')} alt="" width="1200" height="1200" loading="lazy" />
              <Ornament kind="drop" />
              <div className="zero"><b>0</b><span>LLM calls to save a fact</span></div>
            </div>
            <h3>Local memory in SQLite</h3>
            <p>By default, saving a fact needs no model. Your agent uses tokens when it reads the fact.</p>
          </article>
        </div>
      </div>
    </section>
  );
}

const METHODS = ['Hermes Agent', 'MCP clients', 'Try with uv'] as const;

function Install({winter}: {winter: boolean}) {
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
    <>
    <section className="section scene scene--deep install" id="install" aria-labelledby="install-title">
      <span className="lights" aria-hidden="true" />
      <img className="scene__sky" src={`${artBase(winter)}backdrop-dusk-wide.webp`} alt="" width="2000" height="900" loading="lazy" />
      <div className="wrap">
        <div className="scene__say">
          <h2 id="install-title">Install <em>Teresis.</em></h2>
          <p>$0 on macOS and Linux. Your agent’s model may cost extra.</p>
        </div>
          <div className="terminal planted">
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
    </section>
    <div className="wrap install__notes">
          {method === 'Hermes Agent' ? (
            <>
              <p>Install with <a className="link" href="https://docs.astral.sh/uv/">uv</a> and put its tools directory on your PATH. Look for <code className="nowrap">Provider: teresis</code>, then start a new session.</p>
              <p>A fresh install saves conversations locally by default.{!interactive && <> To stop future capture, add <code>--no-capture-turns</code> to the second command.</>}</p>
            </>
          ) : method === 'MCP clients' ? (
            <p>Use <a className="link" href="https://docs.astral.sh/uv/">uv</a> to connect Claude Code, Codex and Cursor on this machine. Then <a className="link" href={`${BASE}claude-code-codex-shared-memory`}>test a shared fact</a>.</p>
          ) : (
            <p>Run Studio with <a className="link" href="https://docs.astral.sh/uv/">uv</a> in a temporary project. Practice changes disappear when you stop Studio.</p>
          )}
          <p>Using a Python virtual environment? Run <code className="nowrap">{PIP_INSTALL}</code>. <a className="link" href={RELEASE.pypi}>View Teresis on PyPI</a></p>
    </div>
    </>
  );
}

function Questions({winter}: {winter: boolean}) {
  return (
    <section className="section questions" id="questions" aria-labelledby="questions-title" >
      <div className="wrap">
        <div className="grid">
          <div className="questions__head span-5">
            <h2 id="questions-title">Questions about <em>Teresis.</em></h2>
            <a className="link" href={`${BASE}questions`}>Read all {FAQ.length} questions</a>
            <img {...sources(winter, 'still-faq', '(max-width: 1023px) 90vw, 519px')} alt="" width="753" height="595" loading="lazy" />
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

function Closing({winter}: {winter: boolean}) {
  const meadow = useMeadow('close', winter);
  const keepsake = winter ? 'star' : 'flower';
  return (
    <footer className="closing" id="contact" aria-labelledby="close-title">
      {meadow.layer}
      <div className="garland" aria-hidden="true" />
      <div className="wrap">
        <div className="closing__say">
          <h2 id="close-title">
            {meadow.count === 0 ? <>Give Hermes a <em>longer memory.</em></>
              : meadow.count === 1 ? <>Your {keepsake} is <em>still here.</em></>
              : <>Your {keepsake}s are <em>still here.</em></>}
          </h2>
          <a className="btn btn--primary" href="#install">Install Teresis</a>
          {meadow.pause}
        </div>
        <FooterLinks home />
      </div>
    </footer>
  );
}

export function App() {
  const [winter, setWinter] = useState(seasonal);
  function switchSeason() {
    setWinter(!winter);
    try {
      sessionStorage.setItem(seasonKey, winter ? 'default' : 'winter');
    } catch {
      // Storage is optional; the switch still works on this page.
    }
  }
  // One attribute carries the garland, ornaments and berry red on every page.
  useEffect(() => {
    document.documentElement.toggleAttribute('data-christmas', winter);
  }, [winter]);
  useEffect(() => {
    try {
      if (sessionStorage.getItem(seasonKey) === 'default') setWinter(false);
    } catch {
      // Keep the prerendered season.
    }
    window.dispatchEvent(new Event('teresis:hydrated'));
  }, []);

  return (
    <>
      <SiteNav home />
      <main id="top">
        <Opening winter={winter} switchSeason={switchSeason} />
        <MemoryDemo winter={winter} />
        <WhatIs />
        <Keeps winter={winter} />
        <Shared winter={winter} />
        <Studio />
        <Release winter={winter} />
        <Proof />
        <Install winter={winter} />
        <Questions winter={winter} />
      </main>
      <Closing winter={winter} />
    </>
  );
}
