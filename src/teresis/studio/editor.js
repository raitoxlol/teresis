const panel = $("#panel");
let panelId = 0;
let saving = false;

function showPanel(title, html) {
  panelId++;
  $("#panel-title").textContent = title;
  $("#error").hidden = true;
  $("#detail").innerHTML = html;
  if (!panel.open) panel.showModal();
  panel.scrollTop = 0;
  ($("#detail [autofocus]") || $("#close")).focus({preventScroll: true});
  return panelId;
}
function closePanel() {
  if (!saving) panel.close();
}
panel.oncancel = e => { if (saving) e.preventDefault(); };
panel.onclose = () => {
  if (panel.open) return;
  panelId++;
  $("#detail").replaceChildren();
};
$("#close").onclick = closePanel;
$("#detail").onclick = e => {
  const button = e.target.closest("button");
  if (!button || saving) return;
  if (button.dataset.open) openMemory(button.dataset.open);
  else if (button.dataset.entity) {
    closePanel();
    navigate("recall", button.dataset.entity);
  } else if (button.hasAttribute("data-cancel")) closePanel();
};

function panelError(err) {
  const el = $("#error");
  el.textContent = err.message;
  const draft = $("#detail textarea[name=content]");
  if (journal && err.status === 409 && draft) {
    el.append(" Copy your draft before closing, then refresh to see the latest version. ");
    const copy = document.createElement("button");
    copy.type = "button";
    copy.textContent = "Copy draft";
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(draft.value);
        copy.textContent = "Draft copied";
      } catch {
        draft.select();
        copy.textContent = "Draft selected";
      }
    };
    el.append(copy);
  }
  el.hidden = false;
  el.scrollIntoView({block: "nearest"});
}

async function commit(write) {
  if (saving) return;
  saving = true;
  const trigger = document.activeElement;
  $("#detail").inert = true;
  $("#close").disabled = true;
  $("#error").hidden = true;
  const timer = setTimeout(() => $("#saving").textContent = "Saving…", 160);
  let result, failure;
  try {
    result = await write();
  } catch (err) {
    failure = err;
  } finally {
    clearTimeout(timer);
    $("#saving").textContent = "";
    saving = false;
    $("#detail").inert = false;
    $("#close").disabled = false;
  }
  if (failure) {
    trigger.focus({preventScroll: true});
    panelError(failure);
    return;
  }
  closePanel();
  // The result list is about to be rebuilt, including the row that opened the dialog.
  if ($("#results").contains(document.activeElement)) $("#main").focus({preventScroll: true});
  if (result.message) toast(result.message);
  refresh();
  if (result.open) openMemory(result.open, result.message);
}

function actionForm(title, body, submit, write) {
  showPanel(title, `<form class="stack">${body}<div class="actions">
    <button type="button" data-cancel>Cancel</button>
    <button class="primary" type="submit">${esc(submit)}</button>
  </div></form>`);
  $("#detail form").onsubmit = e => {
    e.preventDefault();
    const fields = new FormData(e.target);
    commit(() => write(fields));
  };
}

function checkCitations() {
  const {scope} = state;
  const request = showPanel("Check citations", `<form class="stack">
    <p>Paste a Teresis report to compare up to 50 references with <code>${esc(scope)}</code>.
      Studio checks the versions locally and doesn’t save your text.</p>
    <label>Brief, cited answer or JSON
      <textarea rows="6" spellcheck="false" autocomplete="off" required autofocus></textarea>
    </label>
    <div class="actions">
      <button type="button" data-cancel>Cancel</button>
      <button type="submit" class="primary">Check versions</button>
    </div></form>`);
  const form = $("#detail form");
  const submit = form.querySelector("[type=submit]");
  const input = form.querySelector("textarea");
  form.onsubmit = async e => {
    e.preventDefault();
    if (submit.disabled) return;
    submit.disabled = input.readOnly = true;
    submit.textContent = "Checking…";
    $("#error").hidden = true;
    try {
      const report = await post("citations", {scope, text: input.value});
      if (request !== panelId || !panel.open) return;
      const counts = Object.entries(report.counts).filter(([, n]) => n).map(([key, n]) => `${n}\u00a0${key}`);
      showPanel(report.all_current ? "Versions match" : "Review changes", `
        ${summary(counts.join(" · "))}
        <p>Only saved versions were checked. Verify the claims separately.</p>
        ${report.counts.unavailable ? '<p class="subtle">Unavailable records may be missing or outside this project.</p>' : ""}
        ${report.items.map(citationRow).join("")}`);
    } catch (err) {
      if (request !== panelId || !panel.open) return;
      submit.disabled = input.readOnly = false;
      submit.textContent = "Check versions";
      input.focus({preventScroll: true});
      panelError(err);
    }
  };
}

