"use strict";

const $ = selector => document.querySelector(selector);
const esc = value => String(value ?? "").replace(/[&<>"']/g, c =>
  ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c]));
const paths = {
  home: "M3 10 12 3l9 7v10H3ZM9 20v-7h6v7",
  message: "M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H9l-6 3V6a2 2 0 0 1 2-2ZM8 9h8M8 13h5",
  browse: "M3 4h7v7H3ZM14 4h7v7h-7ZM3 15h7v5H3ZM14 15h7v5h-7Z",
  search: "M17 10A7 7 0 1 1 3 10a7 7 0 1 1 14 0Zm-2 5 6 6",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v5l3 2",
  sessions: "M4 4h12a2 2 0 0 1 2 2v6a2 2 0 0 1-2 2H9l-5 3V6a2 2 0 0 1 2-2Zm14 8h2v8l-4-2h-8v-2",
  up: "m7 14 5-5 5 5",
  review: "M4 4h16v16H4ZM8 12l3 3 5-6",
  compare: "M8 4 4 8l4 4M5 8h13m-2 4 4 4-4 4m3-4H6",
  blocks: "m12 3 9 5-9 5-9-5Zm-9 9 9 5 9-5M3 16l9 5 9-5",
  graph: "M10 5a2 2 0 1 0 4 0 2 2 0 1 0-4 0ZM3 18a2 2 0 1 0 4 0 2 2 0 1 0-4 0Zm14 0a2 2 0 1 0 4 0 2 2 0 1 0-4 0ZM11 7 6 16m7-9 5 9M7 18h10",
  folder: "M3 5h7l2 3h9v11H3ZM3 10h18",
  down: "m7 10 5 5 5-5",
  right: "m9 6 6 6-6 6",
  arrow: "M4 12h16m-7-7 7 7-7 7",
  back: "M20 12H4m7-7-7 7 7 7",
  plus: "M12 4v16M4 12h16",
  close: "m6 6 12 12M18 6 6 18",
  menu: "M4 6h16M4 12h16M4 18h16",
  refresh: "M20 4v6h-6m6 0a8 8 0 1 0-1 7",
  bookmark: "M6 3h12v18l-6-4-6 4Z",
  pin: "m15 3 6 6-4 1-4 5-1 4-7-7 4-1 5-4ZM9 15l-6 6",
  copy: "M8 8h12v13H8ZM16 5V3H4v13h1",
  database: "M4 6a8 3 0 1 0 16 0A8 3 0 1 0 4 6Zm0 0v12a8 3 0 1 0 16 0V6M4 12a8 3 0 1 0 16 0",
};
function icon(name) {
  return `<svg aria-hidden="true" viewBox="0 0 24 24"><path d="${paths[name]}"/></svg>`;
}
document.querySelectorAll("[data-icon]").forEach(el => el.innerHTML = icon(el.dataset.icon));

const headings = {
  resume: "Project <em>memory</em>", ask: "Ask <em>Teresis</em>", browse: "Browse <em>memories</em>",
  recall: "Recall", timeline: "Timeline", review: "Review <em>queue</em>",
  conflicts: "Possible <em>conflicts</em>", blocks: "Core <em>blocks</em>", graph: "Memory <em>graph</em>",
  sessions: "Past <em>sessions</em>",
};
const journal = document.body.dataset.journal === "true";
const state = {view: journal ? "browse" : "resume", scope: journal ? "global" : "", query: "", kind: "", offset: 0, mark: "", active: true};
const pageSize = 20;
let scopes = [], stats, pendingRead, pendingLogin, refreshId = 0, toastTimer;

if (journal) {
  $(".scope-picker").hidden = true;
  document.querySelectorAll("nav button").forEach(button => {
    button.hidden = !["browse", "recall"].includes(button.dataset.view);
    button.removeAttribute("aria-current");
  });
  $('nav [data-view="browse"]').setAttribute("aria-current", "page");
  $("nav p:last-of-type").hidden = true;
  $("#heading").innerHTML = headings.browse;
}

function toast(message) {
  clearTimeout(toastTimer);
  const el = $("#toast");
  el.textContent = message;
  el.hidden = false;
  toastTimer = setTimeout(() => el.hidden = true, 3400);
}

$("#cancel-auth").onclick = () => $("#auth").close();

function signIn() {
  if (!pendingLogin) {
    const auth = $("#auth");
    auth.returnValue = "";
    auth.showModal();
    pendingLogin = new Promise(resolve => {
      auth.onclose = () => {
        const token = auth.returnValue === "unlock" ? auth.querySelector("input").value.trim() : "";
        auth.querySelector("form").reset();
        pendingLogin = null;
        resolve(token);
      };
    });
  }
  return pendingLogin;
}

