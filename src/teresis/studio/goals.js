// All write actions use the scope and version visible when the owner opened the panel.
function goalButton(action, label, key = "", style = "quiet") {
  return `<button type="button" class="${style}" data-goal-action="${action}" data-key="${esc(key)}">${esc(label)}</button>`;
}

function goalStatus(g) {
  const {coverage: c} = g;
  const counts = c ? `${esc(g.release)} · ${c.pass} passed · ${c.fail} failed · ${c.pending} pending` : "No release checks yet";
  return `<div class="meta"><span class="badge gold">${esc(g.display_status || g.status)}</span>${counts}</div>`;
}

function goalOverview(goals) {
  if (!goals?.length) return "";
  return `<section><div class="section-head"><h2>Ongoing goals</h2>${goalButton("create", "New goal")}</div>
    ${goals.map(g => {
      const issue = g.followups[0];
      const task = issue ? g.tasks.find(t => t.id === issue.task && t.reported) : g.tasks.find(t => t.reported);
      const next = task?.reported.waiting || task?.finding ||
        (issue ? issue.subject + " · " + issue.criterion : task?.reported.next_check);
      return `<article class="review">${goalStatus(g)}
        <h3>${esc(g.outcome)}</h3>
        <p class="subtle">${esc(next || g.metric)}</p>
        <div class="actions">${goalButton("open", "Progress & review", g.id, "")}
        ${task?.owner ? `<span class="meta">With ${esc(task.owner)}</span>` : ""}</div></article>`;
    }).join("")}</section>`;
}

function taskDetail(t) {
  const r = t.reported, e = t.evidence;
  return `<article class="review"><div class="meta">${esc(t.status)} · ${esc(t.owner || "Unassigned")}</div>
    <h3>${esc(t.title || t.id)}</h3>
    ${t.needs_recheck ? "<p>Work stopped. Check this task’s current brief and evidence.</p>" : ""}
    ${e ? `<p><strong>${esc(t.finding)}</strong></p>
      ${t.suggestion ? `<p>${esc(t.suggestion)}</p>` : ""}
      <details><summary>${e.receipt ? "Check receipt" : "Registered check"}</summary>
      <p>${esc(e.release)} · ${esc(e.check)}${e.width ? " · " + esc(e.width) + " px" : ""}</p>
      ${e.receipt ? `<p>${esc(fmt(e.observed_at, true))} · ${esc(e.receipt)}</p>` : ""}
      ${e.previous_receipt ? `<p>Previous result · ${esc(e.previous_receipt)}</p>` : ""}
      <p>SHA-256 <code>${esc(e.digest)}</code></p></details>` : ""}
    ${r ? `${Object.entries({done: "Reported", failed: "Failed", waiting: "Waiting", next_check: "Next check"})
      .filter(([key]) => r[key]).map(([key, title]) => `<p><strong>${title}</strong> ${esc(r[key])}</p>`).join("")}
      <div class="actions">${goalButton("progress", "Save progress", t.id)}
      ${goalButton("steer", "Change brief", t.id)}
      ${["planned", "failed"].includes(t.status) ? goalButton("transfer", "Transfer", t.id) : ""}</div>` : ""}
  </article>`;
}

function proposalDetail(p) {
  const b = p.payload, rule = b.lesson;
  const text = rule ? [rule.when, ...rule.how, ...rule.check].map(esc).join(" · ")
    : `${esc(b.selected)} over ${esc(b.alternative)}`;
  const except = rule?.exception || b.exception;
  return `<article class="review"><div class="meta">${esc(p.family)} · ${esc(p.facet)} · ${esc(p.status)}</div>
    <h3>${text}</h3>${except ? `<p>Except ${esc(except)}</p>` : ""}
    ${b.example ? `<p>${esc(b.example)}</p>` : ""}
    <details><summary>Evidence from ${p.tasks} task${p.tasks === 1 ? "" : "s"}</summary>
      ${p.sources.map(s => `<div class="actions"><button data-open="${esc(s.id)}">View source</button>
      ${goalButton("exclude", "Stop using this example", s.sample)}</div>`).join("")}</details>
    <div class="actions">${p.status === "active" ? goalButton("revoke", "Withdraw", p.id) :
      goalButton("approve", "Approve", p.id, "primary") + goalButton("reject", "Reject", p.id)}</div>
  </article>`;
}