function citationRow(row) {
  const label = `Reference ${row.position} · ${esc(row.status)}`;
  if (!row.current_id) return `<p class="memory-row subtle">${label}</p>`;
  return `<button class="memory-row" data-open="${esc(row.current_id)}">
    <span class="row-body">${label}<code class="cite">${esc(row.current_id)} · ${esc(row.current_revision)}</code></span>
    ${icon("right")}</button>`;
}

function saveCheckpoint() {
  const {scope} = state;
  actionForm("Save checkpoint", `<p>Keep a reference to today’s visible memories in <code>${esc(scope)}</code>.
    Saving the same name again leaves the original in place.</p>
    <label>Name<input name="name" placeholder="friday" maxlength="48" autofocus required autocomplete="off"></label>
    <p class="subtle">Start with a letter or number. Dots, underscores and hyphens are also allowed.</p>`,
  "Save checkpoint", async fields => {
    const name = fields.get("name").trim();
    const mark = await post("checkpoints", {operation: "save", scope, name});
    return {message: `Checkpoint ${mark.name} · ${fmt(mark.saved_at, true)}`};
  });
}
function dropCheckpoint(name) {
  const {scope} = state;
  actionForm("Drop checkpoint?", `<p>You’ll lose the comparison with <strong>${esc(name)}</strong> in
    <code>${esc(scope)}</code>. Your memories and their versions stay in place.</p>`,
  "Drop checkpoint", async () => {
    const data = await post("checkpoints", {operation: "drop", name, scope});
    state.mark = "";
    return {message: data.removed ? "Checkpoint dropped" : "This checkpoint is already gone"};
  });
}

function followNewScope(scope) {
  if (state.scope && scope !== state.scope) {
    Object.assign(state, {scope, query: "", offset: 0, kind: "", mark: ""});
    scopeOptions();
    showControls();
  }
}

function editBlock(m, append = false) {
  const title = !m ? "New block" : append ? "Add a line" : "Edit block";
  const options = scopes.map(r => `<option value="${esc(r.scope)}"></option>`).join("");
  const setup = m
    ? `<p>Editing <strong>${esc(m.block.name)}</strong> in <code>${esc(m.scope)}</code>. Earlier versions stay in history.</p>`
    : `<div class="columns">
        <label>Name<input name="name" required autofocus autocomplete="off" placeholder="e.g. writing style"></label>
        <label>Scope<input name="scope" value="${esc(state.scope || "user")}" list="scopes" autocomplete="off" required></label>
        <datalist id="scopes">${options}</datalist>
      </div>
      <p class="subtle">Blocks are pinned in their scope. Names use lowercase letters and spaces become hyphens.</p>`;
  const start = m && !append ? m.content : "";
  const prefix = append ? m.content + "\n" : "";
  actionForm(title, `${setup}
    ${append ? `<blockquote>${esc(m.content)}</blockquote>` : ""}
    <label>${append ? "New text" : "Block text"}
      <textarea name="content" rows="${append ? 3 : 5}" ${m ? "autofocus" : ""} required
        aria-describedby="usage">${esc(start)}</textarea>
    </label>
    <div class="columns budget">
      <label>Character limit<input type="number" name="limit" min="64" max="4000" required
        value="${m?.block.max_chars ?? 1200}"></label>
      <output id="usage" class="subtle" aria-live="polite"></output>
    </div>`, append ? "Append to block" : "Save block", async fields => {
    const content = fields.get("content").trim();
    if (!content) throw new Error("Enter some text for this block.");
    const target = m ? {scope: m.scope, name: m.block.name, expected_revision: m.revision}
      : {scope: fields.get("scope").trim().replace(/^\/+|\/+$/g, ""), name: fields.get("name").trim(), expect_new: true};
    const {block} = await post("blocks", {...target, content, max_chars: Number(fields.get("limit")), append});
    if (!m) followNewScope(block.scope);
    const message = block.status === "duplicate" ? "No changes" : "Block saved";
    return {open: block.id, message: message + (block.content !== prefix + content ? " · Check the saved text" : "")};
  });
  const form = $("#detail form");
  const usage = $("#usage");
  function count() {
    const limit = form.elements.limit;
    const used = Array.from(prefix + form.elements.content.value.trim()).length;
    const left = limit.valueAsNumber - used;
    const over = !limit.validity.valid || left < 0;
    usage.textContent = !limit.validity.valid ? "Choose 64 to 4,000 characters." :
      left < 0 ? `${-left} over the limit` : left === 1 ? "1 character left" : `${left} characters left`;
    usage.classList.toggle("warning", over);
    form.querySelector("[type=submit]").disabled = over;
  }
  form.oninput = count;
  count();
}

