import {useEffect, useRef, useState, type FormEvent} from 'react';
import {BASE} from './Shell';

const FACT_KEY = 'teresis.fact.v2';
const CURRENT = 'Review on Saturday at 10.';
const ORIGINAL = 'Review on Friday at 9.';

export function MemoryDemo() {
  const [fact, setFact] = useState(CURRENT);
  const [previous, setPrevious] = useState(ORIGINAL);
  const [draft, setDraft] = useState('');
  const [history, setHistory] = useState(false);
  const [error, setError] = useState('');
  const input = useRef<HTMLInputElement>(null);
  const example = fact === 'Monday at 2.' ? CURRENT : 'Monday at 2.';

  useEffect(() => {
    try {
      const saved = localStorage.getItem(FACT_KEY)?.slice(0, 60);
      if (saved && saved !== CURRENT) {
        setPrevious(CURRENT);
        setFact(saved);
      }
    } catch {
      // Private windows can still run the demo in memory.
    }
  }, []);

  function update(next: string) {
    setPrevious(next ? fact : ORIGINAL);
    setFact(next || CURRENT);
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
    <section className="section scene share" id="how" aria-labelledby="how-title">
      <div className="wrap">
        <div className="scene__say">
          <h2 id="how-title">When plans change</h2>
          <p>
            <span className="share__prompt">Move the review and compare both notes. This demo stays in your browser.</span>
            <noscript>Hermes uses your latest note. The earlier note stays in history.</noscript>
          </p>
        </div>
        <div className="memory ui" data-visual>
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
              <p className="bubble bubble--you">{history ? 'What was the previous plan?' : 'What’s the current plan?'}</p>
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
