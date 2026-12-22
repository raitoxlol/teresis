import {useEffect, useState, type FormEvent} from 'react';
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
      setError(next ? 'That’s already the current note. Try a change.' : 'Write a note for Hermes first.');
      event.currentTarget.querySelector('input')?.focus();
      return;
    }
    update(next);
  }

  return (
    <section className="section share" id="how" aria-labelledby="how-title">
      <div className="wrap">
        <div className="head-row">
          <h2 id="how-title">Change your <em>mind.</em></h2>
          <p>Write a new note. Hermes gets the latest one, and the old one stays in history. This demo runs in your browser.</p>
        </div>
        <div className="stage ui" data-visual>
          <picture className="stage__art">
            <source media="(max-width: 700px)" srcSet={`${artBase(winter)}backdrop-meadow-portrait.webp`} width="720" height="900" />
            <img className="stage__ground" src={`${artBase(winter)}backdrop-meadow.webp`} alt="" width="2000" height="900" loading="lazy" />
          </picture>
          <div className="memory">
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
                <label htmlFor="share-fact">Your new note</label>
                <div>
                  <input id="share-fact" value={draft} onChange={(event) => {setDraft(event.target.value); setError('');}}
                    placeholder="Coffee, please." maxLength={60} autoComplete="off" aria-invalid={!!error} aria-describedby="note-error" />
                  <button className="btn btn--primary" type="submit">Save note</button>
                </div>
                <p id="note-error" role="alert">{error}</p>
                <p className="sr-only" role="status">Current note: {fact}</p>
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
              <button type="button" className="btn btn--secondary" onClick={() => setHistory(!history)}>
                {history ? 'Recall current note' : 'Recall previous note'}
              </button>
            </div>
          </div>
        </div>
        <ul className="also">
          <li>Also works with</li>
          <li><img loading="lazy" src={`${BASE}assets/icons/claude-code.svg`} alt="" width="20" height="20" />Claude Code</li>
          <li><img loading="lazy" src={`${BASE}assets/icons/codex.svg`} alt="" width="20" height="20" />Codex</li>
          <li><img loading="lazy" src={`${BASE}assets/icons/cursor.svg`} alt="" width="20" height="20" />Cursor</li>
          <li><img loading="lazy" src={`${BASE}assets/icons/mcp.svg`} alt="" width="20" height="20" />any MCP client</li>
        </ul>
      </div>
    </section>
  );
}
