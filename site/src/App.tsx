import {useEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent} from 'react';
import {FAQ, WRITE_PATH} from './content';
import {
  CORRECTION_METRICS,
  CORRECTION_NOTE,
  CORRECTION_ROWS,
  DEMO_STEPS,
  E2E,
  HERMES_HOOKS,
  INSTALL,
  LIVE,
  LOCOMO_METRICS,
  LOCOMO_NOTE,
  LOCOMO_ROWS,
  LONGMEMEVAL_METRICS,
  LONGMEMEVAL_NOTE,
  LONGMEMEVAL_ROWS,
  PIPX,
  QA_METRICS,
  QA_NOTE,
  QA_ROWS,
  README_BENCH_URL,
  REPORTED_NOTE,
  REPORTED_ROWS,
  RESULTS_URL,
  SCOPES,
  SESSION,
  demoRows,
  scopeChain,
  type BenchRow,
  type Metric,
} from './data';
import {Lotus, Mark} from './components/Lotus';
import {Arrow, BASE, CopyButton, GITHUB, SiteFooter, SiteNav, type NavLink} from './components/Chrome';

const REDUCED = '(prefers-reduced-motion: reduce)';
const t = (seconds: number) => ({'--t': seconds} as CSSProperties);

function tabKeys(event: KeyboardEvent<HTMLButtonElement>, index: number, count: number, select: (i: number) => void, prefix: string) {
  const next = event.key === 'ArrowRight' || event.key === 'ArrowDown';
  const prev = event.key === 'ArrowLeft' || event.key === 'ArrowUp';
  if (!next && !prev && event.key !== 'Home' && event.key !== 'End') return;
  event.preventDefault();
  const target = event.key === 'Home' ? 0 : event.key === 'End' ? count - 1 : (index + (next ? 1 : -1) + count) % count;
  select(target);
  document.getElementById(`${prefix}-tab-${target}`)?.focus();
}

