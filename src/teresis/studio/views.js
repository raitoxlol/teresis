const kinds = ["fact", "preference", "decision", "procedure", "lesson", "event", "episode", "candidate"];
const kindOptions = () => kinds.map(kind => `<option>${kind}</option>`).join("");
const badge = (text, gold = false) => `<span class="badge${gold ? " gold" : ""}">${esc(text)}</span>`;
const fmt = (time, full = false) => {
  if (time == null) return "—";
  const date = new Date(time * 1000);
  return isNaN(date) ? "—" : date.toLocaleString(undefined,
    full ? {dateStyle: "medium", timeStyle: "short"} : {month: "short", day: "numeric", year: "numeric"});
};
const empty = (title, hint = "", action = "") => `<div class="empty"><h2>${esc(title)}</h2>
  ${hint ? `<p>${esc(hint)}</p>` : ""}${action}</div>`;
const addMemory = `<button data-action="create">${icon("plus")}Add a memory</button>`;
const clearFilters = `<button data-action="clear">Clear filters</button>`;
const summary = text => `<p class="summary">${esc(text)}</p>`;
const statusLabel = value => ({needs_recheck: "Needs a check", superseded: "Replaced", candidate: "In review"})[value] || value;

function showControls() {
  const {view, query} = state;
  const create = view === "blocks" ? "New block" : "New memory";
  $("#new").setAttribute("aria-label", create);
  $("#new span:last-child").textContent = create;
  const ask = view === "resume" || view === "ask";
  const search = ask || view === "recall" || view === "sessions";
  const filters = !journal && !ask && !["blocks", "graph", "sessions"].includes(view);
  const label = journal ? "Search by text or exact key" : ask ? "Ask about your memories"
    : (view === "recall" ? "Recall related memories"
    : (view === "sessions" ? "Search all projects" : "Filter by text"));
  const holder = $("#controls");
  holder.innerHTML = view === "blocks" ? "" : `
    <form role="search" class="toolbar">
      <div class="query${ask ? " question" : ""}">
        ${icon(ask ? "message" : "search")}
        <input id="q" name="query" type="search" aria-label="${label}" aria-keyshortcuts="/" placeholder="${label}…" autocomplete="off"
               value="${esc(view === "resume" ? "" : query)}" maxlength="2048" ${search ? "required" : ""}>
        <kbd aria-hidden="true">/</kbd>
        ${search ? `<button class="submit" aria-label="${ask ? "Ask" : view === "sessions" ? "Search sessions" : "Recall"}" type="submit">${icon("arrow")}</button>` : ""}
      </div>
      ${filters ? `<select id="kind" aria-label="Memory kind"><option value="">All kinds</option>${kindOptions()}</select>` : ""}
      ${!journal && view === "browse" ? `<select id="life" aria-label="Show versions">
        <option value="active">Active only</option><option value="all">Include past versions</option></select>` : ""}
      ${view === "conflicts" ? `<select id="life" aria-label="Show conflicts">
        <option value="active">For review</option><option value="kept">Kept both</option></select>` : ""}
    </form>`;
  if (view === "blocks") return;
  const form = holder.querySelector("form");
  const input = $("#q");
  function apply() {
    clearTimeout(timer);
    const q = input.value.trim();
    if (view === "resume") {
      if (q) navigate("ask", q);
      return;
    }
    state.offset = 0;
    state.query = q;
    openSession = null;
    load();
  }
  let timer;
  form.onsubmit = e => {
    e.preventDefault();
    apply();
  };
  input.oninput = () => {
    clearTimeout(timer);
    if (!search) timer = setTimeout(() => { if (form.isConnected) apply(); }, 200);
    else if (!input.value && view !== "resume") apply();
  };
  if (filters) {
    $("#kind").value = state.kind;
    $("#kind").onchange = e => { state.kind = e.target.value; apply(); };
  }
  if ($("#life")) {
    $("#life").selectedIndex = state.active ? 0 : 1;
    $("#life").onchange = e => { state.active = e.target.value === "active"; apply(); };
  }
}

