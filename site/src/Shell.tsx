// The header, footer and small parts every page shares.
import {useEffect, useRef, useState} from 'react';
import {ANSWERS} from './answers';
import {GITHUB, GUIDE, RESULTS_URL} from './data';

export const BASE = import.meta.env.BASE_URL;
export const seasonal = import.meta.env.VITE_SEASON !== 'default';
export const seasonKey = 'teresis.season';
export const artBase = (winter: boolean) => `${BASE}art/${winter ? 'winter-' : ''}`;
// Assets use Vite's trailing slash. The public host redirects /teresis/ to /teresis.
export const HOME = BASE.replace(/\/$/, '') || '/';
export const LICENSE = `${GITHUB}/blob/main/LICENSE`;

export function external(target: string) {
  return /^https?:/.test(target) ? {target: '_blank', rel: 'noopener noreferrer'} : {};
}

/** Renders `code` spans written with backticks; everything else is plain text. */
export function Inline({text}: {text: string}) {
  const parts = text.split('`');
  return <>{parts.map((part, index) => (index % 2 ? <code key={index} className={part.length < 24 ? 'nowrap' : undefined}>{part}</code> : part))}</>;
}

export function CopyButton({text, label = 'Copy commands'}: {text: string; label?: string}) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const area = document.createElement('textarea');
      area.value = text;
      area.style.position = 'fixed';
      area.style.opacity = '0';
      document.body.append(area);
      area.select();
      document.execCommand('copy');
      area.remove();
    }
    setCopied(true);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setCopied(false), 1600);
  }

  return (
    <button className="btn btn--secondary copy-button" type="button" onClick={copy} aria-label={label}>
      {copied ? 'Copied' : 'Copy'}
      <span className="sr-only" aria-live="polite">{copied ? 'Copied to clipboard.' : ''}</span>
    </button>
  );
}

// system.js (loaded on every page) opens and closes the phone menu.
export type NavPage = 'benchmarks' | 'compare' | 'pricing' | 'questions';

export function SiteNav({home = false, current}: {home?: boolean; current?: NavPage}) {
  const to = (hash: string) => (home ? `#${hash}` : `${HOME}#${hash}`);
  const page = (name: NavPage) => ({href: `${BASE}${name}`, 'aria-current': current === name ? ('page' as const) : undefined});
  return (
    <>
    <header className="nav nav--centre">
      <div className="wrap nav__bar">
        <a className="skip-link" href="#top">Skip to content</a>
        <a className="nav__logo" href={home ? '#top' : HOME} aria-label="Teresis home">
          <img src={`${BASE}logos/teresis-lockup.svg`} alt="Teresis" width="108" height="28" />
        </a>
        <nav className="nav__links" aria-label="Main">
          <div className="nav__item"><a className="nav__link" href={to('how')}>Demo</a></div>
          <div className="nav__item"><a className="nav__link" {...page('benchmarks')}>Benchmarks</a></div>
          <div className="nav__item"><a className="nav__link" {...page('compare')}>Compare</a></div>
          <div className="nav__item"><a className="nav__link" {...page('pricing')}>Pricing</a></div>
          <div className="nav__item"><a className="nav__link" {...page('questions')}>Questions</a></div>
          <div className="nav__item"><a className="nav__link" href={GITHUB} {...external(GITHUB)}>GitHub
            <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
              <path d="M3 13 13 3M4 3h9v9" />
            </svg>
          </a></div>
        </nav>
        <div className="nav__actions"><a className="btn btn--primary" href={to('install')}>Install Teresis</a></div>
        <button className="nav__toggle" type="button" aria-expanded="false" aria-label="Menu">
          <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path d="M2 5h14M2 13h14" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
        </button>
      </div>
    </header>
    <div className="garland" aria-hidden="true" />
    </>
  );
}

export function FooterLinks({home = false}: {home?: boolean}) {
  const to = (hash: string) => (home ? `#${hash}` : `${HOME}#${hash}`);
  return (
    <div className="foot">
      <div className="grid">
        <div className="foot__news span-4">
          <img loading="lazy" src={`${BASE}logos/teresis-lockup-white.svg`} alt="Teresis" width="108" height="28" />
          <form className="form" data-endpoint={`${BASE}api/waitlist`} data-sent="You are subscribed to release notes." noValidate>
            <div className="field field--full">
              <label htmlFor="rn-email">Email for release notes</label>
              <div className="foot__row">
                <input id="rn-email" name="email" type="email" required autoComplete="email" inputMode="email" aria-describedby="rn-email-err" />
                <button className="btn btn--secondary" type="submit">Subscribe</button>
              </div>
              <p className="field__error" id="rn-email-err" hidden>Write an email address with an @.</p>
            </div>
            <p className="form__status" role="status" data-form-status />
          </form>
        </div>
        <div className="foot__col span-2 start-6">
          <h3>Product</h3>
          <a href={to('how')}>How it works</a>
          <a href={to('install')}>Install</a>
          <a href={`${BASE}benchmarks`}>Benchmarks</a>
          <a href={`${BASE}compare`}>Compare</a>
          <a href={`${BASE}pricing`}>Pricing</a>
          <a href={`${BASE}questions`}>Questions</a>
        </div>
        <div className="foot__col span-3">
          <h3>Guides</h3>
          <a href={`${BASE}vs-mem0`}>Teresis vs Mem0</a>
          <a href={`${BASE}alternatives`}>Local memory alternatives</a>
          {ANSWERS.map((page) => <a href={`${BASE}${page.slug}`} key={page.slug}>{page.title}</a>)}
        </div>
        <div className="foot__col span-2">
          <h3>Source</h3>
          <a href={GITHUB} {...external(GITHUB)}>GitHub</a>
          <a href={LICENSE} {...external(LICENSE)}>Apache 2.0 license</a>
          <a href={RESULTS_URL} {...external(RESULTS_URL)}>Result files</a>
          <a href={`${GUIDE}#everett--teresis`} {...external(GITHUB)}>Everett + Teresis</a>
        </div>
      </div>
      {seasonal && <p className="foot__wish">Merry Christmas from Teresis.</p>}
      <p className="foot__legal">Teresis is free and open source. Product names and logos are trademarks of their owners.</p>
    </div>
  );
}