function editMemory(m) {
  const active = m?.scope || state.scope || "global";
  const types = ["fact", "preference", "decision", "procedure", "lesson", "event"];
  const kindOptions = types.map(v => `<option>${v}</option>`).join("");
  const options = scopes.filter(r => r.resumable !== false).map(r => `<option value="${esc(r.scope)}"></option>`).join("");
  const content = `<label>Memory<textarea name="content" rows="5" placeholder="What should Teresis remember?" autofocus required>${esc(m?.content)}</textarea></label>`;
  if (journal) {
    const key = m ? `<p>Editing <code>${esc(m.key)}</code> creates a new version. Results based on this memory may become inactive.</p>`
      : `<label>Key <span class="subtle">(optional)</span><input name="key" autocomplete="off" placeholder="e.g. deploy.day"></label>
         <p class="subtle">Leave the key blank to generate one. Anyone who can read this journal can see the memory.</p>`;
    return actionForm(m ? "Edit memory" : "New memory", content + key, m ? "Save changes" : "Save memory", async fields => {
      const body = {content: fields.get("content").trim()};
      if (m) body.expected_revision = m.revision;
      else body.key = fields.get("key").trim();
      const saved = await post(m ? memoryPath(m.id) : "memories", body);
      return {open: saved.id, message: "Memory saved"};
    });
  }
  const setup = m ? `<p class="subtle">Changes to the text create a version in <code>${esc(m.scope)}</code>.
    You can still inspect earlier versions.</p>` : `<div class="columns">
      <label>Scope<input name="scope" list="scopes" maxlength="512" required value="${esc(active)}" autocomplete="off">
        ${canResume(active) ? "" : '<span class="subtle">Choose a project path like project/atlas to add a memory.</span>'}
        <datalist id="scopes">${options}</datalist></label>
      <label>Kind<select name="kind">${kindOptions}</select></label>
    </div>
    <label>Key <span class="subtle">(optional)</span><input name="key" placeholder="e.g. deploy.day" autocomplete="off"></label>
    <p class="subtle">A key names one value in this scope. To change an existing value, edit its memory.</p>`;
  const pin = `<label class="check"><input name="pinned" type="checkbox" ${m?.pinned ? "checked" : ""}>Pin in this scope</label>`;
  actionForm(m ? "Edit memory" : "New memory", content + setup + pin, m ? "Save changes" : "Save memory", async fields => {
    const body = {content: fields.get("content").trim(), pinned: fields.has("pinned")};
    if (!body.content) throw new Error("Enter some text to remember.");
    if (m) body.expected_revision = m.revision;
    else {
      body.scope = fields.get("scope").trim().replace(/^\/+|\/+$/g, "");
      if (!body.scope) throw new Error("Choose a scope.");
      body.kind = fields.get("kind");
      body.key = fields.get("key").trim() || null;
      body.expect_new = true;
    }
    const saved = await post(m ? memoryPath(m.id) : "memories", body);
    if (!m) followNewScope(body.scope);
    const note = saved.redacted?.length ? " · Secret values removed" : "";
    return {open: saved.id, message: "Memory saved" + note};
  });
}

