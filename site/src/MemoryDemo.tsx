import {useEffect, useRef, useState, type FormEvent} from 'react';
import {artBase, BASE} from './Shell';

const FACT_KEY = 'teresis.fact.v2';
const TEA = 'I take my tea unsweetened.';
const ORIGINAL = 'I take two sugars.';

export function MemoryDemo({winter}: {winter: boolean}) {
  const [fact, setFact] = useState(TEA);
  const [previous, setPrevious] = useState(ORIGINAL);
  const [draft, setDraft] = useState('');
  const [history, setHistory] = useState(false);
  const [error, setError] = useState('');
  const input = useRef<HTMLInputElement>(null);
  const example = fact === 'Coffee, please.' ? 'Tea with lemon.' : 'Coffee, please.';

  useEffect(() => {
    try {
      const saved = localStorage.getItem(FACT_KEY)?.slice(0, 60);
      if (saved && saved !== TEA) {
        setPrevious(TEA);
        setFact(saved);
      }
    } catch {
      // Private windows can still run the demo in memory.
    }
  }, []);

  function update(next: string) {
    setPrevious(next ? fact : ORIGINAL);
    setFact(next || TEA);
    setDraft('');
    setHistory(false);
    setError('');
    try {
      // Retain only the latest note between visits.
      if (next) localStorage.setItem(FACT_KEY, next);
      else localStorage.removeItem(FACT_KEY);
    } catch {
      // Storage is optional.
    }
  }

  function tell(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const next = draft.replace(/\s+/g, ' ').trim();
    if (!next || next === fact) {
      setError(next ? 'That’s the current note. Try a change.' : 'Write a note or use the example.');
      input.current?.focus();
      return;
    }
    update(next);
  }

  return (
    <section className="section scene scene--day share" id="how" aria-labelledby="how-title">
      <picture>
        <source media="(max-width: 700px)" srcSet={`${artBase(winter)}backdrop-meadow-portrait.webp`} width="720" height="900" />
        <img className="scene__sky" src={`${artBase(winter)}backdrop-meadow.webp`} alt="" width="2000" height="900" loading="lazy" />
      </picture>
      <div className="wrap">
        <div className="scene__say">
          <h2 id="how-title">Change your <em>mind.</em></h2>
          <p>
            <span className="share__prompt">Save a new note and compare both replies. This demo stays in your browser.</span>
            <noscript>Hermes uses your latest note. The earlier note stays in history.</noscript>
          </p>
        </div>
          <div className="memory ui planted" data-visual>
            <div className="memory__pane">
              <div className="memory__bar">
                <img src={`${BASE}logos/teresis-mark.svg`} width="24" height="24" alt="" loading="lazy" />
                <h3>Teresis memory</h3>
                <button className="reset-note" type="button" onClick={() => update('')}>Reset demo</button>
              </div>
              <dl className="ledger">
                <div className="ledger__old" key={`old ${previous}`}><dt>replaced</dt><dd><span>{previous}</span></dd></div>
                <div className="ledger__now" key={`now ${fact}`}><dt>current</dt><dd>{fact}</dd></div>
              </dl>
              <form className="share__form" onSubmit={tell}>
                <div className="share__label">
                  <label htmlFor="share-fact">Your new note</label>
                  {draft.trim() ? <span>{draft.length} / 60</span> : (
                    <button type="button" onClick={() => {
                      setError('');
                      setDraft(example);
                      input.current?.focus();
                    }}>Use example</button>
                  )}
                </div>
                <div>
                  <input id="share-fact" ref={input} value={draft} onChange={(event) => {setDraft(event.target.value); setError('');}}
                    placeholder={example} maxLength={60} autoComplete="off" aria-invalid={!!error} aria-describedby="note-error" />
                  <button className="btn btn--primary" type="submit">Save note</button>
                </div>
                <p id="note-error" role="alert">{error}</p>
              </form>
            </div>
            <div className="memory__pane">
              <div className="memory__bar">
                <img src={`${BASE}assets/icons/hermes-agent.svg`} width="24" height="24" alt="" loading="lazy" />
                <h3>Hermes Agent</h3>
                <span>New session</span>
              </div>
              <div className="conversation" role="status" aria-atomic="true">
                <p className="bubble bubble--you">{history ? 'What did my note say before?' : 'What does my note say?'}</p>
                <p className="bubble" key={history ? previous : fact}>“{history ? previous : fact}”</p>
              </div>
              <div className="versions" role="group" aria-label="Recall a note">
                <button type="button" aria-pressed={!history} onClick={() => setHistory(false)}>Current note</button>
                <button type="button" aria-pressed={history} onClick={() => setHistory(true)}>Previous note</button>
              </div>
            </div>
          </div>
      </div>
    </section>
  );
}