function paging(data, offset = state.offset, size = pageSize) {
  if (!offset && !data.more) return "";
  const button = (label, to, show) => `<button data-action="page" data-offset="${esc(to)}" ${show ? "" : "disabled"}>${label}</button>`;
  return `<div class="paging">${button("Previous", Math.max(0, offset - size), offset > 0)}
    <span>${data.items.length ? `${offset+1}–${offset+data.items.length}` : 0} of ${esc(data.total)}</span>
    ${button("Next", data.next_offset, data.more)}</div>`;
}

function memoryRow(m, {cite = false, long = false} = {}) {
  if (journal && m.status === "hidden") {
    return '<div class="memory-row"><span class="subtle">Memory hidden by safety checks.</span></div>';
  }
  const tags = [
    m.pinned && `<span class="pin">${icon("pin")}<span>Pinned</span></span>`,
    m.status && m.status !== "current" && badge(statusLabel(m.status), true),
    m.change && badge(m.change, true), `<span class="kind">${esc(m.kind)}</span>`,
    m.key && `<code>${esc(m.key)}</code>`,
    m.scope && m.scope !== state.scope && `<span>${esc(m.scope)}</span>`,
    !journal && `<span class="when">${fmt(state.view === "timeline" ? m.created_at : m.updated_at ?? m.created_at)}</span>`,
  ].filter(Boolean);
  return `<button class="memory-row" data-open="${esc(m.id)}">
    <span class="row-body">
      <span class="content${long ? "" : " clamp"}${m.status === "superseded" ? " past" : ""}">${esc(m.content)}</span>
      <span class="meta">${tags.join("")}</span>
      ${cite ? `<span class="cite">Source ${cite} · ${m.origin === "user-explicit-tool" ? "Saved by the user" : esc(m.origin)} · <code>${esc(m.id)}</code></span>` : ""}
    </span>${icon("right")}</button>`;
}

function checkpointPanel(marks) {
  const selected = marks.find(m => m.name === state.mark) || marks[0];
  const options = marks.map(m =>
    `<option ${m === selected ? "selected" : ""}>${esc(m.name)}</option>`).join("");
  return `<aside class="meadow" aria-label="Checkpoints">
    <button class="mobile fold" aria-expanded="false" aria-controls="checkpoint-actions" data-action="expand">
      ${icon("bookmark")}<span>Checkpoints</span>${badge(marks.length)}${icon("down")}
    </button>
    <div id="checkpoint-actions" class="checkpoint">
      <h2>Checkpoints ${badge(marks.length)}</h2>
      ${selected ? `
        <select id="mark" aria-label="Checkpoint">${options}</select>
        <div class="mark-info">${marks.map(m => `<p ${m === selected ? "" : "hidden"}>
          <span>${fmt(m.saved_at, true)}</span><span>${esc(m.size)} ${m.size === 1 ? "memory" : "memories"}</span></p>`).join("")}</div>
        <div class="actions">
          <button data-action="compare">Compare</button>
          <button class="quiet" data-action="drop">Drop</button>
        </div>` : `<p>Save a checkpoint to see what changes between visits.</p>`}
      ${marks.length < 8 ? `<button class="${selected ? "quiet" : ""}" data-action="checkpoint">
        ${icon("plus")}Save checkpoint</button>` : '<p>Drop a checkpoint to save another.</p>'}
    </div>
  </aside>`;
}

$("#results").addEventListener("change", e => {
  if (e.target.id === "mark") {
    document.querySelectorAll(".mark-info p").forEach((p, i) => p.hidden = i !== e.target.selectedIndex);
  }
});

function copyButton(label, text) {
  return `<button class="quiet" data-copy="${esc(text)}">${icon("copy")}${label}</button>`;
}