function goalField(name, label, value = "", optional = false) {
  return `<label>${esc(label)}<input name="${name}" value="${esc(value)}" maxlength="300" ${optional ? "" : "required"}></label>`;
}

function editGoal(scope, g) {
  actionForm(g ? "Edit goal" : "New goal", `<p class="subtle">${esc(scope)} · Changing the outcome or measure starts a new revision. Linked work will need review.</p>
    ${goalField("outcome", "What should stay true?", g?.outcome)}
    ${goalField("metric", "How will you check?", g?.metric || "Owner review")}
    <label>Review interval in seconds, or 0 for manual
      <input type="number" name="interval" min="0" max="31622400" required value="${g?.interval ?? 0}"></label>
    <label class="check"><input type="checkbox" name="learning" ${g?.learning ? "checked" : ""}>Learn locally from examples I choose</label>
    <p class="subtle">You approve each lesson. Scheduled reviews need the local runner. Studio starts no paid calls.</p>`,
    g ? "Save changes" : "Create goal", async f => {
      await post("goals", {scope, operation: g ? "edit" : "create", id: g?.id, version: g?.version,
        outcome: f.get("outcome"), metric: f.get("metric"), interval: Number(f.get("interval")), learning: f.has("learning")});
      return {message: "Goal saved"};
    });
}

