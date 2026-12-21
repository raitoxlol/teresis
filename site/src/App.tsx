import {useEffect, useState, type CSSProperties} from 'react';
import {FAQ, HOME_FAQ, WHAT_IS} from './content';
import {GITHUB, INSTALL, PIP_INSTALL, PYPI, RELEASE, SETUP_MCP, UVX} from './data';
import {MemoryDemo} from './MemoryDemo';
import {useMeadow} from './MeadowArt';
import {Ornament} from './Ornament';
import {artBase, BASE, CopyButton, FooterLinks, Inline, seasonal, seasonKey, SiteNav} from './Shell';

const screens = (h: number, hm = h) => ({'--h': h, '--hm': hm}) as CSSProperties;
const DEMO = `${UVX}@${RELEASE.version.slice(1)} demo`;

function Hero({winter, switchSeason}: {winter: boolean; switchSeason: () => void}) {
  const meadow = useMeadow('hero', winter);
  return (
    <section className="hero hero--centred" id="hero" aria-labelledby="hero-title" data-winter={winter || undefined} data-enter style={screens(1)}>
      {meadow.layer}
      <div className="wrap">
        <div className="hero-text">
          <div className="hero__c">
            <h1 id="hero-title" data-enter-whole>Hermes Agent <em>remembers.</em>{!winter && meadow.butterfly}</h1>
            <p className="hero__lead">Teresis learns your preferences, remembers corrections and elaborates on past decisions. It cites notes saved locally in SQLite.</p>
            <div className="btn-row">
              <a className="btn btn--primary" href="#install">Install Teresis</a>
              <a className="btn btn--secondary" href="#release">New in {RELEASE.version.slice(1)}</a>
            </div>
          </div>
        </div>
        <div role="group" aria-label="Meadow controls">
          {meadow.plant}
          <div className="meadow-settings">
            {seasonal && <button type="button" className="season" role="switch" aria-checked={winter} onClick={switchSeason}>Christmas</button>}
            {meadow.pause}
          </div>
        </div>
      </div>
    </section>
  );
}

function Release({winter}: {winter: boolean}) {
  return (
    <section id="release" className="section" aria-labelledby="release-title">
      <div className="wrap">
        <div className="grid">
          <div className="span-5 release-copy">
            <a className="link release-label" href={RELEASE.url}>Release notes · {RELEASE.version}</a>
            <h2 id="release-title">Catch a change <em>before you save.</em></h2>
            <p>Your agent drafts a reminder for Friday. The meeting moves to Saturday. Teresis shows the agent which note changed.</p>
            <p>Try it with temporary data. The <a className="link" href={`${GITHUB}/blob/main/docs/agent-engine.md`}>optional C++ engine</a> also blocks the old reminder and accepts the corrected one.</p>
            <div className="release-demo">
              <code>{DEMO}</code>
              <CopyButton text={DEMO} label="Copy the meeting demo command" />
            </div>
          </div>
          <div className="span-7 release-film">
            <video controls playsInline preload="none" width="1920" height="1080" aria-label="Teresis 0.7 in 33 seconds" poster={`${BASE}release/${winter ? 'winter-' : ''}north-pier.webp`} src={`${BASE}release/teresis-0.7.0.mp4`}>
              <track kind="captions" srcLang="en" label="English" src={`${BASE}release/teresis-0.7.0.vtt`} />
            </video>
            <div className="release-tools">
              <details>
                <summary>Studio 0.7 walkthrough · 33s · Transcript</summary>
                <p>Friday or Saturday? In Studio, compare the Atlas project with its saved checkpoint. One meeting changed. Ask “Where do we meet?” and open the cited record. Friday at 9 am was replaced by Saturday at 10 am at North Pier.</p>
                <p>On 20,000 synthetic records, the same seven timeline results took 38.10 ms in 0.6.5 and 0.41 ms in 0.7.0. These are medians of seven runs. Try the practice project with <code>teresis ui --demo</code>.</p>
              </details>
              <a className="link" href={`${BASE}release/teresis-0.7.0.mp4`} download>Download MP4</a>
            </div>
          </div>
        </div>
        <WhatIs />
      </div>
    </section>
  );
}

function WhatIs() {
  return (
    <div id="what-is" className="grid">
      <h3 className="span-5" id="what-is-title">{WHAT_IS.q}</h3>
      <div className="span-7 measure t-lead">
        <p>{WHAT_IS.a}</p>
        <p className="what-is__install">Upgrading? Keep your SQLite file. <a className="link" href={`${GITHUB}#upgrading-to-08`}>Upgrade instructions</a></p>
      </div>
    </div>
  );
}

function sources(winter: boolean, name: string, sizes: string) {
  const src = `${artBase(winter)}${name}`;
  return {src: `${src}.webp`, srcSet: `${src}-640.webp 640w, ${src}.webp ${name === 'still-faq' ? 753 : 1200}w`, sizes};
}

const CARD_SIZE = '(max-width: 639px) 90vw, (max-width: 1023px) 44vw, 411px';