function Tabs({items, active, select, prefix, label}: {items: {id: string; label: string}[]; active: number; select: (i: number) => void; prefix: string; label: string}) {
  return (
    <div className="tabs" role="tablist" aria-label={label}>
      {items.map((item, index) => (
        <button
          className="tab"
          type="button"
          role="tab"
          id={`${prefix}-tab-${index}`}
          aria-controls={`${prefix}-panel-${index}`}
          aria-selected={active === index}
          tabIndex={active === index ? 0 : -1}
          key={item.id}
          onClick={() => select(index)}
          onKeyDown={(event) => tabKeys(event, index, items.length, select, prefix)}
        >
          {item.label}
        </button>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------------ Hero */

function ToolIcon({kind}: {kind: 'w' | 'r'}) {
  return kind === 'w' ? (
    <svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M8 2v8m0 0 3-3m-3 3L5 7M3 13h10" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
  ) : (
    <svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M8 14V6m0 0 3 3M8 6 5 9M3 3h10" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
  );
}

function Replay() {
  return <svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M2.5 8a5.5 5.5 0 1 0 1.7-4M2.5 2.5v3h3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>;
}

function IdButton({id, label, onHot}: {id: string; label?: string; onHot: (on: boolean) => void}) {
  return (
    <button
      type="button"
      className="mem-id mem-id--new"
      aria-label={`Memory ${id}, the current value. Highlight it everywhere.`}
      onMouseEnter={() => onHot(true)}
      onMouseLeave={() => onHot(false)}
      onFocus={() => onHot(true)}
      onBlur={() => onHot(false)}
    >
      {label ?? id}
    </button>
  );
}

/** Splits a tool result so each memory id becomes a highlightable control. */
function Ids({text, onHot}: {text: string; onHot: (on: boolean) => void}) {
  const parts = text.split(new RegExp(`(${SESSION.newId}|${SESSION.oldId})`));
  return (
    <>
      {parts.map((part, i) => {
        if (part === SESSION.newId) return <IdButton key={i} id={part} onHot={onHot} />;
        if (part === SESSION.oldId) return <span key={i} className="mem-id mem-id--old">{part}</span>;
        return <span key={i}>{part}</span>;
      })}
    </>
  );
}

// Seconds on the replay timeline.
const T = {s1: 0.15, u1: 0.45, c1: 1.15, o1: 1.85, bw: 1.95, sup: 2.75, add: 2.85, a1: 3.25, s2: 4.1, u2: 4.45, c2: 5.15, br: 5.75, o2: 6.55, a2: 7.15};

function HeroStage() {
  const [run, setRun] = useState(0);
  const [hot, setHot] = useState(false);
  const w = SESSION.write;
  const r = SESSION.read;

  return (
    <div className={`stage${hot ? ' is-hot' : ''}`} role="region" aria-label="Replay of two agent sessions sharing one memory file">
      <div className="stage-bar">
        <span className="rec"><i aria-hidden="true" />Illustrative replay: two sessions, one memory.db</span>
        <span className="path">{SESSION.file}</span>
        <button className="copy" type="button" onClick={() => setRun((n) => n + 1)}><Replay />Replay</button>
      </div>
      <div className="stage-grid play" key={run}>
        <article className="pane pane--write" aria-label={`Session 1, ${w.agent}`}>
          <header className="pane-head" data-t style={t(T.s1)}>
            <img src={`${BASE}logos/claude-code.svg`} alt="" width="20" height="20" />
            <strong>{w.agent}</strong><span>Session 1 · {w.when}</span>
          </header>
          <div className="pane-body">
            <div className="turn" data-t style={t(T.u1)}><span className="turn-who">You</span><p>{w.user}</p></div>
            <div className="call call--w" data-t style={t(T.c1)}>
              <div className="call-head"><ToolIcon kind="w" /><b>memory_remember</b><span className="tag">write</span></div>
              <div className="call-args">{w.args}</div>
              <div className="call-out" data-t style={t(T.o1)}><Ids text={w.result} onHot={setHot} /></div>
            </div>
            <div className="turn turn--agent" data-t style={t(T.a1)}><span className="turn-who">{w.agent}</span><p>{w.reply}</p></div>
          </div>
        </article>

        <div className="beam beam--w" aria-hidden="true" style={t(T.bw)}><i /><b>write</b></div>

        <section className="pane pane--file" aria-label="memory.db">
          <header className="pane-head">
            <Mark />
            <strong>memory.db</strong><span>project/atlas</span>
          </header>
          <div className="rows">
            <div className="row row--old" style={t(T.sup)}>
              <div className="row-top"><span>{SESSION.oldId.slice(0, 8)}</span><span>atlas.database</span><span className="state"><span className="st-cur">current</span><span className="st-sup">superseded</span></span></div>
              <div className="row-fact">Atlas uses PostgreSQL 15</div>
            </div>
            <div className="row row--new is-read" data-t style={{'--t': T.add, '--tr': T.br} as CSSProperties}>
              <div className="row-top"><IdButton id={SESSION.newId} label={SESSION.newId.slice(0, 8)} onHot={setHot} /><span>atlas.database</span><span className="state"><span className="st-cur">current</span></span></div>
              <div className="row-fact">Atlas moved to PostgreSQL 16</div>
            </div>
          </div>
          <div className="row-meta"><span>1 file</span><span>0 LLM calls on write</span><span>history kept</span></div>
        </section>

        <div className="beam beam--r" aria-hidden="true" style={t(T.br)}><i /><b>recall</b></div>

        <article className="pane pane--read" aria-label={`Session 2, ${r.agent}`}>
          <header className="pane-head" data-t style={t(T.s2)}>
            <img src={`${BASE}logos/codex.svg`} alt="" width="20" height="20" />
            <strong>{r.agent}</strong><span>Session 2 · {r.when}</span>
          </header>
          <div className="pane-body">
            <div className="turn" data-t style={t(T.u2)}><span className="turn-who">You</span><p>{r.user}</p></div>
            <div className="call call--r" data-t style={t(T.c2)}>
              <div className="call-head"><ToolIcon kind="r" /><b>memory_recall</b><span className="tag">read</span></div>
              <div className="call-args">{r.args}</div>
              <div className="call-out" data-t style={t(T.o2)}><Ids text={r.result} onHot={setHot} /></div>
            </div>
            <div className="turn turn--agent" data-t style={t(T.a2)}><span className="turn-who">{r.agent}</span><p>{r.reply}</p></div>
          </div>
        </article>
      </div>
    </div>
  );
}

function Hero() {
  return (
    <section className="hero" id="top" aria-labelledby="hero-title">
      <div className="wrap">
        <div className="hero-top">
          <h1 id="hero-title" className="enter">Local <span className="nw">long-term</span> memory for <em>AI agents</em></h1>
          <div className="hero-side enter" style={{'--d': '.12s'} as CSSProperties}>
            <p className="lead">Agents save facts with <code className="w">memory_remember</code> and pull them back with <code className="r">memory_recall</code> in any later session. One SQLite file on your machine, shared by Hermes, Claude Code, Codex and any MCP client.</p>
            <div className="hero-cmd">
              <code><b>$ </b>pipx install git+https://<wbr />github.com/<wbr />raitoxlol/<wbr />teresis.git</code>
              <CopyButton text={PIPX} label="Copy the pipx install command" />
            </div>
            <div className="hero-actions">
              <a className="btn btn--primary" href="#install">Install Teresis</a>
              <a className="link" href="#benchmarks">See the benchmarks <Arrow /></a>
            </div>
            <ul className="hero-facts" aria-label="Requirements">
              <li>No API key</li>
              <li>No embedding model required</li>
              <li>0 LLM calls on write</li>
              <li>Apache 2.0</li>
            </ul>
          </div>
        </div>
        <HeroStage />
      </div>
    </section>
  );
}

/* ------------------------------------------------------------------ Write path */

function WritePath() {
  // 6 = the lotus complete. 1-5 = that step's petal new, earlier ones ghosted, later ones unlit.
  const [step, setStep] = useState(6);
  const [hover, setHover] = useState<number | null>(null);
  const plate = useRef<HTMLDivElement>(null);

  // Assemble the lotus once, petal by petal, the first time the plate scrolls into view.
  useEffect(() => {
    const el = plate.current;
    if (!el || window.matchMedia(REDUCED).matches || !('IntersectionObserver' in window)) return;
    const timers: number[] = [];
    const io = new IntersectionObserver((entries) => {
      if (!entries.some((e) => e.isIntersecting)) return;
      io.disconnect();
      [1, 2, 3, 4, 5, 6].forEach((n, k) => timers.push(window.setTimeout(() => setStep(n), 120 + k * 650)));
    }, {threshold: 0.45});
    io.observe(el);
    return () => { io.disconnect(); timers.forEach((id) => window.clearTimeout(id)); };
  }, []);

  const shown = hover ?? step;
  const current = shown >= 1 && shown <= 5 ? WRITE_PATH[shown - 1] : null;

  return (
    <section className="section section--plate" id="write-path" aria-labelledby="write-title">
      <div className="wrap">
        <div className="path-head">
          <div className="path-copy">
            <h2 id="write-title">The write path, in five steps</h2>
            <p className="lead">Every memory_remember runs the same deterministic rules. No model reads the text, so the same write always lands the same way.</p>
          </div>
          <figure className="path-plate" ref={plate}>
            <Lotus step={shown} grid pad={0.18} className="path-lotus" />
            <figcaption aria-live="off">
              {current ? <><b>{shown}</b>{current.title}</> : <><b>5</b>Five steps, the lotus complete</>}
            </figcaption>
          </figure>
        </div>
        <ol className="path-steps" onMouseLeave={() => setHover(null)}>
          {WRITE_PATH.map((item, i) => (
            <li
              className={`path-step${shown === i + 1 ? ' is-active' : ''}`}
              key={item.title}
              onMouseEnter={() => setHover(i + 1)}
            >
              <span className="path-n" aria-hidden="true">{i + 1}</span>
              <h3><span className="sr-only">Step {i + 1}: </span>{item.title}</h3>
              <p>{item.body}</p>
              <code className={`path-out path-out--${item.tone}`}>{item.out}</code>
            </li>
          ))}
        </ol>
      </div>
    </section>
  );
}

/* ------------------------------------------------------------------ Rows */

function GuidedRun() {
  const [selected, setSelected] = useState(3);
  const [rowsAt, setRowsAt] = useState(3);
  const [typed, setTyped] = useState<string | null>(null);
  const [touch, setTouch] = useState<{ids: string[]; v: number}>({ids: [], v: 0});
  const frame = useRef<number | undefined>(undefined);
  const out = useRef<HTMLDivElement>(null);

  useEffect(() => () => window.cancelAnimationFrame(frame.current ?? 0), []);
  useEffect(() => {
    const el = out.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [selected, typed]);

  function runStep(index: number) {
    window.cancelAnimationFrame(frame.current ?? 0);
    setSelected(index);
    setTouch((prev) => ({ids: DEMO_STEPS[index].touched, v: prev.v + 1}));
    const command = DEMO_STEPS[index].cmd;
    if (window.matchMedia(REDUCED).matches) {
      setTyped(null);
      setRowsAt(index);
      return;
    }
    const started = performance.now();
    const type = (now: number) => {
      const p = Math.min(1, (now - started) / 380);
      setTyped(command.slice(0, Math.ceil(command.length * p)));
      if (p < 1) frame.current = window.requestAnimationFrame(type);
      else {
        setTyped(null);
        setRowsAt(index);
      }
    };
    setTyped('');
    frame.current = window.requestAnimationFrame(type);
  }

  function restart() {
    window.cancelAnimationFrame(frame.current ?? 0);
    setSelected(0);
    setRowsAt(0);
    setTyped(null);
    setTouch((prev) => ({ids: DEMO_STEPS[0].touched, v: prev.v + 1}));
  }

  const last = DEMO_STEPS.length - 1;
  const rows = demoRows(rowsAt);
  const shown = DEMO_STEPS.slice(0, selected + 1);

  return (
    <div>
      <div className="run">
        <div className="run-term">
          <div className="run-bar">
            <strong>teresis</strong><span>zsh</span>
            {selected < last ? (
              <button className="btn btn--ghost btn--small" type="button" onClick={() => runStep(selected + 1)}>Run next command</button>
            ) : (
              <button className="btn btn--ghost btn--small" type="button" onClick={restart}>Start over</button>
            )}
          </div>
          <div className="run-out" ref={out} aria-live="polite">
            {shown.map((step, index) => {
              const typing = typed !== null && index === selected;
              return (
                <div key={step.id}>
                  <div className="run-cmd">{typing ? typed : step.cmd}</div>
                  {!typing && step.out.map((line, i) => <div className={`run-line${index === selected ? ' is-new' : ''}`} key={i}>{line}</div>)}
                </div>
              );
            })}
            <span className="run-cursor" aria-hidden="true" />
          </div>
        </div>
        <div className="run-db">
          <div className="run-db-head"><Mark /><strong>memory.db</strong><span className="num">{rows.length} {rows.length === 1 ? 'row' : 'rows'}</span></div>
          <div className="run-table-wrap">
            <table className="run-table">
              <caption className="sr-only">Rows in memory.db after the selected command</caption>
              <thead><tr><th scope="col">Scope</th><th scope="col">Fact</th><th scope="col">Key</th><th scope="col">State</th></tr></thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={`${row.id}-${touch.ids.includes(row.id) ? touch.v : 0}`} className={`is-${row.state}${touch.ids.includes(row.id) ? ' is-touched' : ''}`}>
                    <td>{row.scope}</td>
                    <td>{row.fact}</td>
                    <td>{row.key ?? '—'}</td>
                    <td>{row.state}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
      <p className="run-point" aria-live="polite">{selected + 1}. {DEMO_STEPS[selected].point}</p>
      <div className="run-steps" role="group" aria-label="Commands in the session">
        {DEMO_STEPS.map((step, index) => (
          <button
            key={step.id}
            type="button"
            className={`run-step${index < selected ? ' is-done' : ''}`}
            aria-current={index === selected ? 'step' : undefined}
            onClick={() => runStep(index)}
          >
            <span>{String(index + 1).padStart(2, '0')}</span>
            <span>{step.label}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

function ScopeExplorer() {
  const [scope, setScope] = useState('project/atlas/agent-x');
  const chain = useMemo(() => scopeChain(scope), [scope]);
  const children: Record<string, string[]> = {
    root: ['global', 'user', 'project'],
    project: ['project/atlas', 'project/helios'],
    'project/atlas': ['project/atlas/agent-x'],
  };

  function keys(event: KeyboardEvent<HTMLButtonElement>, current: string) {
    const dir = event.key === 'ArrowDown' || event.key === 'ArrowRight' ? 1 : event.key === 'ArrowUp' || event.key === 'ArrowLeft' ? -1 : 0;
    if (!dir) return;
    event.preventDefault();
    const list = SCOPES as readonly string[];
    const target = list[(list.indexOf(current) + dir + list.length) % list.length];
    setScope(target);
    document.getElementById(`scope-${target.replaceAll('/', '-')}`)?.focus();
  }

  function node(path: string) {
    const read = chain.includes(path);
    return (
      <div key={path}>
        <button
          type="button"
          role="radio"
          id={`scope-${path.replaceAll('/', '-')}`}
          className={`scope-btn ${read ? 'is-read' : 'is-never'}`}
          aria-checked={scope === path}
          tabIndex={scope === path ? 0 : -1}
          onClick={() => setScope(path)}
          onKeyDown={(event) => keys(event, path)}
        >
          <code>{path}</code>
          <span className="st">{read ? 'read' : 'never read'}</span>
        </button>
        {children[path] && <div className="scope-children">{children[path].map(node)}</div>}
      </div>
    );
  }

  return (
    <div className="scopes">
      <div>
        <h3>Scopes are paths</h3>
        <p className="lead">Recall reads a scope and its parents, never a sibling. Pick where an agent starts; user is a sibling of every project. Subagents and crons can run read-only.</p>
      </div>
      <div className="scope-tree" role="radiogroup" aria-label="Choose the scope recall starts from">
        {children.root.map(node)}
      </div>
    </div>
  );
}

function Rows() {
  return (
    <section className="section" id="rows" aria-labelledby="rows-title">
      <div className="wrap">
        <div className="section-head">
          <h2 id="rows-title">Every memory is a row you can read</h2>
          <p className="lead">A real CLI session against an empty store, ten commands long. Step through it and watch memory.db change.</p>
        </div>
        <GuidedRun />
        <ScopeExplorer />
      </div>
    </section>
  );
}

/* ------------------------------------------------------------------ Clients */

const MCP_TOOLS: {name: string; does: string; tone?: 'w' | 'r'}[] = [
  {name: 'memory_remember', does: 'Save one fact, preference or decision', tone: 'w'},
  {name: 'memory_recall', does: 'Search the scope and its parents; as_of for a past moment', tone: 'r'},
  {name: 'memory_context', does: 'A ready-to-inject block within a token budget', tone: 'r'},
  {name: 'memory_update', does: 'Write a new version of a memory', tone: 'w'},
  {name: 'memory_history', does: 'Every version of a keyed fact'},
  {name: 'memory_forget', does: 'Remove a memory'},
  {name: 'memory_why', does: 'Explain why a memory was returned'},
  {name: 'memory_feedback', does: 'Rate a memory; trust rises and falls'},
  {name: 'memory_conflicts', does: 'Surface likely contradictions'},
  {name: 'memory_stats', does: 'Counts for the store'},
];

function McpGlyph() {
  return (
    <svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0V8Zm6 9v4" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function Clients() {
  return (
    <section className="section" id="clients" aria-labelledby="clients-title">
      <div className="wrap">
        <div className="section-head">
          <h2 id="clients-title">Works with Hermes, Claude Code, Codex and any MCP client</h2>
          <p className="lead">Hermes gets a native memory provider. Everything else connects over MCP. A CLI, a local HTTP API and a Python API open the same file.</p>
        </div>
        <div className="clients">
          <div className="client client--native">
            <div className="client-head"><span className="client-icon"><img src={`${BASE}logos/hermes-agent.svg`} alt="" width="30" height="30" loading="lazy" /></span><span className="via">native provider</span></div>
            <strong>Hermes Agent</strong>
            <p>Recalls over the profile, user and global scopes before each turn, and mirrors Hermes' built-in memory tool.</p>
          </div>
          <div className="client">
            <div className="client-head"><span className="client-icon"><img src={`${BASE}logos/claude-code.svg`} alt="" width="30" height="30" loading="lazy" /></span><span className="via">MCP</span></div>
            <strong>Claude Code</strong>
            <p>One claude mcp add line runs the server on stdio with the scopes you name.</p>
          </div>
          <div className="client">
            <div className="client-head"><span className="client-icon"><img src={`${BASE}logos/codex.svg`} alt="" width="30" height="30" loading="lazy" /></span><span className="via">MCP</span></div>
            <strong>Codex</strong>
            <p>teresis setup pins Codex to the same absolute database path as your other agents.</p>
          </div>
          <div className="client">
            <div className="client-head"><span className="client-icon"><McpGlyph /></span><span className="via">MCP</span></div>
            <strong>Any MCP client</strong>
            <p>Any client that launches an MCP server over stdio gets the same ten tools.</p>
          </div>
        </div>
        <div className="interfaces">
          <div className="panel">
            <div className="panel-head"><h3>Hermes hooks</h3><span>native provider</span></div>
            <ul className="kv">
              {HERMES_HOOKS.map((hook) => <li key={hook.hook}><code>{hook.hook}</code><span>{hook.does}</span></li>)}
            </ul>
          </div>
          <div className="panel">
            <div className="panel-head"><h3>MCP tools</h3><span>same names over HTTP</span></div>
            <ul className="kv">
              {MCP_TOOLS.map((tool) => <li key={tool.name} className={tool.tone ?? ''}><code>{tool.name}</code><span>{tool.does}</span></li>)}
            </ul>
          </div>
        </div>
      </div>
    </section>
  );
}

/* ------------------------------------------------------------------ Benchmarks */

function Board({rows, metrics, note, label, format = (v) => v.toFixed(3), timeLabel = 'Query time'}: {
  rows: BenchRow[];
  metrics: Metric[];
  note: string;
  label: string;
  format?: (value: number) => string;
  timeLabel?: string;
}) {
  const [metric, setMetric] = useState(metrics[0].id);
  const [sort, setSort] = useState<'score' | 'time'>('score');
  const [v, setV] = useState(0);
  const timed = rows.some((row) => row.p50ms > 0);
  const ordered = [...rows].sort((a, b) => (sort === 'score' ? (b.scores[metric] ?? 0) - (a.scores[metric] ?? 0) : a.p50ms - b.p50ms));

  return (
    <div className="board">
      {(metrics.length > 1 || timed) && (
        <div className="board-controls">
          {metrics.length > 1 && (
            <div className="seg" role="group" aria-label={`${label} metric`}>
              <span>Metric</span>
              {metrics.map((m) => <button type="button" key={m.id} title={m.hint} aria-pressed={metric === m.id} onClick={() => { setMetric(m.id); setV((x) => x + 1); }}>{m.label}</button>)}
            </div>
          )}
          {timed && (
            <div className="seg" role="group" aria-label={`Sort ${label}`}>
              <span>Sort</span>
              <button type="button" aria-pressed={sort === 'score'} onClick={() => { setSort('score'); setV((x) => x + 1); }}>score</button>
              <button type="button" aria-pressed={sort === 'time'} onClick={() => { setSort('time'); setV((x) => x + 1); }}>{timeLabel.toLowerCase()}</button>
            </div>
          )}
        </div>
      )}
      <ol className="bars" aria-label={`${label} results`}>
        {ordered.map((row, i) => {
          const value = row.scores[metric] ?? 0;
          return (
            <li className={`bar${row.teresis ? ' is-teresis' : ''}`} key={`${row.label}-${v}`}>
              <span className="bar-rank">{String(i + 1).padStart(2, '0')}</span>
              <span className="bar-name">{row.label}</span>
              <span className="bar-track" aria-hidden="true"><i style={{width: `${value * 100}%`}} /></span>
              <strong className="bar-val">{format(value)}</strong>
              <span className="bar-time">{row.p50}</span>
            </li>
          );
        })}
      </ol>
      <p className="board-foot">{note}</p>
    </div>
  );
}

function LiveKinds() {
  return (
    <div className="board">
      <div className="kinds">
        {LIVE.byKind.map((row) => (
          <div className="kind" key={row.kind}>
            <span>{row.kind}</span>
            <div className="kind-bars">
              <div className="kind-bar is-teresis"><span>Teresis</span><i><b style={{width: `${(row.teresis / row.asked) * 100}%`}} /></i><strong>{row.teresis}/{row.asked}</strong></div>
              <div className="kind-bar"><span>Stock</span><i><b style={{width: `${(row.stock / row.asked) * 100}%`}} /></i><strong>{row.stock}/{row.asked}</strong></div>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function MoreResults() {
  const [active, setActive] = useState(0);
  const tabs = [
    {id: 'live', label: 'Live in Hermes'},
    {id: 'e2e', label: '200-fact run'},
    {id: 'qa', label: 'LoCoMo answers'},
    {id: 'locomo', label: 'LoCoMo retrieval'},
    {id: 'corrections', label: 'Corrections'},
    {id: 'reported', label: 'Provider claims'},
  ];
  const panel = (i: number) => ({role: 'tabpanel', id: `bench-panel-${i}`, 'aria-labelledby': `bench-tab-${i}`, hidden: active !== i, className: 'tabpanel', tabIndex: 0});

  return (
    <div className="more">
      <h3>More results from the repo</h3>
      <Tabs items={tabs} active={active} select={setActive} prefix="bench" label="Benchmark results" />
      <div {...panel(0)}>
        <div className="totals">
          <div><strong>{LIVE.teresis.right}/{LIVE.teresis.asked}</strong><span>{LIVE.teresis.label}</span></div>
          <div><strong>{LIVE.stock.right}/{LIVE.stock.asked}</strong><span>{LIVE.stock.label}</span></div>
        </div>
        <LiveKinds />
        <div className="notes"><p>{LIVE.method}</p>{LIVE.caveats.map((c) => <p key={c}>{c}</p>)}<p>{LIVE.lookup}</p></div>
      </div>
      <div {...panel(1)}>
        <div className="table-wrap">
          <table className="table">
            <thead><tr><th scope="col">System</th><th scope="col">Right / answered</th><th scope="col">Updates /20</th><th scope="col">Paraphrase /20</th><th scope="col">Write LLM calls</th><th scope="col">Ingest time</th></tr></thead>
            <tbody>{E2E.rows.map((row) => (
              <tr key={row.label} className={row.teresis ? 'is-teresis' : ''}>
                <th scope="row">{row.label}</th><td>{row.right}/{row.answered}</td><td>{row.updates}/20</td><td>{row.paraphrase}/20</td><td>{row.writeLlmCalls}</td><td>{row.ingest}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
        <div className="notes"><p>{E2E.method}</p><p>{E2E.note}</p></div>
      </div>
      <div {...panel(2)}>
        <div className="totals">
          <div><strong>71.36%</strong><span>Teresis, no model, LoCoMo answers</span></div>
          <div><strong>66.88%</strong><span>Mem0, quoted from the mem0 paper and not re-run here</span></div>
        </div>
        <Board rows={QA_ROWS} metrics={QA_METRICS} note={QA_NOTE} label="LoCoMo answers" timeLabel="Search time" />
      </div>
      <div {...panel(3)}><Board rows={LOCOMO_ROWS} metrics={LOCOMO_METRICS} note={LOCOMO_NOTE} label="LoCoMo retrieval" /></div>
      <div {...panel(4)}><Board rows={CORRECTION_ROWS} metrics={CORRECTION_METRICS} note={CORRECTION_NOTE} label="Corrections" format={(v) => `${Math.round(v * 100)}%`} /></div>
      <div {...panel(5)}>
        <div className="board">
          <ol className="bars" aria-label="Scores providers report about themselves">
            {REPORTED_ROWS.map((row, i) => (
              <li className={`bar${row.teresis ? ' is-teresis' : ''}`} key={row.label}>
                <span className="bar-rank">{String(i + 1).padStart(2, '0')}</span>
                <span className="bar-name">{row.label}</span>
                <span className="bar-track" aria-hidden="true"><i style={{width: `${row.score}%`}} /></span>
                <strong className="bar-val">{row.score.toFixed(1)}%</strong>
                <span className="bar-time">{row.model}</span>
              </li>
            ))}
          </ol>
          <p className="board-foot">{REPORTED_NOTE}</p>
        </div>
      </div>
      <p className="notes"><a className="link" href={RESULTS_URL} target="_blank" rel="noopener noreferrer">Read the result files on GitHub <Arrow /></a></p>
    </div>
  );
}

function Benchmarks() {
  return (
    <section className="section" id="benchmarks" aria-labelledby="bench-title">
      <div className="wrap">
        <div className="lme">
          <div className="lme-copy">
            <h2 id="bench-title">LongMemEval retrieval, same test file for every system</h2>
            <p className="lme-proof">In this repo's LongMemEval_s retrieval test, Teresis with no embedding model scores recall_any@5 <strong>0.98</strong>, within 0.01 of mem0 OSS (<strong>0.98</strong> vector-only, <strong>0.97</strong> hybrid). All systems used the same test file; the test is retrieval-only and makes no LLM calls.</p>
            <p className="lme-note">The stricter metrics are where systems differ. Switch the metric to see recall_all@10 and NDCG@10, or sort by query time.</p>
            <a className="link" href={README_BENCH_URL} target="_blank" rel="noopener noreferrer">Read the method and caveats <Arrow /></a>
          </div>
          <Board rows={LONGMEMEVAL_ROWS} metrics={[LONGMEMEVAL_METRICS[2], LONGMEMEVAL_METRICS[1], LONGMEMEVAL_METRICS[0]]} note={LONGMEMEVAL_NOTE} label="LongMemEval" />
        </div>
        <MoreResults />
      </div>
    </section>
  );
}

/* ------------------------------------------------------------------ Install */

function Code({code}: {code: string}) {
  const lines = code.split('\n');
  const shell = !code.startsWith('from ');
  return (
    <pre>
      <code>
        {lines.map((line, i) => {
          const cont = shell && i > 0 && (lines[i - 1].trimEnd().endsWith('{') || line.startsWith(' ') || line.startsWith('{'));
          return <span key={i} className={`ln${i === 0 && shell ? ' first' : ''}${!shell || cont ? ' cont' : ''}`}>{line}</span>;
        })}
      </code>
    </pre>
  );
}

function Install() {
  const [active, setActive] = useState(0);
  return (
    <section className="section section--plate" id="install" aria-labelledby="install-title">
      <div className="wrap install">
        <div className="install-copy">
          <h2 id="install-title">Install Teresis with pipx</h2>
          <p className="lead">It installs from GitHub; Teresis is not on PyPI. Pick the agent that should remember, then run the lines below.</p>
          <dl className="specs">
            <div><dt>File</dt><dd><code>~/.local/share/teresis/memory.db</code></dd></div>
            <div><dt>Required dependencies</dt><dd>none</dd></div>
            <div><dt>API key or embedding model</dt><dd>not required</dd></div>
            <div><dt>License</dt><dd>Apache 2.0</dd></div>
          </dl>
        </div>
        <div className="term">
          <Tabs items={INSTALL.tabs} active={active} select={setActive} prefix="install" label="Install for" />
          {INSTALL.tabs.map((tab, i) => (
            <div key={tab.id} role="tabpanel" id={`install-panel-${i}`} aria-labelledby={`install-tab-${i}`} hidden={active !== i}>
              <div className="term-body">
                <Code code={tab.code} />
                <CopyButton text={tab.code} label={`Copy the ${tab.label} commands`} />
              </div>
              <p className="term-text">{tab.text}</p>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}

/* ------------------------------------------------------------------ Questions and close */

function Questions() {
  return (
    <section className="section" id="questions" aria-labelledby="questions-title">
      <div className="wrap faq-wrap">
        <h2 id="questions-title">Questions about Teresis</h2>
        <div className="faq">
          {FAQ.map((item, i) => <details key={item.q} open={i === 0}><summary>{item.q}</summary><p>{item.a}</p></details>)}
        </div>
      </div>
    </section>
  );
}

const NAV: NavLink[] = [
  {href: '#write-path', label: 'Write path'},
  {href: '#rows', label: 'Rows'},
  {href: '#clients', label: 'Works with'},
  {href: '#benchmarks', label: 'Benchmarks'},
  {href: `${BASE}compare/`, label: 'Compare'},
  {href: GITHUB, label: 'GitHub', external: true},
];

export function App() {
  const [active, setActive] = useState('');

  useEffect(() => {
    const sections = [...document.querySelectorAll<HTMLElement>('main > section[id]')];
    const observer = new IntersectionObserver((entries) => {
      const visible = entries.filter((e) => e.isIntersecting).sort((a, b) => b.intersectionRatio - a.intersectionRatio)[0];
      if (visible) setActive(visible.target.id);
    }, {rootMargin: '-30% 0px -55% 0px', threshold: [0, 0.2, 0.5]});
    sections.forEach((s) => observer.observe(s));
    return () => observer.disconnect();
  }, []);

  return (
    <>
      <a className="skip-link" href="#main">Skip to content</a>
      <SiteNav home="#top" links={NAV} active={active} />
      <main id="main">
        <Hero />
        <WritePath />
        <Rows />
        <Clients />
        <Benchmarks />
        <Install />
        <Questions />
      </main>
      <SiteFooter home="#top">
        <div className="close">
          <h2>Tell your agents once. <span>They keep it.</span></h2>
          <div className="close-side">
            <Lotus pad={0} className="close-lotus" />
            <div className="hero-cmd">
              <code><b>$ </b>pipx install git+https://<wbr />github.com/<wbr />raitoxlol/<wbr />teresis.git</code>
              <CopyButton text={PIPX} label="Copy the pipx install command" />
            </div>
            <a className="link" href={GITHUB} target="_blank" rel="noopener noreferrer">Read the source on GitHub <Arrow /></a>
          </div>
        </div>
      </SiteFooter>
    </>
  );
}