function forgetMemory(m) {
  const note = journal ? "This hides the memory from Browse and Recall. Results that rely on it may disappear too. The journal keeps the text in its history."
    : "This removes the memory from active recall. It remains in the database until purged.";
  actionForm("Forget memory?", `<p>${note}</p>
    <blockquote>${esc(m.content)}</blockquote>`, "Forget memory", async () => {
    await post(memoryPath(m.id) + "/forget", {expected_revision: m.revision});
    return {message: "Memory forgotten"};
  });
}
function reviewMemory(button) {
  const row = button.closest("article");
  const {id, revision} = row.dataset;
  const promote = button.dataset.reviewAction === "promote";
  const explanation = promote ? "This makes the record available for recall." : "This removes the proposed memory from review.";
  actionForm(promote ? "Promote memory?" : "Reject memory?",
    `<p>${explanation}</p><blockquote>${esc(row.querySelector(".content").textContent)}</blockquote>`,
    promote ? "Promote" : "Reject", async () => {
      await post(memoryPath(id) + (promote ? "/promote" : "/forget"), {expected_revision: revision});
      return {message: promote ? "Memory promoted" : "Memory rejected"};
    });
}
function resolveConflict(button) {
  const action = button.dataset.conflictAction;
  const row = button.closest("article");
  const sides = [...row.querySelectorAll(".side")];
  if (action === "second") sides.reverse();
  const [keep, other] = sides.map(el => el.dataset);
  const values = sides.map(el => `<blockquote>${esc(el.querySelector(".content").textContent)}</blockquote>`);
  if (action === "reopen") {
    actionForm("Reopen pair?", `<p>Teresis can flag this pair again. Both memories stay active.</p>${values.join("")}`,
      "Reopen pair", async () => {
        await post("conflicts/reopen", {a: keep.open, b: other.open, token: button.dataset.token});
        return {message: "Pair reopened"};
      });
    return;
  }
  const dismiss = action === "dismiss";
  const body = dismiss
    ? `<p>Both memories stay active. To see warnings again, reopen this pair in Conflicts under Kept both.</p>${values.join("")}`
    : `<div><h3>Keep active</h3>${values[0]}</div><div><h3>Mark as replaced</h3>${values[1]}</div>`;
  actionForm(dismiss ? "Keep both?" : "Resolve conflict?", body,
    dismiss ? "Keep both" : "Confirm choice", async () => {
      await post("conflicts/" + (dismiss ? "dismiss" : "keep"), {
        keep: keep.open, other: other.open, ask_token: row.dataset.askToken,
        expected_keep_revision: keep.revision, expected_other_revision: other.revision,
      });
      return {message: dismiss ? "Kept both memories" : "Conflict resolved"};
    });
}

async function previewRestore(scope, id) {
  const request = showPanel("Restore version", "<p>Checking version history…</p>");
  try {
    const plan = await post("restore", {operation: "preview", scope, id});
    if (request !== panelId || !panel.open) return;
    const expiry = plan.expires_at == null ? "No expiry." : `Expires ${fmt(plan.expires_at, true)}.`;
    actionForm("Preview restore", `<div><h3>Current text</h3><blockquote>${esc(plan.current.content)}</blockquote></div>
      <div><h3>Restore this text</h3><blockquote class="chosen">${esc(plan.source.content)}</blockquote></div>
      <p>A new version will keep the current tags, pin and importance in <code>${esc(scope)}</code>.
      ${expiry} The two earlier versions stay in history.</p>`, "Restore as new version", async () => {
      const saved = await post("restore", {operation: "apply", id, scope, token: plan.token});
      return {message: "Version restored", open: saved.id};
    });
  } catch (err) {
    if (request === panelId) {
      $("#detail").innerHTML = "<p>Only ordinary earlier versions with a single active successor can be restored.</p>";
      panelError(err);
    }
  }
}

function properties(rows) {
  return `<dl>${rows.filter(([,v]) => v != null && v !== "").map(([key, value]) =>
    `<dt>${esc(key)}</dt><dd>${esc(value)}</dd>`).join("")}</dl>`;
}

