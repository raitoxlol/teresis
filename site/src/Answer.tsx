import {clientGuides} from './clientGuides';
import {GUIDES} from './guideLinks';
import type {AnswerPageData} from './answers';
import {PageIntro, SubPage} from './Pages';
import {BASE, external, HOME, Inline} from './Shell';

function href(target: string) {
  return /^https?:/.test(target) ? target : `${BASE}${target}`;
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
    <SubPage>
      <div className="compare-main answer-main">
        <section className="compare-hero answer-hero" aria-labelledby="answer-title">
          <div className="wrap">
            <PageIntro>
              <p className="compare-kicker"><a href={HOME}>Teresis</a> · Question</p>
              <h1 id="answer-title">{page.question}</h1>
              <div className="answer-lead">
                <p><Inline text={page.answer[0]} /></p>
                <p><Inline text={page.answer[1]} /></p>
                {page.slug === GUIDES.shared.slug && (
                  <p>Start with one app. {clientGuides.map(({slug, label}, index) => (
                    <span key={slug}>{index > 0 && ' · '}<a className="link" href={href(slug)}>{label}</a></span>
                  ))}</p>
                )}
              </div>
            </PageIntro>
            <div className="code-window answer-command">
              <div className="code-window-bar">
                <span>{page.command.label}</span>
                <button className="btn btn--secondary copy-button" type="button" data-copy={page.command.code} aria-label={`Copy: ${page.command.label}`}>Copy</button>
              </div>
              <p className="copy-status" role="status" />
              <pre><code>{page.command.code}</code></pre>
            </div>
            <p className="answer-note"><Inline text={page.command.note} /></p>
            {page.connect && (
              <>
                <div className="code-window answer-command">
                  <div className="code-window-bar">
                    <span>2. Connect and check</span>
                    <button className="btn btn--secondary copy-button" data-copy={page.connect} aria-label="Copy connection commands">Copy</button>
                  </div>
                  <pre><code>{page.connect}</code></pre>
                </div>
                <p className="answer-note">Run this only if the preview looks right. Look for “ok” beside your app and “live_proof”. Doctor checks all detected apps. A different app may still need setup. If your app fails, follow its message before continuing.</p>
              </>
            )}
          </div>
        </section>

        {page.output && (
          <section className="compare-section compare-section--alt" aria-labelledby="output-title">
            <div className="wrap">
              <div className="compare-heading">
                <h2 id="output-title">What it looks like</h2>
                <p>{page.output.label}. Real output from the Teresis CLI.</p>
              </div>
              <div className="code-window">
                <pre><code>{page.output.lines.map((line, index) => <span key={index}>{cli(line)}{index < page.output!.lines.length - 1 ? '\n' : ''}</span>)}</code></pre>
              </div>
            </div>
          </section>
        )}

        <section className="compare-section" aria-labelledby="how-title">
          <div className="wrap">
            <div className="compare-heading">
              <h2 id="how-title">How it works</h2>
              <p>Agents can share a fact when they read the same SQLite file and scope.</p>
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
              <p>Teresis costs $0 and uses the Apache 2.0 license. There is no hosted plan.</p>
            </div>
            <ul className="answer-related">
              <li><a href={HOME}>Teresis overview and install</a></li>
              {page.related.map((link) => <li key={link.href}><a href={href(link.href)} {...external(link.href)}>{link.label}</a></li>)}
            </ul>
          </div>
        </section>
      </div>
    </SubPage>
  );
}