async function openGoal(scope, id) {
  const request = showPanel("Goal", '<p class="loading">Loading progress…</p>');
  try {
    const {goal: g, proposals, samples, policies, questions, history, queue} = await api("goals?" + new URLSearchParams({scope, id}));
    if (request !== panelId) return;
    const active = g.status === "active";
    const write = async (operation, data = {}) => {
      await post("goals", {scope, id, operation, ...data});
      return {message: "Goal updated"};
    };
    showPanel("Progress & review", `<div class="stack"><section>${goalStatus(g)}<h2>${esc(g.outcome)}</h2>
      <p>${esc(g.metric)}</p><p class="subtle">Revision ${g.revision} · ${esc(scope)}
      ${g.next_due ? " · Next review " + esc(fmt(g.next_due, true)) : ""}</p>
      <div class="actions">${goalButton("edit", "Edit goal")}
      ${active ? goalButton("pause", "Pause") : goalButton("activate", "Resume goal")}
      ${goalButton("close", "Close goal")}</div></section>
      <section><div class="section-head"><h3>Work</h3>${active ? goalButton("link", "Link handoff") : ""}</div>
      ${g.followups.map(f => `<p>${esc(f.subject)} · ${esc(f.criterion)} ${f.task ? "" : goalButton("link", "Link", f.id)}</p>`).join("")}
      ${g.tasks.map(taskDetail).join("")}
      ${queue.jobs.filter(j => ["unknown","failed"].includes(j.state)).map(j =>
        `<p>${esc(j.kind)} · ${esc(j.state)} · ${esc(j.id)} · ${j.reserved} reserved</p>`).join("")}</section>
      ${g.learning && active ? `<section><h3>What agents learn</h3>
      <div class="actions">${goalButton("choice", "Compare examples") + goalButton("learn", "Check for lessons")}</div>
      ${questions.map(q => `<p>${esc(q.family)} · Which ${esc(q.facet)} works here, ${esc(q.options.join(" or "))}?
      Your choices differed. Compare another example or ${goalButton("dismiss", "Dismiss", q.id)}</p>`).join("")}
      ${[...new Set(proposals.filter(p => p.status === "active").map(p => p.family))]
        .map(family => goalButton("preview", "Compare formats · " + family, family)).join("")}
      ${proposals.filter(p => ["active","tested"].includes(p.status)).map(proposalDetail).join("")}
      <details><summary>Recent observations (${samples.length})</summary>
      ${samples.map(s => `<p>${esc(s.task)} · ${esc(s.facet)} · ${esc(s.payload.vote || s.kind)}
      ${goalButton("exclude", "Remove", s.id)}</p>`).join("")}</details>
      ${policies.filter(p => p.status !== "frozen").map(p => `<p>${esc(p.model)} · ${esc(p.variant)} · ${p.result.wins} wins, ${p.result.losses} losses in ${p.result.tasks} trials
      ${p.status === "active" ? goalButton("revert", "Use default", p.id) :
        p.result.qualified && p.status === "tested" ? goalButton("publish", "Use this format", p.id) : esc(p.status)}</p>`).join("")}
      </section>` : ""}
      <details><summary>Recent activity</summary>${history.events.reverse().map(e =>
        `<p>${esc(fmt(e.received, true))} · ${esc(e.actor || "Local")} · ${esc(e.kind)}
        ${e.kind === "receipt" ? esc([e.detail.subject, e.detail.check, e.detail.result, e.detail.status].join(" · ")) : ""}</p>`).join("")}</details></div>`);
    $("#detail [class=stack]").onclick = event => {
      const button = event.target.closest("[data-goal-action]");
      if (!button || saving) return;
      const {goalAction: op, key} = button.dataset;
      const task = g.tasks.find(t => t.id === key);
      const fields = goalField;
      if (op === "edit") return editGoal(scope, g);
      if (op === "preview") {
        const request = showPanel("Compare formats", "<p>Checking current evidence…</p>");
        post("goals", {scope, id, operation: op, family: key}).then(({variants}) => {
          if (request !== panelId) return;
          showPanel("Compare formats", Object.entries(variants).map(([name, result]) =>
            `<article class="review"><h3>${esc(name)} · ${result.tokens} estimated tokens</h3>
            <p>${esc(result.text || "No eligible guidance at this budget.")}</p></article>`).join(""));
        }).catch(err => { if (request === panelId) panelError(err); });
        return;
      }
      if (op === "choice") {
        const event_id = crypto.randomUUID();
        return actionForm("Compare examples",
          fields("source", "Source memory ID") + fields("task", "Independent task ID") +
          fields("family", "Applies to") + fields("facet", "Attribute") +
          fields("selected", "First option") + fields("alternative", "Second option") +
          `<label>Choice<select name="vote"><option value="selected">Prefer the first</option>
          <option value="both">Both work</option><option value="neither">Neither</option>
          <option value="only_here">First for this task only</option></select></label>` +
          fields("exception", "Except when", "", true) + fields("example", "Example", "", true),
          "Save choice", f => write(op, {...Object.fromEntries(f), event_id, revision: g.revision, version: g.version}));
      }
      if (op === "link") return actionForm("Link handoff", fields("task", "Open handoff task ID") +
        fields("family", "Task family for approved guidance", "", true),
        "Link", f => write(op, {task: f.get("task"), family: f.get("family"), revision: g.revision, followup: key || undefined}));
      if (op === "transfer") return actionForm("Transfer work", fields("to", "New worker’s client ID"), "Transfer",
        f => write(op, {task: key, version: task.version, to: f.get("to")}));
      if (op === "steer") return actionForm("Change brief",
        "<p>Stop this handoff and mark linked checks as withdrawn. A new offer will need review.</p>" +
        fields("brief", "Updated brief"), "Stop and revise",
        f => write(op, {task: key, version: task.version, brief: f.get("brief")}));
      if (op === "progress") {
        const event_id = crypto.randomUUID();
        return actionForm("Save progress", Object.entries({done: "Completed", failed: "Failed approach",
          waiting: "Waiting for", next_check: "Next check"}).map(([k, label]) => fields(k, label, task.reported[k], true)).join(""),
          "Save report", f => write(op, {task: key, version: task.version, event_id,
            ...Object.fromEntries([...f].map(([k, v]) => [k, v.trim() || null]))}));
      }
      if (op === "close") return actionForm("Close goal", "<p>Stop future work and automatic guidance. History stays available.</p>",
        "Close goal", () => write(op, {version: g.version}));
      if (op === "exclude") return actionForm("Remove example", "<p>Remove this example and any lessons and formats built from it. The source memory remains.</p>",
        "Remove", () => write(op, {sample: key}));
      const input = {approve: {proposal: key}, reject: {proposal: key}, revoke: {proposal: key},
        publish: {policy: key}, revert: {policy: key}, dismiss: {question: key}, learn: {}};
      commit(() => write(op, input[op] || {version: g.version}));
    };
  } catch (err) {
    if (panelId === request) panelError(err);
  }
}

document.addEventListener("click", event => {
  const button = event.target.closest("button[data-goal-action]");
  if (!button || saving || event.composedPath().includes(panel)) return;
  if (button.dataset.goalAction === "create") editGoal(state.scope);
  if (button.dataset.goalAction === "open") openGoal(state.scope, button.dataset.key);
});