function showStats() {
  if (journal) return showPanel("Native journal", `
    ${properties([["File", stats.journal], ["Active memories", stats.active], ["Teresis", stats.version]])}
    <p>This file holds one shared workspace. Everyone with access to the file can read its memories.</p>
    <p>Browse and Recall show current memories. Open one to see its recent versions. Forgetting a memory leaves its text in the journal.</p>`);
  const rows = [["Active memories", stats.active], ["Total records", stats.total], ["Replaced", stats.superseded],
    ["Forgotten", stats.deleted], ["Waiting for review", stats.review], ["Entities", stats.entities], ["Links", stats.links]];
  showPanel(stats.demo ? "Practice database" : "Local database", `
    ${stats.demo ? "<p>This practice session uses temporary data. Changes disappear when the server stops.</p>" : ""}
    ${properties(rows)}
    <h3>Records by scope</h3>${properties(scopes.map(r => [r.scope, r.n]))}
    <p class="subtle">Teresis ${esc(stats.version)} · Press <kbd>/</kbd> to focus search.</p>`);
}

function parentButton(m) {
  if (!m.parent_count) return "";
  const label = m.parent_count === 1 ? "1 replaced record" : `${m.parent_count} replaced records`;
  return `<button data-parents="${esc(m.id)}" data-scope="${esc(m.scope)}">${label}</button>`;
}

async function openParents(id, scope, offset = 0) {
  const request = showPanel("Replaced records", "<p>Reading earlier versions…</p>");
  const limit = 10;
  try {
    const data = await api("predecessors?" + new URLSearchParams({id, scope, limit, offset}));
    if (request !== panelId || !panel.open) return;
    const records = data.items.map(m => `<button class="memory-row" data-parent="${esc(m.id)}">
      <span class="row-body"><span class="meta">${badge(m.kind)} Saved ${fmt(m.created_at)}
        <code>${esc(m.id)}</code></span><span class="content clamp">${esc(m.content)}</span>
      </span>${icon("right")}</button>`).join("");
    showPanel("Replaced records", `<div class="section-head">
      <p class="subtle">Replaced by <code>${esc(id)}</code></p>
      <button data-open="${esc(id)}">Back to memory</button></div>
      ${records || empty("No earlier records here")}${paging(data, offset, limit)}`);
    panel.querySelectorAll("[data-parent]").forEach(button => {
      button.onclick = () => openMemory(button.dataset.parent, "", () => openParents(id, scope, offset));
    });
    panel.querySelectorAll(".paging button").forEach(button => {
      button.onclick = e => {
        e.stopPropagation();
        openParents(id, scope, Number(button.dataset.offset));
      };
    });
  } catch (err) {
    if (request !== panelId || !panel.open) return;
    $("#detail").replaceChildren();
    panelError(err);
  }
}

function versionRow(h, index, lastMerge) {
  const offer = !journal && index >= lastMerge && h.status === "superseded" && h.kind !== "episode" &&
    !h.key?.startsWith("block.") && canResume(h.scope);
  return `<li>
    <div class="meta">${badge(statusLabel(h.status), h.status === "current")}${journal ? `Record ${esc(h.id)}` : fmt(h.created_at, true)}
      ${h.block ? ` · ${esc(h.block.max_chars)} character limit` : ""}</div>
    <p class="diff">${h.diff_html ?? esc(h.content)}</p>
    ${parentButton(h)}
    ${offer ? `<button data-restore="${index}">Preview restore</button>` : ""}
  </li>`;
}