async function resumeView(read) {
  if (!canResume(state.scope)) {
    return `<section class="empty"><h2>Memories in ${esc(state.scope)}</h2>
      <p>Resume needs a project path like <code>project/atlas</code>.
        You can still browse these memories or ask about them above.</p>
      <button data-view="browse">Browse this scope ${icon("arrow")}</button></section>`;
  }
  if (state.mark) {
    const data = await read("changes", {name: state.mark, offset: state.offset, limit: pageSize, brief: 1});
    const {added, revised, edited, unavailable} = data.counts;
    const counts = `${added} added · ${revised} revised · ${edited} edited · ${unavailable} unavailable`;
    const text = unavailable ? "<p class='subtle'>Unavailable memories are counted without revealing their contents.</p>" : "";
    return `<div class="section-head"><h2>Since ${esc(data.checkpoint.name)}</h2>
      <div class="actions">
        ${copyButton("Copy changes", data.markdown)}
        <button class="quiet" data-action="overview">${icon("back")}Overview</button>
      </div></div>
      ${summary(counts)}${text}
      ${data.items.map(m => memoryRow(m, {long: true})).join("") || empty("No visible changes")}
      ${paging({...data, total: added + revised + edited})}`;
  }
  const data = await read("resume", {limit: 6, brief: 1});
  return `<div class="home">
    <section class="highlights">
      <div class="section-head"><h2>Pinned &amp; recent</h2>
        ${data.highlights.length ? copyButton("Copy brief", data.markdown) : ""}
      </div>
      ${data.highlights.map(m => memoryRow(m, {long: true})).join("") || empty("No highlights yet",
        "Add a fact or pin a preference here. Conversations and notes in review stay separate.", addMemory)}
      <div class="actions browse-actions">
        <button class="quiet" data-view="browse">Browse all ${icon("arrow")}</button>
        <button class="quiet" data-action="citations">${icon("review")}Check citations</button>
      </div>
      ${data.goals?.length ? goalOverview(data.goals) :
        `<details><summary>Optional workflows</summary>
         <p class="subtle">Track recurring work across agents in this project.</p>
         ${goalButton("create", "New goal")}</details>`}
    </section>
    ${checkpointPanel(data.checkpoints)}
  </div>`;
}

async function askView(read) {
  if (!state.query) {
    const intro = empty("What would you like to know?",
      "Ask about a name, place or detail. Teresis quotes matching memories with their sources using local search.");
    if (!stats?.demo || (state.scope && state.scope !== "project/atlas")) return intro;
    const questions = ["When does the last ferry leave?", "Where do we meet?", "What color is the ticket booth?"];
    return intro + '<div class="actions examples">' + questions.map(q =>
      `<button data-view="ask" data-query="${esc(q)}">${esc(q)}</button>`).join("") + "</div>";
  }
  const data = await read("ask", {q: state.query, budget: 1600, limit: 8});
  if (data.status === "no_match" || data.status === "over_budget") {
    const missing = data.status === "no_match";
    return empty(missing ? "No clear match" : "A matching record is too long",
      missing ? "Try a more specific word or search related memories in parent scopes." : "Open Recall to read the entire memory.",
      `<button data-view="recall" data-query="${esc(state.query)}">${icon("search")}Search with Recall</button>`);
  }
  const review = data.status === "needs_review";
  const warning = !review ? "" : `<div class="warning">${data.conflicts.length
    ? "These sources may disagree. Check them before you rely on the answer."
    : "The conflicting records don’t fit together here. Open Recall to compare the full versions."}</div>`;
  const notes = data.conflicts.map(({ids, reason, ask_token}) => {
    const [a, b] = ids.map(id => data.items.findIndex(m => m.id === id));
    const label = data.conflicts.length === 1 ? "Compare pair" : `Compare ${a + 1} and ${b + 1}`;
    return `<div class="section-head comparison"><p class="subtle">${esc(reason)}</p>
      <button data-action="pair">${label}</button>
      <template>${conflictRow({newer: data.items[a], older: data.items[b], reason, ask_token})}</template></div>`;
  }).join("");
  return `<div class="section-head"><h2>${review ? "Needs review" : "Cited memories"}</h2>
    ${data.items.length ? copyButton("Copy citations", data.text.replace(/^/gm, "    ")) : ""}</div>
    ${warning}${data.items.map((m, i) => memoryRow(m, {cite: i + 1, long: true})).join("")}${notes}`;
}

