import {useEffect, useRef, useState, type FormEvent, type ReactNode} from 'react';
import {Mark} from './Lotus';

export const GITHUB = 'https://github.com/raitoxlol/teresis';
export const LICENSE_URL = `${GITHUB}/blob/main/LICENSE`;
export const BASE = import.meta.env.BASE_URL;

export type NavLink = {href: string; label: string; external?: boolean};

function ext(link: NavLink) {
  return link.external ? {target: '_blank', rel: 'noopener noreferrer'} : {};
}

export function Arrow() {
  return (
    <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M2 8h11M9 4l4 4-4 4" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function Brand({href}: {href: string}) {
  return (
    <a className="brand" href={href} aria-label="Teresis home">
      <Mark />
      <span aria-hidden="true">Teresis</span>
    </a>
  );
}

export function SiteNav({home, links, active}: {home: string; links: NavLink[]; active?: string}) {
  return (
    <header className="nav">
      <div className="wrap nav__bar">
        <Brand href={home} />
        <nav className="nav__links" aria-label="Sections">
          {links.map((link) => (
            <a key={link.href} href={link.href} aria-current={active && link.href === `#${active}` ? 'true' : undefined} {...ext(link)}>
              {link.label}
            </a>
          ))}
        </nav>
        <details className="nav__menu">
          <summary aria-label="Menu">Menu</summary>
          <nav className="nav__panel" aria-label="Sections">
            {links.map((link) => <a key={link.href} href={link.href} {...ext(link)}>{link.label}</a>)}
          </nav>
        </details>
        <a className="btn btn--primary btn--small" href={`${BASE}#install`}>Install Teresis</a>
      </div>
    </header>
  );
}

export function CopyButton({text, label}: {text: string; label: string}) {
  const [done, setDone] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const area = document.createElement('textarea');
      area.value = text;
      area.setAttribute('readonly', '');
      area.style.position = 'fixed';
      area.style.opacity = '0';
      document.body.append(area);
      area.select();
      document.execCommand('copy');
      area.remove();
    }
    setDone(true);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setDone(false), 1600);
  }

  return (
    <button className={`copy${done ? ' is-done' : ''}`} type="button" onClick={copy} aria-label={label}>
      {done ? 'Copied' : 'Copy'}
      <span className="sr-only" aria-live="polite">{done ? 'Copied to clipboard.' : ''}</span>
    </button>
  );
}

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export function NewsForm() {
  const [error, setError] = useState('');
  const [status, setStatus] = useState<{text: string; ok: boolean} | null>(null);
  const [sending, setSending] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const email = String(new FormData(form).get('email') ?? '').trim();
    if (!EMAIL.test(email)) {
      setError('Write an email address with an @ and a domain.');
      setStatus(null);
      (form.elements.namedItem('email') as HTMLInputElement | null)?.focus();
      return;
    }
    setError('');
    setSending(true);
    setStatus({text: 'Sending…', ok: false});
    try {
      const response = await fetch(`${BASE}api/waitlist`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({email}),
      });
      const data = (await response.json().catch(() => ({}))) as {error?: string};
      if (!response.ok) throw new Error(data.error || 'Could not save your email right now.');
      form.reset();
      setStatus({text: 'You are subscribed to release notes.', ok: true});
    } catch (problem) {
      setStatus({text: problem instanceof Error ? problem.message : 'Could not save your email right now.', ok: false});
    } finally {
      setSending(false);
    }
  }

  return (
    <form action={`${BASE}api/waitlist`} method="post" onSubmit={submit} noValidate>
      <label htmlFor="rn-email">Email</label>
      <div className="news-row">
        <input
          id="rn-email"
          name="email"
          type="email"
          required
          autoComplete="email"
          inputMode="email"
          placeholder="you@domain.dev"
          aria-invalid={error ? 'true' : undefined}
          aria-describedby={error ? 'rn-email-err' : undefined}
        />
        <button className="btn btn--ghost" type="submit" disabled={sending} aria-busy={sending || undefined}>Subscribe</button>
      </div>
      {error && <p className="err" id="rn-email-err">{error}</p>}
      <p className={`status${status?.ok ? ' is-ok' : ''}`} role="status">{status?.text ?? ''}</p>
    </form>
  );
}

export function SiteFooter({home, children}: {home: string; children?: ReactNode}) {
  return (
    <footer className="footer">
      <div className="wrap">
        {children}
        <div className="foot-cols">
          <div className="news">
            <Brand href={home} />
            <p>Get an email when there's a new version. Nothing else.</p>
            <NewsForm />
          </div>
          <div className="foot-col">
            <h3>Page</h3>
            <a href={`${BASE}#write-path`}>How it works</a>
            <a href={`${BASE}#rows`}>Demo</a>
            <a href={`${BASE}#clients`}>Works with</a>
            <a href={`${BASE}#benchmarks`}>Results</a>
            <a href={`${BASE}compare/`}>Compare</a>
          </div>
          <div className="foot-col">
            <h3>Source</h3>
            <a href={GITHUB} target="_blank" rel="noopener noreferrer">GitHub</a>
            <a href={LICENSE_URL} target="_blank" rel="noopener noreferrer">Apache 2.0</a>
            <a href={`${GITHUB}/tree/main/bench/results`} target="_blank" rel="noopener noreferrer">Test result files</a>
          </div>
        </div>
        <div className="legal">
          <span>Apache 2.0 · τήρησις, faithful keeping</span>
          <span>Product names and logos are trademarks of their owners.</span>
        </div>
      </div>
    </footer>
  );
}