async function openMemory(id, notice = "", back = null) {
  const request = showPanel("Memory", "<p>Reading memory…</p>");
  try {
    const {memory: m, receipt, entities, history, history_truncated, history_hidden, older_id, newer_id} = await api(memoryPath(id) + "?window=20");
    if (request !== panelId || !panel.open) return;
    const active = ["current", "candidate", "needs_recheck"].includes(m.status);
    const origin = receipt?.origin === "user-explicit-tool" ? "Saved by the user" : receipt?.said;
    const rows = journal ? [["Record", m.id], ["Key", m.key], ["Source records", m.inputs.join(", ")]] : [
      ["ID", m.id], ["Scope", m.scope], ["Key", m.key], ["Source", m.source], ["Origin", origin],
      ["Trust", receipt?.trust], ["Agent", receipt?.agent], ["Importance", m.importance],
      ["Created", fmt(m.created_at, true)], ["Updated", fmt(m.updated_at, true)],
      ["Expires", m.expires_at != null ? fmt(m.expires_at, true) : null], ["Accesses", m.access_count ?? 0],
    ];
    const controls = active && m.editable !== false ? `<div class="actions">
      <button id="edit" class="primary">${m.block ? "Edit block" : "Edit"}</button>
      ${journal ? "" : m.block ? '<button id="append">Add a line</button>' : `<button id="pin">${m.pinned ? "Unpin" : "Pin"}</button>`}
      <button id="forget" class="quiet">Forget</button></div>` : "";
    const warning = m.status === "needs_recheck" ? "Supporting evidence has changed. Check this decision before relying on it." :
      (receipt?.stale?.length || receipt?.stale_whole ? "Newer records may have replaced information in this conversation." : "");
    const lastMerge = history.reduce((last, row, i) => "parent_count" in row ? i : last, -1);
    const label = history_truncated ? `Latest ${history.length} retained versions` : older_id || newer_id ? "Nearby versions" : `Versions · ${history.length}`;
    const versions = history.length > 1 ? `<section><div class="section-head"><h3>${label}</h3>
      ${newer_id ? `<button data-open="${esc(newer_id)}">Newer versions</button>` : ""}</div>
      <ol class="versions">${history.map((v, i) => versionRow(v, i, lastMerge)).reverse().join("")}</ol>
      ${older_id ? `<button class="older" data-open="${esc(older_id)}">Older versions</button>` : ""}</section>` : parentButton(m);
    showPanel(m.block ? `Block · ${m.block.name}` : "Memory", `<div class="stack">
      ${back ? '<div><button id="back">Back to records</button></div>' : ""}
      ${notice ? `<p class="subtle" role="status">${esc(notice)}</p>` : ""}
      <div class="meta">${badge(m.kind)}${badge(statusLabel(m.status), m.status === "current")}
        ${m.pinned ? badge("Pinned") : ""}${esc(m.scope)}</div>
      ${warning ? `<p class="warning">${esc(warning)}</p>` : ""}
      <p class="content large">${esc(m.content)}</p>
      ${m.block ? `<p class="subtle">${Array.from(m.content).length}/${esc(m.block.max_chars)} characters</p>` : ""}
      ${m.tags?.length ? `<div class="meta">${m.tags.map(t => badge(t)).join("")}</div>` : ""}
      ${controls}
      ${history_hidden ? '<p class="subtle">Earlier versions are hidden by safety checks.</p>' : ""}
      ${versions}
      <section><div class="section-head"><h3>Source &amp; details</h3>
        ${journal ? '<button id="copy-key" class="quiet">Copy key</button>' : ""}
        <button id="copy" class="quiet">${icon("copy")}Copy ID</button></div>${properties(rows)}</section>
      ${entityChips(entities)}
    </div>`);
    if (active && m.editable !== false) {
      $("#edit").onclick = () => m.block ? editBlock(m) : editMemory(m);
      $("#forget").onclick = () => forgetMemory(m);
      if (m.block) $("#append").onclick = () => editBlock(m, true);
      else if (!journal) $("#pin").onclick = () => commit(async () => {
        await post(memoryPath(id) + "/pin", {pinned: !m.pinned, expected_revision: m.revision});
        return {message: m.pinned ? "Memory unpinned" : "Memory pinned", open: id};
      });
    }
    const copyField = (value, name) => async e => {
      const button = e.currentTarget;
      try {
        await navigator.clipboard.writeText(value);
        button.textContent = name + " copied";
      } catch {
        button.textContent = "Select the " + name + " below";
      }
    };
    $("#copy").onclick = copyField(id, "ID");
    if (journal) $("#copy-key").onclick = copyField(m.key, "Key");
    if (back) $("#back").onclick = back;
    panel.querySelectorAll("[data-parents]").forEach(button => {
      button.onclick = () => openParents(button.dataset.parents, button.dataset.scope);
    });
    panel.querySelectorAll("[data-restore]").forEach(button => {
      button.onclick = () => previewRestore(m.scope, history[button.dataset.restore].id);
    });
  } catch (err) {
    if (request === panelId) {
      $("#detail").replaceChildren();
      panelError(err);
    }
  }
}