function entityChips(entities) {
  if (!entities?.length) return "";
  return `<section class="entities"><h2>Entities</h2><div class="actions">${entities.map(e =>
    `<button title="${esc(e.kind)}" data-entity="${esc(e.key)}">${esc(e.name)} ${esc(e.memories)}</button>`
  ).join("")}</div></section>`;
}

function reviewRow(r) {
  const days = n => {
    const value = Number(n).toFixed(1).replace(/\.0$/, "");
    return value + (value === "1" ? " day" : " days");
  };
  const age = r.age_days < 1 ? "Less than a day old" : days(r.age_days) + " old";
  const seen = r.sessions ? `Seen in ${esc(r.sessions)} ${r.sessions === 1 ? "session" : "sessions"} over ${days(r.days)}` : "No sessions recorded";
  const fields = (r.lesson_fields || []).map(([key, value]) => `<p><strong>${esc(key)}</strong> ${esc(value)}</p>`);
  return `<article class="review" data-id="${esc(r.id)}" data-revision="${esc(r.revision)}">
    <div class="meta">
      ${badge(r.intended_kind || r.kind)}${badge(r.trust)}${esc(r.origin)}
      ${r.legacy ? badge("Unreviewed") : ""}
      ${r.days_to_expire != null ? badge(days(r.days_to_expire) + " left", true) : ""}
    </div>
    <button class="record-link content" data-open="${esc(r.id)}">${esc(r.content)}</button>${fields.join("")}
    <p class="subtle">${esc(r.scope)} · ${age} · ${seen}</p>
    <div class="actions"><button data-review-action="promote">Promote</button>
      <button class="quiet" data-review-action="reject">Reject</button></div>
  </article>`;
}

function conflictRow(pair) {
  const side = (m, title) => `<button class="side" data-open="${esc(m.id)}" data-revision="${esc(m.revision)}">
    <span class="meta">${badge(title)} ${esc(m.kind)} · ${fmt(m.updated_at ?? m.created_at)}
      ${m.status && m.status !== "current" ? badge(statusLabel(m.status), true) : ""}</span>
    <span class="content">${esc(m.content)}</span></button>`;
  const [first, second] = pair.reason ? ["First", "Second"] : ["Newer", "Older"];
  const label = pair.token ? `Kept both · ${fmt(pair.dismissed_at, true)}` :
    (pair.reason || `${Math.round(pair.similarity * 100)}% overlap`);
  const actions = pair.token
    ? `<button data-conflict-action="reopen" data-token="${esc(pair.token)}">Reopen pair</button>`
    : `<button data-conflict-action="first">Keep ${first.toLowerCase()}</button>
       <button data-conflict-action="second">Keep ${second.toLowerCase()}</button>
       <button class="quiet" data-conflict-action="dismiss">${pair.reason ? "Keep both" : "Not a conflict"}</button>`;
  return `<article class="pair"${pair.ask_token ? ` data-ask-token="${esc(pair.ask_token)}"` : ""}>
    <p class="subtle">${esc(pair.newer.scope)} · ${esc(label)}</p>
    <div class="columns">${side(pair.newer, first)}${side(pair.older, second)}</div>
    <div class="actions">${actions}</div>
  </article>`;
}

const harnessName = h => ({"claude-code": "Claude Code", codex: "Codex", hermes: "Hermes"})[h] || h;
const projectName = p => (p || "").split("/").filter(Boolean).pop() || "—";
const fmtAt = iso => {
  const d = new Date(iso);
  return isNaN(d) ? "—" : d.toLocaleString(undefined, {dateStyle: "medium", timeStyle: "short"});
};
let openSession = null, lastIndex = "";

