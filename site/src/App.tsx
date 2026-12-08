import {useEffect, useState, type CSSProperties, type FormEvent} from 'react';
import {FAQ, HOME_FAQ} from './content';
import {RELEASE} from './data';
import {useMeadow} from './MeadowArt';
import {BASE, CopyButton, FooterLinks, Inline, SiteNav} from './Shell';

const screens = (h: number, hm = h) => ({'--h': h, '--hm': hm}) as CSSProperties;

const INSTALL_CODE = 'brew install raitoxlol/tap/teresis\nteresis setup\nteresis doctor --proof';
const HERMES_CODE = 'teresis hermes install --activate --profile default';
const UVX_CODE = 'uvx --from git+https://github.com/raitoxlol/teresis teresis --help';

function Hero() {
  const meadow = useMeadow('hero');
  return (
    <section className="hero hero--centred" id="hero" aria-labelledby="hero-title" data-enter style={screens(1)}>
      {meadow.layer}
      <div className="wrap">
        <div className="hero-text">
          <div className="hero__c">
            <h1 id="hero-title">Memory for your AI agents</h1>
            <p className="hero__lead">Tell Claude Code, Codex, Hermes or Cursor something once. Teresis keeps it in one file on your computer, and all of them remember. Free on macOS and Linux.</p>
            <div className="btn-row">
              <a className="btn btn--primary" href="#install">Install Teresis</a>
              <a className="btn btn--secondary" href="#how">See how it works</a>
            </div>
          </div>
        </div>
        {meadow.pause}
      </div>
    </section>
  );
}

// A small live demo. Nothing leaves the browser: the visitor's fact is kept in localStorage, so a
// return visit still shows it.
const FACT_KEY = 'teresis.fact.v2';

function Agent({icon, name, children, order}: {icon: string; name: string; children: React.ReactNode; order: number}) {
  return (
    <article className="agent" style={{'--order': order} as CSSProperties}>
      <div className="agent__bar">
        <img loading="lazy" src={icon} alt="" width="22" height="22" />
        <h3>{name}</h3>
      </div>
      <div className="agent__body">{children}</div>
    </article>
  );
}

function Share() {
  const [fact, setFact] = useState('');
  const [draft, setDraft] = useState('');
  const [run, setRun] = useState(0);

  useEffect(() => {
    try {
      setFact(window.localStorage.getItem(FACT_KEY)?.slice(0, 60) ?? '');
    } catch {
      // storage can be refused; the demo works without it
    }
  }, []);

  function tell(event: FormEvent) {
    event.preventDefault();
    const clean = draft.replace(/\s+/g, ' ').trim().slice(0, 60);
    if (!clean) return;
    setFact(clean);
    setDraft('');
    setRun((count) => count + 1);
    try {
      window.localStorage.setItem(FACT_KEY, clean);
    } catch {
      // kept for this visit only
    }
  }

  const said = fact || 'I use Neovim now';

  return (
    <section className="section share" id="how" aria-labelledby="how-title" style={screens(1, 2)}>
      <div className="wrap">
        <div className="share__head">
          <h2 id="how-title">Your agents share one memory</h2>
          <form className="share__form" onSubmit={tell} noValidate>
            <label htmlFor="share-fact">Try it with a fact of your own</label>
            <div>
              <input id="share-fact" value={draft} onChange={(event) => setDraft(event.target.value)} maxLength={60} autoComplete="off" />
              <button className="btn btn--secondary" type="submit">Add the fact</button>
            </div>
            <p className="sr-only" role="status">{run > 0 && `Added to the demo memory: ${fact}`}</p>
          </form>
        </div>
        <div className="stage ui">
          <img className="stage__ground" src={`${BASE}art/still-stage.webp`} alt="" width="1680" height="735" loading="lazy" />
          <div className="share__row" key={run} data-run={run || undefined}>
          <Agent icon={`${BASE}assets/icons/claude-code.svg`} name="Claude Code" order={0}>
            <p className="bubble bubble--you">{said}</p>
            <p className="bubble">Saved. I will remember that.</p>
          </Agent>
          <Agent icon={`${BASE}logos/teresis-mark.svg`} name="Teresis memory" order={1}>
            <ul className="facts" aria-live="polite">
              <li><span>{said}</span><b>current</b></li>
              {fact && <li><span>I use Neovim now</span><b>current</b></li>}
              <li className="is-old"><span>I use VS Code</span><b>replaced</b></li>
            </ul>
          </Agent>
          <Agent icon={`${BASE}assets/icons/codex.svg`} name="Codex, a week later" order={2}>
            <p className="bubble bubble--you">{fact ? 'What did I tell Claude?' : 'Which editor do I use?'}</p>
            <p className="bubble">{fact ? `You told it: “${fact}”` : 'Neovim. You moved from VS Code.'}</p>
          </Agent>
          </div>
        </div>
        <ul className="also">
          <li>Also works with</li>
          <li><img loading="lazy" src={`${BASE}assets/icons/cursor.svg`} alt="" width="20" height="20" />Cursor</li>
          <li><img loading="lazy" src={`${BASE}assets/icons/hermes-agent.svg`} alt="" width="22" height="22" />Hermes Agent</li>
          <li><img loading="lazy" src={`${BASE}assets/icons/mcp.svg`} alt="" width="20" height="20" />any MCP client</li>
        </ul>
      </div>
    </section>
  );
}

