// The header, footer and small parts every page shares.
import {useEffect, useRef, useState} from 'react';
import {PETALS} from './lotus';
import {GUIDES} from './guideLinks';
import {GITHUB, GUIDE, RESULTS_URL} from './data';

export const BASE = import.meta.env.BASE_URL;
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
  const manual = useRef<HTMLDialogElement>(null);
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const dialog = manual.current;
      if (!dialog) return;
      setCopied(false);
      dialog.showModal();
      const field = dialog.querySelector('textarea')!;
      field.focus();
      field.select();
      // Older browsers may still support copying the selection.
      try {
        if (navigator.clipboard || !document.execCommand('copy')) return;
      } catch {
        return;
      }
      dialog.close();
    }
    if (!manual.current) return;
    setCopied(true);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setCopied(false), 1600);
  }

  return (
    <>
      <button className="btn btn--secondary copy-button" type="button" onClick={copy} aria-label={copied ? 'Copied' : label}>
        <svg width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" aria-hidden="true">
          {copied ? <path d="m3 10 5 5 9-10" /> : <><rect x="7" y="7" width="10" height="11" rx="2" /><path d="M4 13H3a1 1 0 0 1-1-1V4a2 2 0 0 1 2-2h8a1 1 0 0 1 1 1v1" /></>}
        </svg>
        {copied ? 'Copied' : 'Copy'}
      </button>
      <span className="sr-only" role="status">{copied ? 'Copied to clipboard.' : ''}</span>
      <dialog ref={manual} className="copy-dialog" aria-label={label}>
        <p>Clipboard access is unavailable. Copy the selected text below.</p>
        <textarea aria-label={label} readOnly rows={text.includes('\n') ? 7 : 2} value={text} />
        <button className="btn btn--primary" type="button" onClick={() => manual.current?.close()}>Close</button>
      </dialog>
    </>
  );
}

function Wordmark() {
  return (
    <span className="wordmark">
      <svg viewBox="0 0 156 136" aria-hidden="true"><path d={PETALS.join('')} /></svg>
      Teresis
    </span>
  );
}

export function LotusPrint({hero = false}: {hero?: boolean}) {
  return (
    <div className="lotus-print">
      <img alt="" width="1254" height="1254"
        src={`${BASE}art/lotus-640.avif`}
        srcSet={`${BASE}art/lotus-640.avif 640w, ${BASE}art/lotus-1254.avif 1254w`}
        sizes={hero ? '(max-width: 760px) 90vw, (max-width: 1023px) and (orientation: portrait) 540px, (max-width: 1440px) 49vw, 700px' : '(max-width: 960px) 100vw, 480px'}
        fetchPriority={hero ? 'high' : 'auto'} />
    </div>
  );
}

// system.js (loaded on every page) opens and closes the phone menu.
export type NavPage = 'benchmarks' | 'compare' | 'pricing' | 'questions';

export function SiteNav({home = false, current}: {home?: boolean; current?: NavPage}) {
  const to = (hash: string) => (home ? `#${hash}` : `${HOME}#${hash}`);
  const page = (name: NavPage) => ({href: `${BASE}${name}`, 'aria-current': current === name ? ('page' as const) : undefined});
  return (
    <header className="nav nav--centre">
      <div className="wrap nav__bar">
        <a className="skip-link" href="#top">Skip to content</a>
        <a className="nav__logo" href={home ? '#top' : HOME} aria-label="Teresis home">
          <Wordmark />
        </a>
        <nav className="nav__links" id="site-navigation" aria-label="Main">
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
        <button className="nav__toggle" type="button" aria-controls="site-navigation" aria-expanded="false" aria-label="Menu">
          <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path d="M2 5h14M2 13h14" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
        </button>
      </div>
    </header>
  );
}

export function FooterLinks({home = false}: {home?: boolean}) {
  const to = (hash: string) => (home ? `#${hash}` : `${HOME}#${hash}`);
  const waitlist = `${BASE}api/waitlist`;
  return (
    <div className="foot">
      <div className="grid">
        <div className="foot__news span-4">
          <Wordmark />
          <form className="form" data-endpoint={waitlist} action={waitlist} method="post" data-sent="You are subscribed to release notes."
            data-edited="The previous address is subscribed. Submit again to add this one."
            data-failed="Couldn’t subscribe. Check your connection and try again.">
            <div className="field field--full">
              <label htmlFor="rn-email">Email for release notes</label>
              <div className="foot__row">
                <input id="rn-email" name="email" type="email" required autoComplete="email" inputMode="email" aria-describedby="rn-email-err" />
                <button className="btn btn--secondary" type="submit">Subscribe</button>
              </div>
              <p className="field__error" role="alert" id="rn-email-err" hidden>Enter a valid email address.</p>
            </div>
            <p className="form__status" role="status" data-form-status />
          </form>
        </div>
        <div className="foot__col span-2 start-6">
          <h3>Product</h3>
          <a href={to('how')}>How it works</a>
          <a href={to('install')}>Install</a>
          <a href={to('release')}>Release film</a>
          <a href={`${BASE}benchmarks`}>Benchmarks</a>
          <a href={`${BASE}compare`}>Compare</a>
          <a href={`${BASE}pricing`}>Pricing</a>
          <a href={`${BASE}questions`}>Questions</a>
        </div>
        <div className="foot__col span-3">
          <h3>Guides</h3>
          <a href={`${BASE}vs-mem0`}>Teresis vs Mem0</a>
          <a href={`${BASE}alternatives`}>Local memory alternatives</a>
          {Object.values(GUIDES).map((page) => <a href={`${BASE}${page.slug}`} key={page.slug}>{page.label}</a>)}
        </div>
        <div className="foot__col span-2">
          <h3>Source</h3>
          <a href={GITHUB} {...external(GITHUB)}>GitHub</a>
          <a href={LICENSE} {...external(LICENSE)}>Apache 2.0 license</a>
          <a href={RESULTS_URL} {...external(RESULTS_URL)}>Result files</a>
          <a href={`${GUIDE}#everett--teresis`} {...external(GITHUB)}>Everett + Teresis</a>
        </div>
      </div>
      <p className="foot__legal">Teresis is free and open source. Product names and logos are trademarks of their owners.</p>
    </div>
  );
}