async function indexSessions(button) {
  button.disabled = true;
  button.textContent = "Indexing…";
  try {
    const res = await post("sessions/index", {});
    lastIndex = Object.values(res.harnesses).map(s =>
      `${s.sessions} sessions, ${s.messages_added} messages added`).join(" · ");
    toast("Sessions indexed");
    if (button.isConnected) load();
  } catch (err) {
    if (button.isConnected) showError(err);
  }
}

function sessionRow(s) {
  return `<button class="memory-row" data-session="${esc(s.ref)}">
    <span class="row-body"><span class="content clamp">${esc(s.title || "Untitled session")}</span>
      <span class="meta">${badge(harnessName(s.harness))}${esc(projectName(s.project))}
        <span>${esc(s.messages)} ${s.messages === 1 ? "message" : "messages"}</span>
        <span class="when">${fmt(s.ended_at ?? s.started_at)}</span></span></span>${icon("right")}</button>`;
}

async function sessionThread(read) {
  const {ref, focus, before, after} = openSession;
  const fullRef = focus === null ? ref : `${ref}#${focus}`;
  const data = await read("sessions", {ref: fullRef, before, after});
  const s = data.session;
  const bubbles = data.messages.map(m =>
    `<div id="message-${esc(m.seq)}" tabindex="-1" class="bubble ${m.role === "user" ? "mine" : "theirs"}${m.seq === focus ? " focus" : ""}">
      <p class="bubble-meta">${m.role === "user" ? "You" : harnessName(s.harness)} · ${fmtAt(m.at)}</p>
      <p>${esc(m.text)}</p></div>`).join("");
  return `<div class="section-head"><h2>${esc(s.title || "Past session")}</h2>
      <div class="actions">${copyButton("Copy ref", fullRef)}
        <button class="quiet" data-action="back-sessions">${icon("back")}Results</button></div></div>
    ${summary(`${harnessName(s.harness)} · ${projectName(s.project)} · ${s.messages} messages`)}
    <div class="thread">
      ${data.more_before ? `<button class="quiet" data-action="thread-earlier">${icon("up")}Earlier</button>` : ""}
      ${bubbles}
      ${data.more_after ? `<button class="quiet" data-action="thread-later">${icon("down")}Later</button>` : ""}
    </div>`;
}

async function sessionsView(read) {
  if (openSession) return sessionThread(read);
  const data = await read("sessions", {q: state.query, limit: pageSize});
  if (!data.installed) {
    return `<section class="empty"><h2>Nothing indexed yet</h2>
      <p>Indexing reads the Claude Code, Codex and Hermes conversations already on this computer.
        It keeps only what you and the assistant wrote. Nothing leaves the machine.</p>
      ${stats?.demo ? "<p>The practice project already has sample sessions.</p>" :
        '<button class="primary" data-action="index-sessions">Index my sessions</button>'}</section>`;
  }
  const updater = stats?.demo ? "" : `<p class="subtle sync-note">
    ${lastIndex ? `Indexed: ${esc(lastIndex)} · ` : ""}
    <button class="quiet" data-action="index-sessions">${icon("refresh")}Update</button></p>`;
  if (state.query) {
    return updater + (data.hits.map(h => `<button class="memory-row" data-session="${esc(h.ref)}">
        <span class="row-body"><span class="meta">${fmtAt(h.at)} · ${harnessName(h.harness)} ·
          ${esc(projectName(h.project))} · ${esc(h.role)}</span>
        <span class="content">${esc(h.snippet)}</span>
        <span class="cite"><code>${esc(h.ref)}</code></span></span>${icon("right")}</button>`).join("")
      || empty("No matching sessions", "Try a different word or phrase.",
        '<button data-action="clear">Clear search</button>'));
  }
  return updater + (data.sessions.map(sessionRow).join("")
    || empty("No sessions yet", "Sync again when more transcripts appear."));
}

