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