function Keeps({winter}: {winter: boolean}) {
  return (
    <section className="section keeps" id="local" data-moment="letters-assemble" aria-labelledby="keeps-title" style={screens(1, 2)}>
      <div className="wrap">
        <h2 className="mo-la__type" id="keeps-title">Tell Hermes once.</h2>
        <div className="grid">
          <article className="keep span-4">
            <div className="keep__art" aria-hidden="true">
              <img className="keep__ground" {...sources(winter, 'backdrop-day', CARD_SIZE)} alt="" width="1200" height="1200" loading="lazy" />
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
          <article className="keep span-4">
            <div className="keep__art" aria-hidden="true">
              <img className="keep__ground" {...sources(winter, 'backdrop-dusk', CARD_SIZE)} alt="" width="1200" height="1200" loading="lazy" />
              <Ornament kind="star" />
              <ul className="scopes">
                <li><code>MEMORY.md</code><b>imported</b></li>
                <li><code>USER.md</code><b>imported</b></li>
              </ul>
            </div>
            <h3>Keep your Hermes notes</h3>
            <p>A fresh CLI install copies MEMORY.md and USER.md on activation. Both originals stay in place. <a className="link" href={`${BASE}hermes-agent-memory`}>Control what gets saved</a></p>
          </article>
          <article className="keep span-4">
            <div className="keep__art" aria-hidden="true">
              <img className="keep__ground" {...sources(winter, 'backdrop-night', CARD_SIZE)} alt="" width="1200" height="1200" loading="lazy" />
              <Ornament kind="drop" />
              <div className="zero"><b>0</b><span>LLM calls to save a fact</span></div>
            </div>
            <h3>Local memory in SQLite</h3>
            <p>By default, saving a fact needs no model. Your agent uses tokens when it reads the fact.</p>
          </article>
        </div>
        <p className="keeps__proof" id="benchmarks">
          Teresis found a supporting passage in the top five results for 69.3% of 1,536 LoCoMo questions with no model.
          {' '}<a className="link" href={`${BASE}benchmarks`}>See the benchmarks</a>
        </p>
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
    'Try with uv': [DEMO],
  }[method];

  return (
    <section className="section install" id="install" aria-labelledby="install-title">
      <div className="wrap">
        <div className="grid">
          <div className="install__text span-5">
            <h2 id="install-title">Install <em>Teresis.</em></h2>
            <p>Teresis costs $0 on macOS and Linux. Your agent’s model may cost extra.</p>
            <div className="methods" role="group" aria-label="Installation method">
              {METHODS.map((name) => (
                <button key={name} type="button" onClick={() => setMethod(name)} aria-pressed={name === method}>{name}</button>
              ))}
            </div>
            {method === 'Hermes Agent' ? (
              <>
                <p>Install with <a className="link" href="https://docs.astral.sh/uv/">uv</a> and put its tools directory on your PATH. Look for <code className="nowrap">Provider: teresis</code>, then start a new session.</p>
                <p>First-time setup saves new Hermes messages locally. You can choose separately whether to index older chats.</p>
                {interactive ? (
                  <label className="capture">
                    <input type="checkbox" checked={skipTurns} onChange={(event) => setSkipTurns(event.target.checked)} />
                    Skip saving future messages in Teresis
                  </label>
                ) : (
                  <p>To stop future capture, add <code>--no-capture-turns</code> to the second command.</p>
                )}
              </>
            ) : method === 'MCP clients' ? (
              <p>Use uv to install the CLI and connect Claude Code, Codex and Cursor on this machine. Restart the clients, then <a className="link" href={`${BASE}claude-code-codex-shared-memory`}>test a shared fact</a>.</p>
            ) : (
              <p>Run the meeting demo with uv. It checks two temporary notes and leaves your own data alone. To see why the meeting moved, open <code>teresis ui --demo</code> with the installed CLI and search Sessions for “Friday”.</p>
            )}
            <p><a className="link" href={PYPI}>Teresis on PyPI</a> · <a className="link" href={`${GITHUB}#upgrading-to-08`}>Upgrade to 0.8</a></p>
            <p>Using a Python virtual environment? Run <code>{PIP_INSTALL}</code>.</p>
          </div>
          <div className="plot span-7">
            <span className="lights" aria-hidden="true" />
            <img className="plot__ground" {...sources(winter, 'backdrop-dusk', '(max-width: 1023px) 90vw, 736px')} alt="" width="1200" height="1200" loading="lazy" />
            <div className="terminal">
              <div className="terminal__bar">
                <span>Terminal</span>
                <CopyButton key={commands.join()} text={commands.join('\n')} label="Copy the install commands" />
              </div>
              <pre aria-live="polite"><code>{commands.map((line) => <span key={line}>{line}</span>)}</code></pre>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}

function Questions({winter}: {winter: boolean}) {
  return (
    <section className="section questions" id="questions" aria-labelledby="questions-title" style={screens(1, 2)}>
      <div className="wrap">
        <div className="grid">
          <div className="questions__head span-5">
            <h2 id="questions-title">Questions about <em>Teresis.</em></h2>
            <a className="link" href={`${BASE}questions`}>Read all {FAQ.length} questions</a>
            <img {...sources(winter, 'still-faq', '(max-width: 1023px) 90vw, 519px')} alt="" width="753" height="595" loading="lazy" />
          </div>
          <div className="faq span-7">
            {HOME_FAQ.map((item) => <div className="faq__item" key={item.q}><h3>{item.q}</h3><p><Inline text={item.a} /></p></div>)}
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
        <Hero winter={winter} switchSeason={switchSeason} />
        <Release winter={winter} />
        <MemoryDemo winter={winter} />
        <Keeps winter={winter} />
        <Install winter={winter} />
        <Questions winter={winter} />
      </main>
      <Closing winter={winter} />
    </>
  );
}