async function renderView(read) {
  const {view, query, kind, offset, active} = state;
  if (view === "sessions") return sessionsView(read);
  if (view === "resume") return resumeView(read);
  if (view === "ask") return askView(read);
  if (view === "blocks") {
    const {blocks} = await read("blocks");
    if (!blocks.length) return empty("No blocks yet", "Pin a short note for this scope.",
      `<button data-action="create">${icon("plus")}Add a block</button>`);
    return summary("Pinned notes get priority when a prompt has room. Open a block to edit it or add a line.") +
      blocks.map(b => `<button class="memory-row" data-open="${esc(b.id)}">
      <span class="row-body"><strong>${esc(b.name)}</strong><span class="content">${esc(b.content)}</span>
      <span class="meta">${esc(b.uri)} · ${esc(b.chars)}/${esc(b.max_chars)} characters · ~${esc(b.tokens)} tokens · ${fmt(b.updated_at)}</span>
    </span>${icon("right")}</button>`).join("");
  }
  if (view === "graph") {
    const data = await read("graph", {q: query, limit: 50});
    const rows = data.relations.map(r => `<button class="memory-row" data-open="${esc(r.evidence_id)}">
      <span class="row-body"><span class="content">${esc(r.subject)} → <code>${esc(r.predicate)}</code> → ${esc(r.object)}</span>
      <span class="meta">${esc(r.scope)} · ${esc(r.evidence_id)} · ${fmt(r.created_at)}</span></span>${icon("right")}</button>`);
    if (query && !rows.length && !data.entities.length) return empty("No matching relations or entities", "", clearFilters);
    return (rows.join("") || empty("No typed relations here")) + entityChips(data.entities);
  }
  if (view === "recall" || (journal && query)) {
    if (!query) return empty("Find related memories", journal ? "Search this journal by name, topic or phrase. An exact key appears first."
      : "Search by name, topic or phrase. Recall also checks parent scopes.");
    const memories = await read("recall", {q: query, kind, limit: 50});
    return (memories.length ? summary(journal ? "Top matches in this journal" : "Top matches, including parent scopes") : "") +
      (memories.map(m => memoryRow(m)).join("") || empty("No matching memories", "Try a different name or phrase.", clearFilters));
  }
  const params = {page: 1, q: query, kind, limit: pageSize, offset};
  if (view === "browse" && active) params.active = 1;
  if (view === "conflicts") params.state = active ? "open" : "kept";
  const [data, entities] = await Promise.all([
    read(view === "browse" ? "memories" : view, params),
    !journal && view === "browse" && !query && !kind && !offset ? read("entities", {limit: 16}) : [],
  ]);
  const info = {
    review: [reviewRow, "Waiting for your review", "Nothing to review", "Auto-captured memories wait here until you promote or reject them."],
    conflicts: active
      ? [conflictRow, "Similar pairs among up to 2,000 records", "No possible conflicts found", "A match is a suggestion. You decide which version to keep."]
      : [conflictRow, "Pairs you kept", "No kept pairs", "Pairs you mark as separate memories appear here while both are active."],
    timeline: [m => memoryRow(m), "Newest first, including earlier versions", "No memories yet", ""],
    browse: [m => memoryRow(m), "Memories", "No active memories", journal ? "Add a memory to this journal." : "Add a memory, choose another scope or include past versions."],
  };
  const [row, label, title, hint] = info[view];
  if (!data.items.length) {
    if (query || kind) return empty("No matching memories", "Try a different word or memory kind.", clearFilters);
    if (view === "browse" && !active) return empty("No memories yet", "", addMemory) + entityChips(entities);
    return empty(title, hint, view === "browse" || view === "timeline" ? addMemory : "") + entityChips(entities);
  }
  return summary(`${label} · ${data.total.toLocaleString()}`) + data.items.map(row).join("") + paging(data) + entityChips(entities);
}

showControls();
refresh();
