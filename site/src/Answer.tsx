import type {AnswerPageData} from './answers';

const BASE = import.meta.env.BASE_URL;
const GITHUB = 'https://github.com/raitoxlol/teresis';

function href(target: string) {
  return /^https?:/.test(target) ? target : `${BASE}${target}`;
}

function external(target: string) {
  return /^https?:/.test(target) ? {target: '_blank', rel: 'noopener noreferrer'} : {};
}

/** Renders `code` spans written with backticks; everything else is plain text. */
function Inline({text}: {text: string}) {
  const parts = text.split('`');
  return <>{parts.map((part, index) => (index % 2 ? <code key={index}>{part}</code> : part))}</>;
}

// Real CLI output prints "[fact · scope]". system.js flags any bracketed text node as a leftover
// placeholder, so the opening bracket goes in its own element, as cli() does on the home page.
function cli(line: string) {
  const bracket = line.indexOf('[');
  if (bracket < 0) return line;
  return <>{line.slice(0, bracket)}<span>[</span>{line.slice(bracket + 1)}</>;
}

// Static page: prerendered without the React bundle. The copy button is wired by a small inline
// script that the prerender step adds, so it works with no hydration.
export function AnswerPage({page}: {page: AnswerPageData}) {
  return (
    <>
      <a className="skip-link" href="#answer-main">Skip to content</a>
      <header className="nav nav--centre compare-nav">
        <div className="wrap nav__bar">
          <a className="brand-lockup" href={BASE} aria-label="Teresis home">
            <img src={`${BASE}logos/teresis-lockup-white.svg`} alt="Teresis" />
          </a>
          <nav className="nav__links" aria-label="Teresis">
            <div className="nav__item"><a className="nav__link" href={BASE}>Overview</a></div>
            <div className="nav__item"><a className="nav__link" href={`${BASE}compare`}>Compare</a></div>
            <div className="nav__item"><a className="nav__link" href={GITHUB} target="_blank" rel="noopener noreferrer">GitHub</a></div>
          </nav>
          <div className="nav__actions"><a className="btn btn--primary" href={`${BASE}#install`}>Install Teresis</a></div>
        </div>
      </header>
      <main className="compare-main answer-main" id="answer-main">
        <section className="compare-hero answer-hero" aria-labelledby="answer-title">
          <div className="wrap">
            <p className="compare-kicker"><a href={BASE}>Teresis</a> · Question</p>
            <h1 id="answer-title">{page.question}</h1>
            <div className="answer-lead">
              <p><Inline text={page.answer[0]} /></p>
              <p><Inline text={page.answer[1]} /></p>
            </div>
            <div className="code-window answer-command" data-ui="code">
              <div className="code-window-bar">
                <span>{page.command.label}</span>
                <button className="btn btn--secondary copy-button" type="button" data-copy={page.command.code} aria-label={`Copy: ${page.command.label}`}>Copy</button>
              </div>
              <pre><code>{page.command.code}</code></pre>
            </div>
            <p className="answer-note"><Inline text={page.command.note} /></p>
          </div>
        </section>

        {page.output && (
          <section className="compare-section compare-section--alt" aria-labelledby="output-title">
            <div className="wrap">
              <div className="compare-heading">
                <h2 id="output-title">What it looks like</h2>
                <p>{page.output.label}. Real output from the Teresis CLI.</p>
              </div>
              <div className="code-window" data-ui="code">
                <pre><code>{page.output.lines.map((line, index) => <span key={index}>{cli(line)}{index < page.output!.lines.length - 1 ? '\n' : ''}</span>)}</code></pre>
              </div>
            </div>
          </section>
        )}

        <section className="compare-section" aria-labelledby="how-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="how-title">How it works</h2>
              <p>One local SQLite file, shared by Hermes, Claude Code, Codex and other MCP clients.</p>
            </div>
            <div className="compare-choices">
              {page.how.map((item) => (
                <article className="compare-choice" key={item.title}>
                  <h3>{item.title}</h3>
                  <p><Inline text={item.body} /></p>
                </article>
              ))}
            </div>
          </div>
        </section>

        {page.evidence && (
          <section className="compare-section compare-section--alt" aria-labelledby="evidence-title">
            <div className="wrap">
              <div className="compare-heading">
                <h2 id="evidence-title">{page.evidence.title}</h2>
                <p>{page.evidence.note}</p>
              </div>
              <dl className="answer-rows">
                {page.evidence.rows.map((row) => (
                  <div key={row.label}><dt>{row.label}</dt><dd>{row.value}</dd></div>
                ))}
              </dl>
              <a className="link answer-source" href={page.evidence.source.href} target="_blank" rel="noopener noreferrer">{page.evidence.source.label}</a>
            </div>
          </section>
        )}

        <section className="compare-section" aria-labelledby="limits-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="limits-title">Limits</h2>
              <p>What this does not do, so you can rule it out quickly.</p>
            </div>
            <ul className="answer-limits">
              {page.limits.map((limit) => <li key={limit}><Inline text={limit} /></li>)}
            </ul>
          </div>
        </section>

        <section className="compare-section compare-section--alt" aria-labelledby="related-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="related-title">Related</h2>
              <p>Teresis is free and Apache 2.0. There is no hosted tier.</p>
            </div>
            <ul className="answer-related">
              <li><a href={BASE}>Teresis overview: method, benchmarks and install</a></li>
              {page.related.map((link) => <li key={link.href}><a href={href(link.href)} {...external(link.href)}>{link.label}</a></li>)}
            </ul>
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
            <a href={`${BASE}compare`}>Compare</a>
            <a href={GITHUB} target="_blank" rel="noopener noreferrer">GitHub</a>
          </div>
        </div>
      </footer>
    </>
  );
}