function Keeps() {
  return (
    <section className="section keeps g2" id="local" data-moment="letters-assemble" aria-labelledby="keeps-title" style={screens(2)}>
      <div className="wrap">
        <div className="group keeps__say">
          <h2 className="mo-la__type" id="keeps-title">Tell your agents once</h2>
          <p className="mo-la__sub">A new session, another agent or next month: the fact is still there, and the version it replaced stays in its history.</p>
          <p className="keeps__proof" id="benchmarks">
            In a test of 1,536 questions, Teresis with no AI model had the right passage in its top five results 70% of the time. Mem0’s open-source hybrid search managed 56%.
            {' '}<a className="link" href={`${BASE}benchmarks`}>See the benchmarks</a>
          </p>
        </div>
        <div className="grid">
          <article className="keep span-4">
            <div className="keep__art" aria-hidden="true">
              <img className="keep__ground" src={`${BASE}art/still-left.webp`} alt="" width="753" height="840" loading="lazy" />
              <div className="file"><img loading="lazy" src={`${BASE}logos/teresis-mark.svg`} alt="" width="46" height="40" /><code>memory.db</code></div>
            </div>
            <h3>One memory file</h3>
            <p>Your memory is a single SQLite file. There is no server to run, no account and no API key.</p>
          </article>
          <article className="keep span-4">
            <div className="keep__art" aria-hidden="true">
              <img className="keep__ground" src={`${BASE}art/still-field.webp`} alt="" width="753" height="840" loading="lazy" />
              <div className="zero"><b>0</b><span>AI calls to save a fact</span></div>
            </div>
            <h3>Saving to memory</h3>
            <p>Plain rules on your machine do the writing, so remembering never spends a token.</p>
          </article>
          <article className="keep span-4">
            <div className="keep__art" aria-hidden="true">
              <img className="keep__ground" src={`${BASE}art/still-right.webp`} alt="" width="753" height="840" loading="lazy" />
              <ul className="scopes">
                <li><code>user</code><b>read</b></li>
                <li><code>project/atlas</code><b>read</b></li>
                <li className="is-old"><code>project/helios</code><b>hidden</b></li>
              </ul>
            </div>
            <h3>Memory per project</h3>
            <p>An agent in one project sees your preferences and that project, never another one.</p>
          </article>
        </div>
      </div>
    </section>
  );
}

function Install() {
  return (
    <section className="section install" id="install" aria-labelledby="install-title" style={screens(1, 1)}>
      <div className="wrap">
        <div className="grid">
          <div className="install__text span-5">
            <h2 id="install-title">Install Teresis</h2>
            <p>Three lines on macOS or Linux. Setup connects Claude Code, Codex and Cursor to the same file, and the last line proves it works.</p>
            <dl>
              <dt>Using Hermes Agent</dt>
              <dd><pre><code>{HERMES_CODE}</code></pre></dd>
              <dt>Without Homebrew</dt>
              <dd><pre><code>{UVX_CODE}</code></pre></dd>
            </dl>
            <p><a className="link" href={RELEASE.url} target="_blank" rel="noopener noreferrer">Release notes for {RELEASE.version}</a></p>
          </div>
          <div className="terminal span-7">
            <div className="terminal__bar"><span>Terminal</span><CopyButton text={INSTALL_CODE} label="Copy the install commands" /></div>
            <pre><code>{INSTALL_CODE.split('\n').map((line) => <span key={line}>{line}</span>)}</code></pre>
            <img src={`${BASE}art/still-grass.webp`} alt="" width="1400" height="406" loading="lazy" />
          </div>
        </div>
      </div>
    </section>
  );
}

function Questions() {
  const shown = HOME_FAQ.map((question) => FAQ.find((item) => item.q === question)!);
  return (
    <section className="section questions" id="questions" aria-labelledby="questions-title" style={screens(1, 2)}>
      <div className="wrap">
        <div className="grid">
          <div className="questions__head span-5">
            <h2 id="questions-title">Questions about Teresis</h2>
            <a className="link" href={`${BASE}questions`}>Read all {FAQ.length} questions</a>
            <img src={`${BASE}art/still-faq.webp`} alt="" width="753" height="595" loading="lazy" />
          </div>
          <div className="faq span-7">
            {shown.map((item) => <div className="faq__item" key={item.q}><h3>{item.q}</h3><p><Inline text={item.a} /></p></div>)}
          </div>
        </div>
      </div>
    </section>
  );
}

function Closing() {
  const meadow = useMeadow('close');
  return (
    <footer className="closing" id="contact" aria-labelledby="close-title">
      {meadow.layer}
      <div className="wrap">
        <div className="closing__say">
          <h2 id="close-title">Give your agents a memory</h2>
          <a className="btn btn--primary" href="#install">Install Teresis</a>
          {meadow.pause}
        </div>
        <FooterLinks home />
      </div>
    </footer>
  );
}

export function App() {
  useEffect(() => {
    window.dispatchEvent(new Event('teresis:hydrated'));
  }, []);

  return (
    <>
      <SiteNav home />
      <main id="top">
        <Hero />
        <Share />
        <Keeps />
        <Install />
        <Questions />
      </main>
      <Closing />
    </>
  );
}