async function api(path, {body, signal} = {}) {
  const send = token => fetch("/api/" + path, {
    signal, method: body ? "POST" : "GET",
    headers: {...(body ? {"Content-Type": "application/json"} : {}), ...(token ? {Authorization: "Bearer " + token} : {})},
    body: body ? JSON.stringify(body) : undefined,
  });
  const token = sessionStorage.getItem("teresis_token");
  let response = await send(token);
  if (response.status === 401) {
    const current = sessionStorage.getItem("teresis_token");
    const next = current !== token && current ? current : await signIn();
    if (!next) throw new Error("Studio is locked. Refresh to sign in.");
    response = await send(next);
    if (response.status !== 401) sessionStorage.setItem("teresis_token", next);
  }
  if (!response.ok) {
    const error = new Error((await response.json().catch(() => ({}))).error || response.statusText);
    error.status = response.status;
    throw error;
  }
  return response.json();
}
const post = (path, body) => api(path, {body});
const memoryPath = id => "memories/" + encodeURIComponent(id);

function setMenu(open) {
  $("#menu").setAttribute("aria-expanded", String(open));
  $("#navigation").classList.toggle("visible", open);
}

function canResume(name) {
  return !scopes.some(s => s.scope === name && s.resumable === false);
}

let renderedScopes, renderedScope;
function scopeOptions() {
  if (journal) return;
  if (!state.scope && state.view === "resume") {
    state.scope = scopes.find(s => s.resumable !== false)?.scope || scopes[0]?.scope || "global";
  }
  const picker = $("#scope");
  // Refresh replaces scopes. A new selection can add or retire a missing scope.
  if (scopes !== renderedScopes || state.scope !== renderedScope) {
    const choices = new Set(scopes.map(r => r.scope));
    if (state.scope) choices.add(state.scope);
    picker.replaceChildren();
    choices.forEach(name => picker.add(new Option(name, name)));
    renderedScopes = scopes;
    renderedScope = state.scope;
  }
  const hasAll = picker.firstElementChild?.value === "";
  if (state.view === "resume") {
    if (hasAll) picker.firstElementChild.remove();
  } else if (!hasAll) picker.prepend(new Option("All scopes", ""));
  if (picker.value !== state.scope) picker.value = state.scope;
  picker.title = state.scope || "All scopes";
}

function setResultsBusy(busy) {
  const results = $("#results");
  results.inert = busy;
  results.setAttribute("aria-busy", String(busy));
}

function showLoading() {
  const home = state.view === "resume" && !state.mark;
  const label = !stats ? "Opening your workspace…" : state.view === "ask" ? "Looking for sources…" : "Loading…";
  $("#notice").textContent = label;
  const rows = '<div class="placeholder"></div>'.repeat(4);
  const list = `<div><p class="loading">${label}</p>${rows}</div>`;
  $("#results").innerHTML = home
    ? `<div class="home loading-home">${list}<div class="loading-checkpoint"></div></div>` : list;
}

async function refresh() {
  const id = ++refreshId;
  pendingRead?.abort();
  setResultsBusy(true);
  showLoading();
  try {
    const [info, choices] = await Promise.all([api("stats"), api("scopes")]);
    if (id !== refreshId) return;
    stats = info;
    $("#demo").hidden = !stats.demo && !journal;
    if (journal) $("#demo").textContent = `Native journal · ${stats.journal}`;
    if (state.scope && !canResume(state.scope) && !choices.some(s => s.scope === state.scope)) {
      choices.push({scope: state.scope, n: 0, resumable: false});
    }
    scopes = choices;
    $("#ver").textContent = `${stats.active} active · v${stats.version}`;
    $("#reviewCount").hidden = !stats.review;
    $("#reviewCount").textContent = stats.review;
    $("#database").textContent = journal ? "Native journal" : stats.demo ? "Practice database" : "Local database";
    scopeOptions();
    await load();
  } catch (err) {
    if (id === refreshId) {
      $("#ver").textContent = "Disconnected";
      showError(err);
    }
  }
}

