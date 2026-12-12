"""Local memory inspector: `teresis ui` (stdlib only, binds to 127.0.0.1).

Read-mostly single-page app over the same SQLite file every agent uses: browse scopes,
search with the real recall engine, open a memory to see its versions and entities, and
pin / edit / forget without touching sqlite3 by hand.
"""

from __future__ import annotations

import hmac
import json
import math
import os
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from . import __version__
from . import lessons as _lessons
from . import review as _review
from .diff import word_diff_html
from .http import _MAX_BODY, _is_loopback, browser_allowed, json_content_type
from .text import error_text
from .store import MemoryStore, RevisionConflict

_INDEX = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>teresis · memory inspector</title>
<style>
  :root {
    --ochre: #A67A2A; --brass: #D9AF5B; --ink-ochre: #7C591B;
    --parchment: #FAF7F0; --vellum: #F2E8D2; --iron: #131210;
    --line: #E5DEC9; --muted: #6F6A5F;
    --font: ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif;
    --mono: ui-monospace, SFMono-Regular, Menlo, monospace;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --parchment: #131210; --vellum: #1D1A15; --iron: #F2EFE8;
      --line: #2E2A22; --muted: #A39C8E; --ochre: #D9AF5B; --ink-ochre: #D9AF5B;
    }
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: var(--parchment); color: var(--iron);
    font-family: var(--font); font-size: 14px; line-height: 1.45;
  }
  header {
    display: flex; align-items: center; gap: 12px; flex-wrap: wrap;
    padding: 14px 18px; border-bottom: 1px solid var(--line);
    position: sticky; top: 0; background: var(--parchment); z-index: 5;
  }
  .mark {
    width: 22px; height: 22px; border-radius: 6px; background: var(--ochre);
    display: grid; place-items: center; color: #131210; font-weight: 800; font-size: 12px;
  }
  .brand { font-weight: 700; letter-spacing: -0.01em; }
  .brand small { font-weight: 500; color: var(--muted); margin-left: 8px; font-family: var(--mono); font-size: 11px; }
  .spacer { flex: 1; }
  input, select, button, textarea {
    font: inherit; color: inherit; background: var(--vellum);
    border: 1px solid var(--line); border-radius: 8px; padding: 7px 10px;
  }
  input[type=search] { min-width: 240px; }
  button { cursor: pointer; }
  button:hover { border-color: var(--ochre); }
  button.primary { background: var(--ochre); border-color: var(--ochre); color: #131210; font-weight: 650; }
  main { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 420px); gap: 0; }
  @media (max-width: 900px) { main { grid-template-columns: 1fr; } }
  .list { padding: 12px 18px 40px; min-height: 60vh; }
  .detail { border-left: 1px solid var(--line); padding: 16px 18px 40px; min-height: 60vh; }
  @media (max-width: 900px) { .detail { border-left: 0; border-top: 1px solid var(--line); } }
  .stats { display: flex; gap: 14px; flex-wrap: wrap; color: var(--muted); font-size: 12px; font-family: var(--mono); }
  .stats b { color: var(--iron); font-weight: 700; }
  .row {
    display: grid; grid-template-columns: 1fr auto; gap: 10px;
    padding: 10px 12px; border: 1px solid transparent; border-bottom-color: var(--line);
    border-radius: 8px; cursor: pointer;
  }
  .row:hover { background: var(--vellum); }
  .row.sel { background: var(--vellum); border-color: var(--ochre); }
  .row .content { font-size: 13.5px; }
  .row .meta { font-family: var(--mono); font-size: 10.5px; color: var(--muted); margin-top: 3px; }
  .pill {
    display: inline-block; padding: 1px 7px; border-radius: 999px; font-size: 10px;
    font-weight: 650; letter-spacing: .04em; text-transform: uppercase;
    background: var(--vellum); border: 1px solid var(--line); color: var(--muted);
  }
  .pill.pinned { border-color: var(--ochre); color: var(--ink-ochre); }
  .pill.superseded { text-decoration: line-through; opacity: .7; }
  .pill.untrusted { border-color: var(--ochre); color: var(--ink-ochre); }
  .pill.expiring { border-color: var(--ochre); color: var(--ink-ochre); font-weight: 800; }
  .pill.expiring.urgent { background: var(--ochre); color: #131210; }
  .score { font-family: var(--mono); font-size: 11px; color: var(--ink-ochre); }
  h2 { font-size: 12px; text-transform: uppercase; letter-spacing: .07em; color: var(--muted); margin: 22px 0 8px; }
  .empty { color: var(--muted); padding: 26px 4px; }
  .kv { display: grid; grid-template-columns: 96px 1fr; gap: 4px 10px; font-size: 12.5px; }
  .kv dt { color: var(--muted); }
  .kv dd { margin: 0; font-family: var(--mono); font-size: 11.5px; word-break: break-word; }
  .chips { display: flex; gap: 6px; flex-wrap: wrap; }
  .chip { font-family: var(--mono); font-size: 11px; padding: 2px 8px; border-radius: 999px; border: 1px solid var(--line); background: var(--vellum); cursor: pointer; }
  .chip.explicit { border-color: var(--ochre); color: var(--ink-ochre); }
  .actions { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 14px; }
  .row .actions { margin-top: 8px; }
  .row .actions button, .conflict-card .actions button { padding: 4px 8px; font-size: 12px; }
  .conflict-card .actions { margin-top: 9px; }
  .history { display: flex; flex-direction: column; gap: 8px; }
  .ver { border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px; font-size: 12.5px; }
  .ver.current { border-color: var(--ochre); }
  .ver .meta { font-family: var(--mono); font-size: 10.5px; color: var(--muted); margin-top: 3px; }
  .toast {
    position: fixed; left: 50%; bottom: 22px; transform: translateX(-50%);
    background: var(--iron); color: var(--parchment); padding: 8px 14px; border-radius: 999px;
    font-size: 12.5px; opacity: 0; transition: opacity .2s; pointer-events: none;
  }
  .toast.on { opacity: 1; }
  .tabs { display: flex; gap: 6px; }
  .tabs button.on { border-color: var(--ochre); color: var(--ink-ochre); font-weight: 650; }
  .tabcount {
    display: inline-grid; place-items: center; min-width: 17px; height: 17px;
    margin-left: 5px; padding: 0 5px; border-radius: 999px;
    background: var(--ochre); color: #131210; font-family: var(--mono); font-size: 10px; font-weight: 750;
  }
  .tabcount[hidden] { display: none; }
  .conflict-card {
    padding: 12px; border: 1px solid var(--line); border-radius: 8px;
    margin-bottom: 10px; background: var(--parchment);
  }
  .conflict-card:hover { border-color: var(--ochre); }
  .conflict-head {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    margin-bottom: 9px; color: var(--muted); font-family: var(--mono); font-size: 11px;
  }
  .conflict-pair { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
  .conflict-memory {
    min-width: 0; padding: 9px 10px; border: 1px solid var(--line); border-radius: 7px;
    background: var(--vellum); cursor: pointer;
  }
  .conflict-memory:hover, .conflict-memory.sel { border-color: var(--ochre); }
  .conflict-memory .content { font-size: 13px; }
  .conflict-memory .meta { margin-top: 5px; color: var(--muted); font-family: var(--mono); font-size: 10.5px; }
  @media (max-width: 600px) { .conflict-pair { grid-template-columns: 1fr; } }
</style>
</head>
<body>
<header>
  <div class="mark">T</div>
  <div class="brand">teresis<small id="ver"></small></div>
  <div class="tabs">
    <button id="tabBrowse" class="on">Browse</button>
    <button id="tabSearch">Recall</button>
    <button id="tabBlocks">Blocks</button>
    <button id="tabTimeline">Timeline</button>
    <button id="tabGraph">Graph</button>
    <button id="tabReview">Review <span class="tabcount" id="reviewCount" hidden>0</span></button>
    <button id="tabConflicts">Conflicts <span class="tabcount" id="conflictCount" hidden>0</span></button>
  </div>
  <input id="q" type="search" placeholder="Search memories…" />
  <select id="scope"><option value="">all scopes</option></select>
  <select id="kind">
    <option value="">all kinds</option>
    <option>fact</option><option>preference</option><option>decision</option>
    <option>procedure</option><option>lesson</option><option>event</option><option>episode</option>
  </select>
  <div class="spacer"></div>
  <div class="stats" id="stats"></div>
</header>
<main>
  <section class="list">
    <div id="rows"></div>
    <div id="entities"></div>
  </section>
  <aside class="detail" id="detail"><div class="empty">Select a memory to inspect it.</div></aside>
</main>
<div class="toast" id="toast"></div>
<script>
const $ = (s) => document.querySelector(s);
let mode = "browse", selected = null, reviewCount = 0, conflictCount = 0;
const reviewEmpty = "Auto-captured memories wait here for a person to promote or reject them before they can ever be injected.";

function toast(msg) {
  const t = $("#toast"); t.textContent = msg; t.classList.add("on");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("on"), 1800);
}
async function api(path, opts) {
  opts = {...(opts || {})};
  opts.headers = {...(opts.body ? {"Content-Type": "application/json"} : {}), ...(opts.headers || {})};
  const tok = sessionStorage.getItem("teresis_token");
  if (tok) opts.headers = {...(opts.headers || {}), Authorization: "Bearer " + tok};
  let r = await fetch(path, opts);
  if (r.status === 401) {
    const t = prompt("TERESIS_UI_TOKEN");
    if (t) {
      sessionStorage.setItem("teresis_token", t);
      opts.headers = {...(opts.headers || {}), Authorization: "Bearer " + t};
      r = await fetch(path, opts);
    }
  }
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
  return r.json();
}
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt = (t) => t ? new Date(t * 1000).toISOString().slice(0, 16).replace("T", " ") : "—";
const dayText = (d) => String(Math.round((Number(d) || 0) * 10) / 10).replace(/\.0$/, "");

function setMode(next) {
  mode = next;
  $("#tabBrowse").classList.toggle("on", mode === "browse");
  $("#tabSearch").classList.toggle("on", mode === "search");
  $("#tabBlocks").classList.toggle("on", mode === "blocks");
  $("#tabTimeline").classList.toggle("on", mode === "timeline");
  $("#tabGraph").classList.toggle("on", mode === "graph");
  $("#tabReview").classList.toggle("on", mode === "review");
  $("#tabConflicts").classList.toggle("on", mode === "conflicts");
}

function updateReviewCount(n) {
  reviewCount = Math.max(0, Number(n) || 0);
  const el = $("#reviewCount");
  el.textContent = reviewCount > 99 ? "99+" : String(reviewCount);
  el.hidden = reviewCount === 0;
}

function updateConflictCount(n) {
  conflictCount = Math.max(0, Number(n) || 0);
  const el = $("#conflictCount");
  el.textContent = conflictCount > 99 ? "99+" : String(conflictCount);
  el.hidden = conflictCount === 0;
}

async function loadStats() {
  const s = await api("/api/stats");
  $("#ver").textContent = "v" + s.version;
  updateReviewCount(s.review || 0);
  $("#stats").innerHTML = ["active","total","superseded","entities","links"]
    .map((k) => `<span><b>${esc(s[k] ?? 0)}</b> ${k}</span>`).join("");
  const scopes = await api("/api/scopes");
  const cur = $("#scope").value;
  $("#scope").innerHTML = '<option value="">all scopes</option>' +
    scopes.map((r) => `<option value="${esc(r.scope)}">${esc(r.scope)} (${esc(r.n)})</option>`).join("");
  $("#scope").value = cur;
}

function rowHtml(m) {
  const cls = ["row"];
  if (selected === m.id) cls.push("sel");
  const pills = [
    m.kind && `<span class="pill">${esc(m.kind)}</span>`,
    m.pinned && `<span class="pill pinned">pinned</span>`,
    m.superseded_by && `<span class="pill superseded">superseded</span>`,
    m.score != null && `<span class="score">${m.score.toFixed(3)}</span>`,
  ].filter(Boolean).join(" ");
  return `<div class="${cls.join(" ")}" data-id="${esc(m.id)}">
    <div><div class="content">${esc(m.content)}</div>
      <div class="meta">${esc(m.scope)}${m.key ? " · key=" + esc(m.key) : ""} · ${fmt(m.updated_at)}</div></div>
    <div>${pills}</div></div>`;
}

function reviewRowHtml(r) {
  const cls = ["row", "review"];
  if (selected === r.id) cls.push("sel");
  const expires = r.days_to_expire != null ? Number(r.days_to_expire) : null;
  const expiry = expires != null
    ? `<span class="pill expiring${expires <= 3 ? " urgent" : ""}">${dayText(expires)}d left</span>`
    : "";
  const intended = r.intended_kind && r.intended_kind !== r.kind
    ? `<span class="pill">→ ${esc(r.intended_kind)}</span>`
    : "";
  const pills = [
    r.kind && `<span class="pill">${esc(r.kind)}</span>`,
    intended,
    r.origin && `<span class="pill">${esc(r.origin)}</span>`,
    r.trust && `<span class="pill${r.trust === "untrusted" ? " untrusted" : ""}">${esc(r.trust)}</span>`,
    expiry,
  ].filter(Boolean).join(" ");
  const seen = `${Number(r.sessions) || 0}s/${Number(r.days) || 0}d`;
  const meta = `${esc(r.scope)} · age ${dayText(r.age_days)}d · seen ${seen}${r.legacy ? " · legacy unreviewed" : ""}`;
  const fields = (r.lesson_fields || []).map(([label, value]) =>
    `<div class="meta"><strong>${esc(label)}</strong> ${esc(value)}</div>`).join("");
  return `<div class="${cls.join(" ")}" data-id="${esc(r.id)}" data-revision="${esc(r.revision || "")}">
    <div><div class="content">${esc(r.content)}</div>
      ${fields}
      <div class="meta">${meta}</div>
      <div class="actions">
        <button class="primary" data-review-action="promote">Promote</button>
        <button data-review-action="reject">Reject</button>
      </div></div>
    <div>${pills}</div></div>`;
}

function conflictRowHtml(pair) {
  const newer = pair.newer || {};
  const older = pair.older || {};
  const memoryHtml = (memory, label) => `
    <div class="conflict-memory${selected === memory.id ? " sel" : ""}" data-id="${esc(memory.id)}">
      <div class="content">${esc(memory.content)}</div>
      <div class="meta">${esc(label)} · ${esc(memory.scope || "")} · ${fmt(memory.updated_at)}</div>
    </div>`;
  return `<div class="conflict-card">
    <div class="conflict-head"><span>likely conflict</span><span>${Number(pair.similarity || 0).toFixed(3)} overlap</span></div>
    <div class="conflict-pair">${memoryHtml(newer, "newer")}${memoryHtml(older, "older")}</div>
    <div class="actions" data-newer="${esc(newer.id)}" data-older="${esc(older.id)}">
      <button class="primary" data-conflict-action="newer">Keep newer</button>
      <button data-conflict-action="older">Keep older</button>
      <button data-conflict-action="dismiss">Not a conflict</button>
    </div>
  </div>`;
}

async function conflictAction(btn) {
  const box = btn.closest(".actions");
  const action = btn.dataset.conflictAction;
  const [keep, other] = action === "older" ? [box.dataset.older, box.dataset.newer] : [box.dataset.newer, box.dataset.older];
  const buttons = box.querySelectorAll("button");
  buttons.forEach((b) => { b.disabled = true; });
  try {
    await api("/api/conflicts/" + (action === "dismiss" ? "dismiss" : "keep"),
      {method: "POST", body: JSON.stringify({keep, other})});
  } catch (e) {
    toast(e.message);
    buttons.forEach((b) => { b.disabled = false; });
    return;
  }
  if (action !== "dismiss" && selected === other) {
    selected = null;
    $("#detail").innerHTML = '<div class="empty">Select a memory to inspect it.</div>';
  }
  toast(action === "dismiss" ? "Marked not a conflict" : action === "older" ? "Kept older" : "Kept newer");
  loadStats().catch((e) => toast(e.message));
  loadConflicts().catch((e) => toast(e.message));
}

function filteredReview(rows) {
  const q = $("#q").value.trim().toLowerCase();
  const scope = $("#scope").value;
  const kind = $("#kind").value;
  return rows.filter((r) =>
    (!q || String(r.content || "").toLowerCase().includes(q)) &&
    (!scope || r.scope === scope) &&
    (!kind || r.kind === kind || r.intended_kind === kind));
}

async function reviewAction(btn) {
  const rowEl = btn.closest(".row");
  const id = rowEl && rowEl.dataset.id;
  const action = btn.dataset.reviewAction;
  if (!id || !action) return;
  const buttons = rowEl.querySelectorAll("button");
  buttons.forEach((b) => { b.disabled = true; });
  let res;
  try {
    res = await api("/api/memories/" + encodeURIComponent(id) + (action === "promote" ? "/promote" : "/forget"),
      {method: "POST", body: JSON.stringify({expected_revision: rowEl.dataset.revision || null})});
    if (action === "reject" && !res.removed) throw new Error("memory is already gone");
  } catch (e) {
    toast(e.message);
    buttons.forEach((b) => { b.disabled = false; });
    return;
  }
  rowEl.remove();
  updateReviewCount(reviewCount - 1);
  if (selected === id) {
    selected = null;
    $("#detail").innerHTML = '<div class="empty">Select a memory to inspect it.</div>';
  }
  toast(action === "promote" ? "Promoted" : "Rejected");
  loadStats().catch((e) => toast(e.message));
  if (!document.querySelector("#rows .row")) loadReview().catch((e) => toast(e.message));
}

async function loadReview() {
  const limit = 500;
  const rows = await api("/api/review?limit=" + limit);
  if (rows.length < limit) updateReviewCount(rows.length);
  const shown = filteredReview(rows);
  $("#entities").innerHTML = "";
  $("#rows").innerHTML = shown.length
    ? shown.map(reviewRowHtml).join("")
    : `<div class="empty">${rows.length ? "No review items match the current filters." : reviewEmpty}</div>`;
  document.querySelectorAll("#rows .row").forEach((el) =>
    el.addEventListener("click", () => openMemory(el.dataset.id)));
  document.querySelectorAll("#rows [data-review-action]").forEach((el) =>
    el.addEventListener("click", (ev) => { ev.stopPropagation(); reviewAction(el); }));
}

function filteredConflicts(rows) {
  const q = $("#q").value.trim().toLowerCase();
  const scope = $("#scope").value;
  const kind = $("#kind").value;
  return rows.filter((pair) => {
    const memories = [pair.newer, pair.older].filter(Boolean);
    return memories.some((m) =>
      (!q || String(m.content || "").toLowerCase().includes(q)) &&
      (!scope || m.scope === scope) &&
      (!kind || m.kind === kind));
  });
}

async function loadConflicts() {
  const limit = 500;
  const rows = await api("/api/conflicts?limit=" + limit);
  updateConflictCount(rows.length);
  const shown = filteredConflicts(rows);
  $("#entities").innerHTML = "";
  $("#rows").innerHTML = shown.length
    ? shown.map(conflictRowHtml).join("")
    : `<div class="empty">${rows.length ? "No conflicts match the current filters." : "No likely conflicts. Teresis is keeping the file straight."}</div>`;
  document.querySelectorAll(".conflict-memory").forEach((el) =>
    el.addEventListener("click", (ev) => { ev.stopPropagation(); openMemory(el.dataset.id); }));
  document.querySelectorAll("#rows [data-conflict-action]").forEach((el) =>
    el.addEventListener("click", (ev) => { ev.stopPropagation(); conflictAction(el); }));
}

async function loadBlocks() {
  const scope = $("#scope").value;
  const p = new URLSearchParams();
  if (scope) p.set("scope", scope);
  const data = await api("/api/blocks?" + p);
  const blocks = data.blocks || [];
  $("#entities").innerHTML = "";
  $("#rows").innerHTML = blocks.length
    ? blocks.map((b) => `<div class="row${selected === b.id ? " sel" : ""}" data-id="${esc(b.id)}">
        <div><div class="content"><b>[${esc(b.name)}]</b> ${esc(b.content)}</div>
          <div class="meta">${esc(b.uri)} · ${esc(b.chars)}/${esc(b.max_chars)} chars · ~${esc(b.tokens)} tok · ${fmt(b.updated_at)}</div></div>
        <div><span class="pill pinned">block</span></div></div>`).join("")
    : `<div class="empty">No core blocks yet. Create one with <code>teresis blocks set user "..."</code>.</div>`;
  document.querySelectorAll("#rows .row").forEach((el) =>
    el.addEventListener("click", () => openMemory(el.dataset.id)));
}

async function loadTimeline() {
  const scope = $("#scope").value;
  const p = new URLSearchParams({limit: "100"});
  if (scope) p.set("scope", scope);
  const data = await api("/api/timeline?" + p);
  const evs = data.events || [];
  $("#entities").innerHTML = "";
  $("#rows").innerHTML = evs.length
    ? evs.map((m) => rowHtml(m)).join("")
    : `<div class="empty">No timeline events yet.</div>`;
  document.querySelectorAll("#rows .row").forEach((el) =>
    el.addEventListener("click", () => openMemory(el.dataset.id)));
}

async function loadGraph() {
  const scope = $("#scope").value;
  const q = $("#q").value.trim();
  const p = new URLSearchParams({limit: "50"});
  if (scope) p.set("scope", scope);
  if (q) p.set("q", q);
  const data = await api("/api/graph?" + p);
  const rels = data.relations || [];
  const ents = data.entities || [];
  $("#rows").innerHTML = rels.length
    ? rels.map((r) => `<div class="row" data-id="${esc(r.evidence_id)}">
        <div><div class="content"><b>${esc(r.subject)}</b> → <code>${esc(r.predicate)}</code> → <b>${esc(r.object)}</b></div>
          <div class="meta">${esc(r.scope)} · evidence ${esc(r.evidence_id)} · ${fmt(r.created_at)}</div></div>
        <div><span class="pill">${esc(r.predicate)}</span></div></div>`).join("")
    : `<div class="empty">No typed relations yet.</div>`;
  document.querySelectorAll("#rows .row").forEach((el) =>
    el.addEventListener("click", () => openMemory(el.dataset.id)));
  $("#entities").innerHTML = ents.length
    ? `<h2>Entities (${ents.length})</h2><div class="chips">` +
      ents.map((e) => `<span class="chip${e.explicit ? " explicit" : ""}" data-key="${esc(e.key)}">${esc(e.name)} <b>${esc(e.memories)}</b></span>`).join("") + `</div>`
    : "";
  document.querySelectorAll("#entities .chip").forEach((el) =>
    el.addEventListener("click", () => { $("#q").value = el.dataset.key; setMode("search"); loadList(); }));
}

async function loadList() {
  if (mode === "blocks") return loadBlocks();
  if (mode === "timeline") return loadTimeline();
  if (mode === "graph") return loadGraph();
  if (mode === "review") return loadReview();
  if (mode === "conflicts") return loadConflicts();
  const q = $("#q").value.trim();
  const scope = $("#scope").value;
  const kind = $("#kind").value;
  const p = new URLSearchParams();
  if (q) p.set("q", q);
  if (scope) p.set("scope", scope);
  if (kind) p.set("kind", kind);
  p.set("limit", q ? "40" : "120");
  const data = await api((q || mode === "search" ? "/api/recall?" : "/api/memories?") + p);
  $("#rows").innerHTML = data.length
    ? data.map(rowHtml).join("")
    : `<div class="empty">No memories${q ? " match “" + esc(q) + "”" : " yet"}.</div>`;
  document.querySelectorAll(".row").forEach((el) =>
    el.addEventListener("click", () => openMemory(el.dataset.id)));
  if (!q) loadEntities();
}

async function loadEntities() {
  const rows = await api("/api/entities?limit=24");
  if (!rows.length) { $("#entities").innerHTML = ""; return; }
  $("#entities").innerHTML = `<h2>Entities</h2><div class="chips">` +
    rows.map((e) => `<span class="chip${e.explicit ? " explicit" : ""}" data-key="${esc(e.key)}" title="${esc(e.kind)} · ${esc(e.memories)} memories">${esc(e.name)} <b>${esc(e.memories)}</b></span>`).join("") +
    `</div>`;
  document.querySelectorAll(".chip").forEach((el) =>
    el.addEventListener("click", () => { $("#q").value = el.dataset.key; setMode("search"); loadList(); }));
}

async function openMemory(id) {
  selected = id;
  document.querySelectorAll(".row").forEach((el) => el.classList.toggle("sel", el.dataset.id === id));
  const m = await api("/api/memories/" + encodeURIComponent(id));
  const ents = (m.entities || []).map((e) =>
    `<span class="chip${e.explicit ? " explicit" : ""}">${esc(e.name)}</span>`).join("") || '<span style="color:var(--muted)">none</span>';
  const hist = (m.history || []).map((h) => `
    <div class="ver${h.id === m.memory.id ? " current" : ""}">
      ${h.diff_html ?? esc(h.content)}<div class="meta">${h.id === m.memory.id ? "current" : "version"} · ${fmt(h.updated_at)}${h.superseded_at ? " · superseded " + fmt(h.superseded_at) : ""}</div>
    </div>`).join("");
  $("#detail").innerHTML = `
    <div class="chips"><span class="pill">${esc(m.memory.kind)}</span>
      <span class="pill">${esc(m.memory.scope)}</span>
      ${m.memory.pinned ? '<span class="pill pinned">pinned</span>' : ""}</div>
    <p style="font-size:14.5px;margin:10px 0 12px">${esc(m.memory.content)}</p>
    <dl class="kv">
      <dt>id</dt><dd>${esc(m.memory.id)}</dd>
      <dt>key</dt><dd>${esc(m.memory.key || "—")}</dd>
      <dt>source</dt><dd>${esc(m.memory.source || "—")}</dd>
      <dt>importance</dt><dd>${esc(m.memory.importance)}</dd>
      <dt>created</dt><dd>${fmt(m.memory.created_at)}</dd>
      <dt>updated</dt><dd>${fmt(m.memory.updated_at)}</dd>
      <dt>accesses</dt><dd>${esc(m.memory.access_count)}</dd>
    </dl>
    <h2>Entities</h2><div class="chips">${ents}</div>
    <div class="actions">
      <button id="btnPin">${m.memory.pinned ? "Unpin" : "Pin"}</button>
      <button id="btnEdit">Edit</button>
      <button id="btnForget">Forget</button>
    </div>
    <h2>Versions</h2><div class="history">${hist || '<div class="empty">No versions.</div>'}</div>`;
  $("#btnPin").onclick = async () => {
    await api("/api/memories/" + m.memory.id + "/pin", {method: "POST", body: JSON.stringify({pinned: !m.memory.pinned})});
    toast(m.memory.pinned ? "Unpinned" : "Pinned"); await loadStats(); await openMemory(id); await loadList();
  };
  $("#btnEdit").onclick = async () => {
    const next = prompt("New content (creates a new version):", m.memory.content);
    if (!next || next === m.memory.content) return;
    await api("/api/memories/" + m.memory.id, {method: "POST", body: JSON.stringify({content: next})});
    toast("Saved new version"); await loadStats(); await openMemory(id); await loadList();
  };
  $("#btnForget").onclick = async () => {
    if (!confirm("Soft-delete this memory?")) return;
    await api("/api/memories/" + m.memory.id + "/forget", {method: "POST", body: "{}"});
    toast("Forgotten"); selected = null; $("#detail").innerHTML = '<div class="empty">Select a memory to inspect it.</div>';
    await loadStats(); await loadList();
  };
}

$("#q").addEventListener("input", () => {
  if (mode !== "review" && mode !== "conflicts") setMode($("#q").value.trim() ? "search" : "browse");
  loadList();
});
$("#scope").addEventListener("change", loadList);
$("#kind").addEventListener("change", loadList);
$("#tabBrowse").onclick = () => { setMode("browse"); $("#q").value = ""; loadList(); };
$("#tabSearch").onclick = () => { setMode("search"); $("#q").focus(); loadList(); };
$("#tabBlocks").onclick = () => { setMode("blocks"); loadList(); };
$("#tabTimeline").onclick = () => { setMode("timeline"); loadList(); };
$("#tabGraph").onclick = () => { setMode("graph"); loadList(); };
$("#tabReview").onclick = () => { setMode("review"); loadList(); };
$("#tabConflicts").onclick = () => { setMode("conflicts"); loadList(); };
loadStats().then(loadList).catch((e) => toast(e.message));
</script>
</body>
</html>
"""


def _json_memory(m) -> dict[str, Any]:
    return m.to_dict(compact=True) if hasattr(m, "to_dict") else dict(m)


# Request fields of the wrong type raise ValueError, which the POST handler answers with HTTP 400.
def _content(value: Any) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ValueError("content must be a string")
    return value


def _importance(value: Any) -> float:
    try:
        out = float(value)
    except (TypeError, OverflowError):
        raise ValueError("importance must be a number") from None
    if not math.isfinite(out):
        raise ValueError("importance must be a finite number")
    return min(1.0, max(0.0, out))


def _tags(value: Any) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
        raise ValueError("tags must be a list of strings")
    return value


def make_handler(store: MemoryStore, token: str | None = None):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"teresis-ui/{__version__}"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet by default
            if os.environ.get("TERESIS_UI_VERBOSE"):
                super().log_message(fmt, *args)

        # -- helpers ------------------------------------------------------
        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data: Any, code: int = 200) -> None:
            self._send(code, json.dumps(data, default=str).encode(), "application/json; charset=utf-8")

        def _error(self, code: int, msg: str) -> None:
            self._json({"error": msg}, code)

        def _authorized(self) -> bool:
            if not token:
                return True
            header = self.headers.get("Authorization", "")
            return hmac.compare_digest(header.removeprefix("Bearer ").strip().encode(), token.encode())

        def _body(self) -> dict[str, Any]:
            try:
                n = max(0, int(self.headers.get("Content-Length") or 0))
                raw = self.rfile.read(n) if n else b"{}"
                data = json.loads(raw or b"{}")
                return data if isinstance(data, dict) else {}
            except (ValueError, json.JSONDecodeError):
                return {}

        # -- routes -------------------------------------------------------
        def do_GET(self) -> None:  # noqa: N802
            if not browser_allowed(self.headers):
                return self._error(403, "loopback clients only")
            path = urlparse(self.path).path
            if path.startswith("/api/") and not self._authorized():
                return self._error(401, "missing or bad TERESIS_UI_TOKEN")
            try:
                if path in ("/", "/index.html"):
                    self._send(200, _INDEX.encode(), "text/html; charset=utf-8")
                elif path == "/api/stats":
                    self._json({**store.stats(), "review": len(_review.queue(store)), "version": __version__})
                elif path == "/api/review":
                    qs = parse_qs(urlparse(self.path).query)
                    limit = max(0, min(int((qs.get("limit") or ["500"])[0]), 500))
                    self._json(_review.queue(store)[:limit])
                elif path == "/api/conflicts":
                    qs = parse_qs(urlparse(self.path).query)
                    scope = (qs.get("scope") or [None])[0]
                    limit = max(0, min(int((qs.get("limit") or ["500"])[0]), 500))
                    self._json(store.conflicts(scope or None, limit=limit))
                elif path == "/api/blocks":
                    qs = parse_qs(urlparse(self.path).query)
                    scope = (qs.get("scope") or [None])[0]
                    self._json({"blocks": store.list_blocks(scope or None)})
                elif path == "/api/timeline":
                    qs = parse_qs(urlparse(self.path).query)
                    scope = (qs.get("scope") or [None])[0]
                    limit = max(1, min(int((qs.get("limit") or ["100"])[0]), 500))
                    where = ["m.deleted_at IS NULL"]
                    params_tl: list[Any] = []
                    if scope:
                        where.append("m.scope = ?")
                        params_tl.append(scope)
                    rows_tl = store._q(
                        f"SELECT * FROM memories m WHERE {' AND '.join(where)}"
                        " ORDER BY m.created_at DESC, m.id DESC LIMIT ?",
                        [*params_tl, limit],
                    )
                    from .store import Memory
                    self._json({"events": [_json_memory(Memory.from_row(r)) for r in rows_tl]})
                elif path == "/api/graph":
                    qs = parse_qs(urlparse(self.path).query)
                    scope = (qs.get("scope") or [None])[0]
                    q = (qs.get("q") or [""])[0].strip().lower()
                    limit = max(1, min(int((qs.get("limit") or ["50"])[0]), 200))
                    active, aparams = store._active_sql("m")
                    scope_sql, sparams = store._scope_filter(scope or None, bool(scope))
                    explicit_expr = "max(me.explicit)" if store._link_explicit else "0"
                    if q:
                        like = f"%{q}%"
                        ent_rows = store._q(
                            f"SELECT e.key, e.name, e.kind, {explicit_expr} AS explicit, count(me.memory_id) AS mentions, count(me.memory_id) AS memories"
                            " FROM entities e JOIN memory_entities me ON me.entity_key=e.key"
                            f" JOIN memories m ON m.id=me.memory_id WHERE {active} AND {scope_sql}"
                            " AND (lower(e.name) LIKE ? OR lower(e.key) LIKE ? OR lower(m.content) LIKE ?)"
                            " GROUP BY e.key ORDER BY memories DESC, e.key LIMIT ?",
                            [*aparams, *sparams, like, like, like, limit],
                        )
                    else:
                        ent_rows = store._q(
                            f"SELECT e.key, e.name, e.kind, {explicit_expr} AS explicit, count(me.memory_id) AS mentions, count(me.memory_id) AS memories"
                            " FROM entities e JOIN memory_entities me ON me.entity_key=e.key"
                            f" JOIN memories m ON m.id=me.memory_id WHERE {active} AND {scope_sql}"
                            " GROUP BY e.key ORDER BY memories DESC, e.key LIMIT ?",
                            [*aparams, *sparams, limit],
                        )
                    ents = [dict(r) for r in ent_rows]
                    rels = store.relations(scope or None, inherit=bool(scope), limit=500 if q else limit)
                    if q:
                        rels = [r for r in rels if q in f"{r['subject']} {r['predicate']} {r['object']}".lower()][:limit]
                    self._json({"entities": ents, "relations": rels})
                elif path == "/api/scopes":
                    rows = store._q(
                        "SELECT scope, count(*) AS n FROM memories WHERE deleted_at IS NULL"
                        " GROUP BY scope ORDER BY n DESC"
                    )
                    self._json([dict(r) for r in rows])
                elif path == "/api/memories":
                    qs = parse_qs(urlparse(self.path).query)
                    scope = (qs.get("scope") or [None])[0]
                    kind = (qs.get("kind") or [None])[0]
                    limit = max(0, min(int((qs.get("limit") or ["100"])[0]), 500))
                    where = ["m.deleted_at IS NULL"]
                    params: list[Any] = []
                    if scope:
                        where.append("m.scope = ?")
                        params.append(scope)
                    if kind:
                        where.append("m.kind = ?")
                        params.append(kind)
                    rows = store._q(
                        f"SELECT * FROM memories m WHERE {' AND '.join(where)}"
                        f" ORDER BY m.pinned DESC, m.updated_at DESC LIMIT ?",
                        [*params, limit],
                    )
                    from .store import Memory

                    self._json([_json_memory(Memory.from_row(r)) for r in rows])
                elif path.startswith("/api/memories/"):
                    self._memory_detail(unquote(path.rsplit("/", 1)[-1]))
                elif path == "/api/recall":
                    qs = parse_qs(urlparse(self.path).query)
                    q = (qs.get("q") or [""])[0]
                    scope = (qs.get("scope") or [None])[0]
                    kind = (qs.get("kind") or [None])[0]
                    limit = min(int((qs.get("limit") or ["25"])[0]), 100)
                    mems = store.recall(
                        q, scope=scope or None, k=limit, kinds=[kind] if kind else None, touch=False
                    )
                    self._json([_json_memory(m) for m in mems])
                elif path == "/api/entities":
                    qs = parse_qs(urlparse(self.path).query)
                    limit = min(int((qs.get("limit") or ["50"])[0]), 200)
                    scope = (qs.get("scope") or [None])[0]
                    if scope:
                        rows = store._q(
                            "SELECT e.key, e.name, e.kind, e.explicit, count(me.memory_id) AS mentions, count(me.memory_id) AS memories"
                            " FROM entities e JOIN memory_entities me ON me.entity_key=e.key"
                            " JOIN memories m ON m.id=me.memory_id"
                            " WHERE m.scope = ? AND m.deleted_at IS NULL"
                            " GROUP BY e.key ORDER BY memories DESC, e.key LIMIT ?",
                            [scope, limit],
                        )
                        self._json([dict(r) for r in rows])
                    else:
                        self._json(store.top_entities(limit=limit))
                else:
                    self._error(404, "not found")
            except Exception as exc:  # keep the UI alive on a bad query
                self._error(400, error_text(exc))

        def do_POST(self) -> None:  # noqa: N802
            if not browser_allowed(self.headers):
                return self._error(403, "loopback clients only")
            if not self._authorized():
                return self._error(401, "missing or bad TERESIS_UI_TOKEN")
            if not json_content_type(self.headers):
                return self._error(415, "Content-Type must be application/json")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._error(400, "bad Content-Length")
            if length < 0:
                return self._error(400, "bad Content-Length")
            if length > _MAX_BODY:
                return self._error(413, "body too large")
            path = urlparse(self.path).path
            body = self._body()
            try:
                if path.startswith("/api/memories/") and path.endswith("/promote"):
                    mid = unquote(path[len("/api/memories/"):-len("/promote")])
                    mem = store.get(mid)
                    if mem is None or mem.deleted_at or mem.superseded_by:
                        return self._error(404, "no active memory")
                    if mid not in {row["id"] for row in _review.queue(store)}:
                        return self._error(409, "memory is not awaiting review")
                    try:
                        promoted = _review.promote(store, mid, by="ui-review",
                                                    expected_revision=body.get("expected_revision"))
                    except KeyError as exc:
                        return self._error(404, error_text(exc))
                    if promoted is None:
                        return self._error(404, "no active memory")
                    return self._json(promoted.to_dict(compact=True))
                if path in ("/api/conflicts/keep", "/api/conflicts/dismiss"):
                    keep, other = str(body.get("keep") or ""), str(body.get("other") or "")
                    action = "dismiss" if path.endswith("/dismiss") else "keep"
                    try:
                        res = store.resolve_conflict(keep, other, action=action)
                    except KeyError as exc:
                        return self._error(404, str(exc).strip("'\""))
                    except ValueError as exc:
                        msg = str(exc)
                        return self._error(409 if "different scopes" in msg else 404, msg)
                    if action == "dismiss":
                        return self._json({"dismissed": res["dismissed"]})
                    if not res["changed"]:
                        return self._error(409, "memory changed; reload conflicts")
                    return self._json({"kept": keep, "superseded": other})
                if path.startswith("/api/memories/") and path.endswith("/pin"):
                    mid = unquote(path[len("/api/memories/"):-len("/pin")])
                    res = store.update(mid, pinned=bool(body.get("pinned", True)))
                    return self._json(res.to_dict())
                if path.startswith("/api/memories/") and path.endswith("/forget"):
                    mid = unquote(path[len("/api/memories/"):-len("/forget")])
                    removed = store.forget(mid, hard=bool(body.get("hard")),
                                           expected_revision=body.get("expected_revision"))
                    if not removed:
                        return self._error(404, f"no memory {mid!r}")
                    return self._json({"removed": removed})
                if path.startswith("/api/memories/"):
                    mid = unquote(path[len("/api/memories/"):])
                    content = _content(body.get("content"))
                    changes: dict[str, Any] = {}  # only what the request names; null means unchanged
                    if body.get("importance") is not None:
                        changes["importance"] = _importance(body["importance"])
                    if body.get("pinned") is not None:
                        changes["pinned"] = bool(body["pinned"])
                    if body.get("tags") is not None:
                        changes["tags"] = _tags(body["tags"])
                    cur = store.get(mid) if content is not None else None
                    if cur is not None and content.strip() != _lessons.summary(cur.content, cur.kind, cur.meta):
                        changes["meta"] = {"origin": "user-explicit-tool", "trust": "human"}
                    res = store.update(mid, content, **changes)
                    return self._json(res.to_dict())
                if path == "/api/memories":
                    importance = body.get("importance")
                    tags = body.get("tags")
                    res = store.remember(
                        _content(body.get("content")) or "",
                        scope=body.get("scope") or "global",
                        kind=body.get("kind") or "fact",
                        key=body.get("key") or None,
                        importance=0.5 if importance is None else _importance(importance),
                        pinned=bool(body.get("pinned")),
                        tags=() if tags is None else _tags(tags),
                        meta={"origin": "user-explicit-tool", "trust": "human"},
                    )
                    return self._json(res.to_dict())
                self._error(404, "not found")
            except RevisionConflict:
                self._error(409, "memory changed since it was reviewed")
            except (KeyError, ValueError) as exc:
                self._error(400, error_text(exc))
            except Exception as exc:
                self._error(500, error_text(exc))

        def _memory_detail(self, mid: str) -> None:
            mem = store.get(mid)
            if mem is None:
                return self._error(404, "no such memory")
            versions = store.history(mid)
            history = [_json_memory(version) for version in versions]
            for row, older, newer in zip(history[1:], versions, versions[1:]):
                row["diff_html"] = word_diff_html(older.content, newer.content)
            self._json({
                "memory": mem.to_dict(compact=True),
                "entities": store.entities_for(mid),
                "history": history,
            })

    return Handler


def serve(store: MemoryStore, *, host: str = "127.0.0.1", port: int = 7878, open_browser: bool = True) -> None:
    """Serve the inspector until interrupted."""
    token = os.environ.get("TERESIS_UI_TOKEN") or None
    if not _is_loopback(host) and not token:
        raise ValueError("refusing to bind non-loopback host without TERESIS_UI_TOKEN")
    httpd = ThreadingHTTPServer((host, port), make_handler(store, token))
    url = f"http://{host}:{httpd.server_address[1]}/"
    print(f"teresis ui on {url}  (db: {store.path})", flush=True)
    waiting = len(_review.queue(store))
    if waiting:
        noun = "memory" if waiting == 1 else "memories"
        print(f"{waiting} {noun} awaiting review — open the Review lane", flush=True)
    if token:
        print("TERESIS_UI_TOKEN is set: the API needs `Authorization: Bearer <token>`", flush=True)
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