function navigate(view, query = "") {
  Object.assign(state, {view, query, offset: 0, kind: "", mark: "", active: true});
  setMenu(false);
  document.querySelectorAll("nav button").forEach(b => {
    if (b.dataset.view === view) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  $("#heading").innerHTML = headings[view];
  scopeOptions();
  showControls();
  load();
  window.scrollTo(0, 0);
  if (view === "ask" || view === "recall") $("#q").focus();
  else $("#main").focus({preventScroll: true});
}

function showError(err) {
  setResultsBusy(false);
  $("#notice").textContent = "";
  const reason = err.message === "Failed to fetch" ? "Check that Studio is still running on this computer." : err.message;
  $("#results").innerHTML = `<div class="empty"><h2>Couldn’t load this view</h2><p role="alert">${esc(reason)}</p>
    <button data-action="retry">${icon("refresh")}Try again</button></div>`;
}

async function load(focusTarget) {
  pendingRead?.abort();
  const {signal} = pendingRead = new AbortController();
  const read = async (path, params = {}) => {
    const fetchPage = options => api(path + "?" + new URLSearchParams({scope: state.scope, ...options}), {signal});
    const page = await fetchPage(params);
    if (signal.aborted || !params.offset || page.items.length) return page;
    // A change in another session, or resolving the last item, can empty the final page.
    const total = page.total ?? page.counts.added + page.counts.revised + page.counts.edited;
    state.offset = Math.max(0, Math.floor((total - 1) / pageSize) * pageSize);
    return total ? fetchPage({...params, offset: state.offset}) : page;
  };
  const results = $("#results");
  const restoreFocus = results.contains(document.activeElement);
  setResultsBusy(true);
  const timer = setTimeout(() => {
    if (!signal.aborted) showLoading();
  }, 160);
  try {
    const html = await renderView(read);
    if (signal.aborted) return;
    results.innerHTML = html;
    $("#notice").textContent = results.querySelector(".summary,h2,.empty")?.textContent || "Results updated";
  } catch (err) {
    if (!signal.aborted) showError(err);
  } finally {
    clearTimeout(timer);
    if (!signal.aborted) {
      setResultsBusy(false);
      // Only restore focus if the control we replaced still owned it.
      if (restoreFocus && document.activeElement === document.body) {
        (focusTarget?.() || results).focus();
      }
    }
  }
}

$("#menu").onclick = e => setMenu(e.currentTarget.getAttribute("aria-expanded") !== "true");
$("#scope").onchange = e => {
  state.scope = e.target.value;
  e.target.title = state.scope || "All scopes";
  state.offset = 0;
  state.mark = "";
  setMenu(false);
  showControls();
  load();
};
$("#refresh").onclick = refresh;
function createRecord() {
  if (state.view === "blocks") editBlock();
  else editMemory();
}
$("#new").onclick = createRecord;
$("#info").onclick = () => {
  if ($("#navigation").classList.contains("visible")) $("#menu").focus();
  setMenu(false);
  if (stats) showStats();
  else refresh();
};
document.addEventListener("keydown", e => {
  if ($("dialog[open]")) return;
  if (e.key === "Escape" && $("#navigation").classList.contains("visible")) {
    setMenu(false);
    $("#menu").focus();
  }
  if (e.key === "/" && !e.altKey && !e.metaKey && !e.ctrlKey && !e.target.matches("input, textarea, select")) {
    e.preventDefault();
    if (!$("#q")) navigate(journal ? "recall" : "ask");
    $("#q").focus();
  }
});
async function copyReport(button) {
  const text = button.dataset.copy;
  try {
    await navigator.clipboard.writeText(text);
    toast("Copied to clipboard");
  } catch {
    if (!button.isConnected || button.closest("[inert]") || panel.open) return;
    showPanel(button.textContent, `<p>Clipboard access is unavailable. Copy the selected text below.</p>
      <textarea readonly rows="12" aria-label="Text to copy">${esc(text)}</textarea>`);
    $("#detail textarea").select();
  }
}

document.addEventListener("click", e => {
  const button = e.target.closest("button");
  if (!button || button.disabled) return;
  if (button.dataset.conflictAction) return resolveConflict(button);
  // A dialog handler may already have replaced the clicked button.
  if (e.composedPath().some(node => node.tagName === "DIALOG")) return;
  const {view, open, entity, action} = button.dataset;
  if (view) { openSession = null; navigate(view, button.dataset.query || ""); }
  else if (button.dataset.session) {
    const [ref, seq] = button.dataset.session.split("#");
    openSession = {ref, focus: seq === undefined ? null : Number(seq), before: 3, after: 3};
    load(() => $(".thread .focus") || $("[data-action=back-sessions]"));
  } else if (action === "back-sessions") {
    const {ref, focus} = openSession;
    const key = focus === null ? ref : `${ref}#${focus}`;
    openSession = null;
    load(() => [...document.querySelectorAll("[data-session]")].find(row => row.dataset.session === key));
  } else if (action === "thread-earlier" || action === "thread-later") {
    const earlier = action === "thread-earlier";
    const edge = earlier ? button.nextElementSibling : button.previousElementSibling;
    openSession[earlier ? "before" : "after"] += 6;
    load(() => {
      const anchor = document.getElementById(edge.id);
      return earlier ? anchor?.previousElementSibling : anchor?.nextElementSibling;
    });
  } else if (action === "index-sessions") indexSessions(button);
  else if (open) openMemory(open);
  else if (entity) navigate("recall", entity);
  else if (button.dataset.copy) copyReport(button);
  else if (action === "retry") {
    $("#refresh").focus();
    refresh();
  } else if (action === "create") createRecord();
  else if (action === "clear") {
    navigate(state.view);
    $("#q").focus();
  } else if (action === "citations") checkCitations();
  else if (action === "page") {
    state.offset = Number(button.dataset.offset);
    load();
    $("#main").focus({preventScroll: true});
    window.scrollTo(0, 0);
  } else if (action === "expand") {
    button.setAttribute("aria-expanded", String(button.getAttribute("aria-expanded") !== "true"));
  } else if (action === "checkpoint") saveCheckpoint();
  else if (action === "compare" || action === "overview") {
    state.offset = 0;
    state.mark = action === "compare" ? $("#mark").value : "";
    load(() => {
      if (action === "compare") return $("[data-action=overview]");
      return $(".fold")?.offsetWidth ? $(".fold") : $("[data-action=compare]");
    });
  } else if (action === "drop") dropCheckpoint($("#mark").value);
  else if (button.dataset.reviewAction) reviewMemory(button);
  else if (action === "pair") showPanel("Compare records", button.nextElementSibling.innerHTML);
});
