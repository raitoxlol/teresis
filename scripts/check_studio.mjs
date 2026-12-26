// Optional browser check. Use PLAYWRIGHT and CHROMIUM as in site/scripts/art.
// Run from the repository root with PYTHON pointing at a Teresis environment.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, readdir, rm } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT || "playwright");
const dir = await mkdtemp(join(tmpdir(), "studio-test-"));
const token = "practice-only";
const entry = process.env.TERESIS_APP ? [resolve(process.env.TERESIS_APP)] : ["-m", "teresis"];
const server = spawn(process.env.PYTHON || "python3", [...entry, "ui", "--demo", "--no-browser", "--port", "0"], {
  stdio: ["ignore", "pipe", "inherit"],
  env: {PATH: process.env.PATH, HOME: dir, PYTHONPATH: process.env.TERESIS_APP ? "" : resolve("src"), PYTHONDONTWRITEBYTECODE: "1",
        TERESIS_DB: join(dir, "untouched.db"), TERESIS_UI_TOKEN: token},
});
const stopped = once(server, "exit");
const errors = [];
const button = (p, name) => p.getByRole("button", {name, exact: true});
const click = (p, name) => button(p, name).click();
const ready = p => p.locator("#results[aria-busy=false]").waitFor();
let browser;

async function openTab(url) {
  const p = await browser.newPage({viewport: {width: 1260, height: 880}});
  p.setDefaultTimeout(6000);
  p.on("pageerror", error => errors.push(error.message));
  p.on("request", req => {
    if (!req.url().startsWith(url)) errors.push("Unexpected request outside the inspector");
  });
  p.on("console", msg => {
    if (/status of 400/.test(msg.text()) && msg.location().url.endsWith("/api/citations")) return;
    if (msg.type() === "error" && !/status of (401|409)/.test(msg.text())) errors.push(msg.text());
  });
  await p.goto(url);
  await p.getByLabel("Access token").fill(token);
  await p.getByLabel("Access token").press("Enter");
  await ready(p);
  await p.locator("#demo").waitFor();
  return p;
}

async function view(p, name) {
  if (await p.locator("#menu").isVisible()) await click(p, "Menu");
  await p.locator(`nav [data-view="${name}"]`).click();
  await ready(p);
  assert.equal(await p.locator("nav [aria-current]").getAttribute("data-view"), name);
  assert.equal(await p.getByRole("alert").count(), 0);
  assert(await p.evaluate(() => document.body.scrollWidth <= window.innerWidth), `Overflow in ${name}`);
}

async function inspectMeeting(p) {
  await p.locator(".memory-row").filter({hasText: "North Pier"}).first().click();
  await p.locator("#detail .versions").waitFor();
}

async function switchWhileCopying(p) {
  const opened = await p.evaluate(async () => {
    let deny;
    Object.defineProperty(navigator, "clipboard", {configurable: true, value: {
      writeText: () => new Promise((_, reject) => { deny = reject; }),
    }});
    document.querySelector("[data-copy]").click();
    const picker = document.querySelector("#scope");
    picker.value = "project/westlake";
    picker.dispatchEvent(new Event("change"));
    deny();
    await Promise.resolve();
    return document.querySelector("#panel").open;
  });
  if (opened) {
    errors.push("The old brief opened over another project");
    await click(p, "Close");
  }
  await ready(p);
  await p.locator("#scope").selectOption("project/atlas");
  await ready(p);
}

async function checkCitations(p, text, heading) {
  await click(p, "Check citations");
  const panel = p.locator("#panel");
  const field = panel.getByLabel("Brief, cited answer or JSON");
  await field.fill(text);
  await click(panel, "Check versions");
  await panel.getByRole("heading", {name: heading}).waitFor();
  assert.equal(await panel.locator("textarea").count(), 0);
  assert(await panel.evaluate(el => el.scrollWidth <= el.clientWidth));
}

async function cancelCitationCheck(p, brief) {
  await click(p, "Check citations");
  const input = p.getByLabel("Brief, cited answer or JSON");
  for (const text of ["No references here.", brief.padEnd(262150) + "\n- Recent · stale"]) {
    await input.fill(text);
    const invalid = p.waitForResponse("**/api/citations");
    await click(p, "Check versions");
    assert.equal((await invalid).status(), 400);
    await p.locator("#error").waitFor();
    assert((await input.inputValue()) === text, "A pasted report was truncated");
  }
  await input.fill(brief);
  let hold;
  const intercepted = new Promise(resolve => { hold = resolve; });
  await p.route("**/api/citations", hold, {times: 1});
  await click(p, "Check versions");
  const route = await intercepted;
  await click(p, "Cancel");
  await click(p, "Save checkpoint");
  const response = p.waitForResponse("**/api/citations");
  await route.continue();
  await (await response).finished();
  await p.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert.equal(await p.locator("#panel-title").textContent(), "Save checkpoint");
  await click(p, "Close");
}

async function checkMergedHistory(p) {
  await p.evaluate(async () => {
    async function send(path, body) {
      const response = await fetch("/api/" + path, {method: "POST", headers: {
        "Content-Type": "application/json", Authorization: "Bearer " + sessionStorage.getItem("teresis_token"),
      }, body: JSON.stringify(body)});
      if (!response.ok) throw new Error("Could not set up earlier records");
      return response.json();
    }
    const scope = "project/atlas";
    const head = await send("memories", {scope, content: "The final route goes via Cedar Avenue."});
    for (let i = 1; i <= 12; i++) {
      const old = await send("memories", {scope, key: "route." + i, content: "Earlier route " + i});
      await send("conflicts/keep", {keep: head.id, other: old.id});
    }
    for (let i = 0; i < 26; i++) {
      await send("memories", {scope, key: "depot", content: "Depot revision " + i});
    }
  });
  await view(p, "browse");
  await p.locator("#q").fill("Cedar Avenue");
  await p.locator("#results .memory-row").filter({hasText: "Cedar Avenue"}).click();
  const editor = p.locator("#panel");
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await p.route("**/api/predecessors?*", release, {times: 1});
  await click(editor, "12 replaced records");
  const pending = await held;
  await click(editor, "Close");
  await click(p, "New memory");
  const response = p.waitForResponse("**/api/predecessors?*");
  await pending.continue();
  await (await response).finished();
  await editor.locator("textarea").waitFor();
  await click(editor, "Close");
  await p.locator("#results .memory-row").filter({hasText: "Cedar Avenue"}).click();
  await click(editor, "12 replaced records");
  await click(editor, "Next");
  await editor.locator(".paging").filter({hasText: "11–12 of 12"}).waitFor();
  assert.equal(await editor.locator(".memory-row").count(), 2);
  assert(await editor.evaluate(dialog => dialog.scrollWidth <= dialog.clientWidth));
  const earlier = await editor.locator(".memory-row .content").first().textContent();
  await editor.locator(".memory-row").first().click();
  await editor.locator(".large").filter({hasText: earlier}).waitFor();
  assert.equal(await button(editor, "Preview restore").count(), 0);
  await click(editor, "Back to records");
  await editor.locator(".paging").filter({hasText: "11–12 of 12"}).waitFor();
  await click(editor, "Previous");
  await editor.locator(".paging").filter({hasText: "1–10 of 12"}).waitFor();
  const detailRequests = [];
  const count = req => { if (req.url().includes("/api/memories/")) detailRequests.push(req.url()); };
  p.on("request", count);
  await click(editor, "Back to memory");
  await editor.locator(".large").filter({hasText: "Cedar Avenue"}).waitFor();
  p.off("request", count);
  assert.equal(detailRequests.length, 1);
  await click(editor, "Close");
  await p.locator("#q").fill("Depot revision");
  await p.locator("#results .memory-row").filter({hasText: "Depot revision 25"}).click();
  await click(editor, "Older versions");
  await editor.locator(".large").filter({hasText: "Depot revision 4"}).waitFor();
  await click(editor, "Newer versions");
  await editor.locator(".large").filter({hasText: "Depot revision 25"}).waitFor();
  assert.equal(await editor.locator(".versions li").count(), 21);
  await click(editor, "Close");
}

async function checkBlocks(p, peer) {
  await view(p, "blocks");
  await click(p, "New block");
  const form = p.locator("#detail form");
  assert(await p.locator("#panel").evaluate(el => el.scrollWidth <= el.clientWidth));
  await form.getByLabel("Name").fill("Route Notes");
  await form.getByLabel("Scope").fill("project/atlas");
  const budget = form.getByLabel("Character limit");
  await budget.fill("64");
  await form.getByLabel("Block text").fill("🚢".repeat(65));
  assert.equal(await form.locator("output").textContent(), "1 over the limit");
  assert(await button(p, "Save block").isDisabled());
  await form.getByLabel("Block text").fill("Bring tickets 🚢");
  assert.equal(await form.locator("output").textContent(), "49 characters left");
  await click(p, "Save block");
  await click(p, "Edit block");
  await form.getByLabel("Block text").fill("Keep my unsaved draft.");
  await view(peer, "blocks");
  await peer.locator("#scope").selectOption("project/atlas");
  await ready(peer);
  await peer.locator(".memory-row").filter({hasText: "route-notes"}).click();
  await click(peer, "Add a line");
  await peer.getByLabel("New text").fill("Leave by six.");
  assert.equal(await peer.locator("#usage").textContent(), "35 characters left");
  await click(peer, "Append to block");
  await peer.locator(".large").filter({hasText: "Leave by six."}).waitFor();
  await click(p, "Save block");
  await p.locator("#error").waitFor();
  assert.match(await p.locator("#error").textContent(), /changed/);
  assert.equal(await form.getByLabel("Block text").inputValue(), "Keep my unsaved draft.");
  await click(p, "Cancel");
  await click(peer, "Edit block");
  await peer.getByLabel("Character limit").fill("128");
  await click(peer, "Save block");
  await peer.locator(".large").filter({hasText: "Leave by six."}).waitFor();
  assert.equal(await peer.locator(".versions li").count(), 3);
  await click(peer, "Close");
  await click(p, "Refresh");
  await p.locator(".memory-row").filter({hasText: "29/128 characters"}).waitFor();
  await click(p, "New block");
  await form.getByLabel("Name").fill("route-notes");
  await form.getByLabel("Block text").fill("Cannot replace it.");
  await click(p, "Save block");
  await p.locator("#error").waitFor();
  assert.match(await p.locator("#error").textContent(), /already exists/);
  await click(p, "Cancel");
}

async function checkScopeNavigation(p) {
  const picker = p.locator("#scope");
  const all = picker.locator('option[value=""]');
  const atlas = await picker.locator('option[value="project/atlas"]').elementHandle();
  await view(p, "ask");
  await view(p, "recall");
  assert.equal(await all.count(), 1);
  assert(await atlas.evaluate(option => option.isConnected), "Navigation rebuilt the scope list");
  await picker.selectOption({value: ""});
  await view(p, "resume");
  assert.equal(await all.count(), 0);
  assert.equal(await picker.inputValue(), "project/atlas");

  // A refresh must replace the choices even if the selection hasn't changed.
  await p.route("**/api/scopes", route => route.fulfill({json: [{scope: "project/atlas", n: 1}]}), {times: 1});
  await click(p, "Refresh");
  await ready(p);
  assert.equal(await picker.locator("option").count(), 1);
  await click(p, "Refresh");
  await ready(p);
  assert.equal(await picker.locator('option[value="project/westlake"]').count(), 1);
}

async function checkWorkspace(p) {
  const query = p.locator("#q");
  const focused = el => el.evaluate(node => node === document.activeElement);
  await p.setViewportSize({width: 390, height: 844});
  await p.locator("#menu").press("Enter");
  await p.keyboard.press("Tab");
  assert(await focused(p.locator("nav button").first()));
  await p.keyboard.press("Escape");
  assert(await focused(p.locator("#menu")));
  await p.keyboard.press("/");
  assert(await focused(query));
  const missing = 'nonexistent "<note>"';
  await query.fill(missing);
  await query.press("Enter");
  await button(p, "Search with Recall").press("Enter");
  await ready(p);
  assert.equal(await query.inputValue(), missing);
  assert.equal(await p.locator("nav [aria-current]").getAttribute("data-view"), "recall");
  await view(p, "browse");
  await p.locator("#kind").selectOption("decision");
  await query.fill(missing);
  await button(p, "Clear filters").press("Enter");
  await ready(p);
  assert(await focused(query));
  assert.equal(await p.locator("#scope").inputValue(), "project/atlas");
  assert.equal(await p.locator("#kind").inputValue(), "");
  assert.equal(await query.inputValue(), "");

  await view(p, "sessions");
  await query.fill("zzznosession");
  await query.press("Enter");
  await button(p, "Clear search").press("Enter");
  await ready(p);
  assert(await focused(query));
  assert.equal(await query.inputValue(), "");
  const result = p.locator("[data-session]").filter({hasText: "last sailing"});
  await result.press("Enter");
  await ready(p);
  assert(await focused(button(p, "Results")));
  const shown = await p.locator(".bubble").count();
  await button(p, "Later").press("Enter");
  await ready(p);
  assert(await focused(p.locator(".bubble").nth(shown)));
  await button(p, "Results").press("Enter");
  await ready(p);
  assert(await focused(result));
  await query.fill("Friday");
  await query.press("Enter");
  await ready(p);
  const hit = p.locator("[data-session]").filter({hasText: "Friday"}).first();
  await hit.press("Enter");
  await ready(p);
  assert(await focused(p.locator(".bubble.focus")));
  await button(p, "Results").press("Enter");
  await ready(p);
  assert(await focused(hit));

  await view(p, "resume");
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await p.route("**/api/resume?*", release, {times: 1});
  await button(p, "Refresh").press("Enter");
  const pending = await held;
  await p.locator("#results[aria-busy=true] .loading").waitFor();
  assert.equal(await p.locator("[data-copy]").count(), 0);
  await pending.fulfill({status: 409, json: {error: "Project changed"}});
  await p.getByRole("alert").filter({hasText: "Project changed"}).waitFor();
  await button(p, "Try again").press("Enter");
  await ready(p);
  assert(await focused(button(p, "Refresh")));
  await p.locator(".memory-row").first().press("Enter");
  await p.locator(".versions").waitFor();
  await p.locator("#detail #copy").focus();
  assert(await p.locator("#close").evaluate(el => el.getBoundingClientRect().top >= 0));
  await p.keyboard.press("Escape");
  assert(await focused(p.locator(".memory-row").first()));
  await p.setViewportSize({width: 1260, height: 880});
}

async function exercise(url) {
  const p = await openTab(url);
  const peer = await openTab(url);
  await checkScopeNavigation(peer);
  await checkWorkspace(peer);
  // Keep even demo records off the machine's real clipboard.
  await switchWhileCopying(p);
  await p.evaluate(() => Object.defineProperty(navigator, "clipboard", {
    configurable: true, value: {writeText: async text => { window.copied = text; }},
  }));
  await click(p, "Copy brief");
  const brief = await p.evaluate(() => window.copied);
  assert.match(brief, /Project handover/);
  assert.match(brief, /Saturday/);
  assert.doesNotMatch(brief, /Friday|upper deck|Westlake/);
  if (await p.locator(".clamp").count()) errors.push("Brief text can be clipped");
  await cancelCitationCheck(peer, brief);
  await checkCitations(peer, brief, "Versions match");
  assert.doesNotMatch(await peer.locator("#detail").textContent(), /Saturday/);
  await click(peer, "Close");
  await click(p, "Compare");
  await p.getByRole("heading", {name: "Since before-fieldwork"}).waitFor();
  assert.match(await p.locator(".summary:visible").last().textContent(), /1 revised/);
  await click(p, "Copy changes");
  const changes = await p.evaluate(() => window.copied);
  assert.match(changes, /before-fieldwork/);
  assert.match(changes, /Saturday/);
  assert.doesNotMatch(changes, /Friday|upper deck|Westlake/);
  if (await p.locator(".clamp").count()) errors.push("Changes can be clipped");
  await inspectMeeting(p);
  await click(p, "Preview restore");
  await button(p, "Restore as new version").waitFor();
  await inspectMeeting(peer);
  await click(peer, "Unpin");
  await button(peer, "Pin").waitFor();
  await click(p, "Restore as new version");
  await p.locator("#error").waitFor();
  assert.match(await p.locator("#error").textContent(), /stale/);
  await click(p, "Close");
  await click(p, "Refresh");
  await inspectMeeting(p);
  await click(p, "Preview restore");
  await click(p, "Restore as new version");
  await p.locator("#detail .large").filter({hasText: "Friday"}).waitFor();
  await click(p, "Close");
  await view(p, "resume");
  await checkCitations(p, brief, "Review changes");
  const updated = p.locator("#detail [data-open]").filter({hasText: "replaced"});
  assert.equal(await updated.count(), 1);
  await updated.click();
  await p.locator("#detail .large").filter({hasText: "Friday"}).waitFor();
  await click(p, "Close");
  await click(p, "Save checkpoint");
  await p.locator('[name="name"]').fill("after-trip");
  await click(p.locator("#panel"), "Save checkpoint");
  await p.locator('#mark option:checked:text-is("after-trip")').waitFor({state: "attached"});
  await click(p, "Drop");
  await click(p, "Drop checkpoint");
  await p.locator('#mark option:checked:text-is("before-fieldwork")').waitFor({state: "attached"});
  await p.locator("#q").fill("When does the last ferry leave?");
  await p.locator("#q").press("Enter");
  await p.locator(".memory-row").filter({hasText: "6 pm"}).locator(".cite").waitFor();
  await click(p, "Copy citations");
  assert.match(await p.evaluate(() => window.copied), /6 pm.*\(id /);

  await view(p, "ask");
  await click(p, "What color is the ticket booth?");
  await p.getByRole("heading", {name: "Needs review"}).waitFor();
  assert.equal(await p.locator(".cite").count(), 2);
  await p.evaluate(() => Object.defineProperty(navigator, "clipboard", {value: undefined}));
  await click(p, "Copy citations");
  const conflict = await p.getByLabel("Text to copy").inputValue();
  for (const fact of ["Possible conflict", "blue", "green"]) assert(conflict.includes(fact));
  if (!conflict.split("\n").every(line => line.startsWith("    "))) errors.push("Unquoted citation text");
  await click(p, "Close");
  const editor = p.locator("#panel");
  await click(p, "Compare pair");
  assert.equal(await editor.locator(".side").count(), 2);
  for (const color of ["blue", "green"]) assert.match(await editor.textContent(), new RegExp(color));
  await click(editor, "Keep both");
  const dismiss = p.waitForRequest("**/api/conflicts/dismiss");
  await click(editor, "Keep both");
  assert.match((await dismiss).postDataJSON().ask_token, /^[0-9a-f]{64}$/);
  await p.getByRole("heading", {name: "Cited memories"}).waitFor();
  assert.equal(await p.locator(".cite").count(), 2);
  await click(peer, "Close");
  for (const tab of [peer, p]) {
    await view(tab, "conflicts");
    await tab.getByLabel("Show conflicts").selectOption("kept");
    await click(tab, "Reopen pair");
  }
  await click(editor, "Reopen pair");
  await p.getByRole("heading", {name: "No kept pairs"}).waitFor();
  await click(peer.locator("#panel"), "Reopen pair");
  await peer.locator("#error").waitFor();
  assert.match(await peer.locator("#error").textContent(), /pair changed/);
  await click(peer, "Close");
  await view(p, "ask");
  await click(p, "What color is the ticket booth?");
  await p.getByRole("heading", {name: "Needs review"}).waitFor();
  await click(p, "New memory");
  await editor.locator("textarea").fill("The climbing group meets at 3 pm.");
  await editor.locator('[name="key"]').fill("meeting");
  await click(p, "Save memory");
  await p.locator("#error").waitFor();
  assert.match(await p.locator("#error").textContent(), /already in use/);
  await editor.locator('[name="key"]').fill("climbing");
  await click(p, "Save memory");
  await click(p, "Edit");
  await editor.locator("textarea").fill("The climbing group meets at 2 pm. ![map](https://example.org/map.png)");
  await click(p, "Save changes");
  await p.locator("#detail .large").filter({hasText: "2 pm"}).waitFor();
  await button(p, "Preview restore").waitFor();
  await click(p, "Close");
  await view(p, "ask");
  await p.locator("#q").fill("climbing");
  await p.locator("#q").press("Enter");
  await click(p, "Copy citations");
  const citation = await p.getByLabel("Text to copy").inputValue();
  assert.match(citation, /!\[map\]/);
  if (!citation.split("\n").every(line => line.startsWith("    "))) errors.push("Active Markdown in citation");
  await click(p, "Close");
  await p.locator(".memory-row").filter({hasText: "2 pm"}).click();
  await click(p, "Forget");
  let intercept;
  const stats = new Promise(resolve => { intercept = resolve; });
  await p.route("**/api/stats", intercept, {times: 1});
  await click(p, "Forget memory");
  const route = await stats;
  await editor.waitFor({state: "hidden"});
  if (await button(p, "Copy citations").isVisible()) errors.push("Old citation available after Forget");
  await route.continue();
  await p.getByRole("heading", {name: "No clear match"}).waitFor();
  await view(p, "review");
  await click(p, "Promote");
  await click(editor, "Promote");
  await p.getByRole("heading", {name: "Nothing to review"}).waitFor();
  await view(p, "conflicts");
  const booth = p.locator(".pair").filter({hasText: "green"}).filter({hasText: "blue"});
  await click(booth, "Not a conflict");
  await click(p, "Keep both");
  await editor.waitFor({state: "hidden"});

  for (const width of [1440, 1024, 768, 390, 320]) {
    await p.setViewportSize({width, height: 800});
    for (const name of ["resume", "ask", "browse", "recall", "timeline", "sessions", "review", "conflicts", "blocks", "graph"]) {
      await view(p, name);
      if (name === "resume" && width < 680) {
        await checkCitations(p, citation, "Review changes");
        assert.match(await p.locator("#detail").textContent(), /1\sunavailable/);
        assert.equal(await p.locator("#detail [data-open]").count(), 0);
        assert.doesNotMatch(await p.locator("#detail").textContent(), /climbing|example.org/);
        await click(p, "Close");
        await p.locator(".fold").click();
        await button(p, "Compare").waitFor();
      }
    }
  }
  await view(p, "conflicts");
  await p.getByLabel("Show conflicts").selectOption("kept");
  await click(booth, "Reopen pair");
  await click(editor, "Reopen pair");
  await p.getByRole("heading", {name: "No kept pairs"}).waitFor();
  await view(p, "ask");
  await click(p, "What color is the ticket booth?");
  await click(p, "Compare pair");
  const selected = await editor.locator(".side .content").last().textContent();
  assert(await editor.evaluate(dialog => dialog.scrollWidth <= dialog.clientWidth));
  await click(editor, "Keep second");
  assert.equal(await editor.locator("blockquote").first().textContent(), selected);
  const keep = p.waitForRequest("**/api/conflicts/keep");
  await click(editor, "Confirm choice");
  assert.match((await keep).postDataJSON().ask_token, /^[0-9a-f]{64}$/);
  await p.getByRole("heading", {name: "Cited memories"}).waitFor();
  assert.equal(await p.locator(".memory-row .content").textContent(), selected);

  await view(p, "browse");
  await p.locator("#q").fill("North Pier");
  await p.locator("#results .summary").filter({hasText: "Memories · 1"}).waitFor();
  await p.locator("#life").selectOption("all");
  await p.locator("#results .summary").filter({hasText: "Memories · 3"}).waitFor();
  await inspectMeeting(p);
  assert(await p.evaluate(() => {
    const el = document.querySelector("#panel");
    return el.scrollWidth <= el.clientWidth;
  }));
  await p.keyboard.press("Escape");
  await editor.waitFor({state: "hidden"});
  // Remove the only row on page two. The first page should be reachable without a refresh.
  await p.evaluate(async () => {
    for (let i = 0; i < 21; i++) {
      const response = await fetch("/api/memories", {method: "POST", headers: {
        "Content-Type": "application/json", Authorization: "Bearer " + sessionStorage.getItem("teresis_token"),
      }, body: JSON.stringify({scope: "project/atlas", key: "extra." + i, content: "Paging example " + i})});
      if (!response.ok) throw new Error("Could not set up paging example");
    }
  });
  await p.locator("#q").fill("Paging example");
  await click(p, "Next");
  await p.locator(".paging").filter({hasText: "21–21 of 21"}).waitFor();
  await p.locator(".memory-row").click();
  await click(p, "Forget");
  await click(p, "Forget memory");
  await p.locator("#results .summary").filter({hasText: "Memories · 20"}).waitFor();
  assert.equal(await p.locator(".memory-row").count(), 20);

  await checkMergedHistory(p);
  await checkBlocks(p, peer);
  await view(p, "resume");
  await p.locator("#scope").selectOption("project/atlas");
  await ready(p);
  assert.equal(await button(p, "New goal").isVisible(), false);
  await p.getByText("Optional workflows", {exact: true}).click();
  await click(p, "New goal");
  await p.getByLabel("What should stay true?").fill("Keep guide captions readable");
  await p.getByLabel("Learn locally").check();
  await click(p, "Create goal");
  await click(p, "Progress & review");
  await click(p, "Pause");
  await p.locator(".review .badge").filter({hasText: "paused"}).waitFor();
  await click(p, "Progress & review");
  await click(p, "Resume goal");
  await p.locator(".review .badge").filter({hasText: "active"}).waitFor();
  // The demo has no external preview runner. Exercise a measured task in the
  // actual panel, including its long digest at a narrow viewport.
  await p.route("**/api/goals?*", async route => {
    const response = await route.fetch();
    const data = await response.json();
    data.goal.tasks = [{id: "guide-b", title: "Guide B", owner: "writer", status: "planned",
      reported: {done: "Rewrote guide B"}, finding: "Guide B · widest caption 396 px at 360 px (36 px over)",
      suggestion: "Fix the overflow and recheck the updated draft at 360 px.",
      evidence: {release: "web", check: "captions", width: 360, observed_at: 1800000000,
        digest: "a".repeat(64), receipt: "b".repeat(32)}}];
    await route.fulfill({response, json: data});
  }, {times: 1});
  await click(p, "Progress & review");
  await p.getByText(/36 px over/).waitFor();
  const viewport = p.viewportSize();
  await p.setViewportSize({width: 360, height: 800});
  await p.getByText("Check receipt", {exact: true}).click();
  await p.getByText("a".repeat(64)).waitFor();
  assert(await p.locator("#detail").evaluate(el => el.scrollWidth <= el.clientWidth), "Check receipt overflow");
  await p.setViewportSize(viewport);
  await click(p, "Compare examples");
  await p.getByLabel("First option").fill("A single reading column");
  await click(p, "Cancel");

  // Older stores can contain scopes with spaces. Keep their records reachable in Browse.
  await p.evaluate(async () => {
    const response = await fetch("/api/memories", {method: "POST", headers: {
      "Content-Type": "application/json", Authorization: "Bearer " + sessionStorage.getItem("teresis_token"),
    }, body: JSON.stringify({scope: "project/Field Guide", content: "The field guide is on the shelf."})});
    if (!response.ok) throw new Error("Could not create a legacy scope");
  });
  await click(p, "Refresh");
  await p.locator('#scope option[value="project/Field Guide"]').waitFor({state: "attached"});
  await view(p, "resume");
  await p.locator("#scope").selectOption("project/Field Guide");
  await ready(p);
  await click(p, "Browse this scope");
  await p.locator(".memory-row").filter({hasText: "on the shelf"}).waitFor();
  assert.equal(await p.locator("#scope").inputValue(), "project/Field Guide");
  assert.deepEqual(errors, []);
}

try {
  const lines = createInterface({input: server.stdout});
  const [line] = await Promise.race([once(lines, "line"), stopped]);
  const url = String(line).match(/http:\/\/127\.0\.0\.1:\d+\//)?.[0];
  assert(url, `Studio did not start (${line})`);
  browser = await chromium.launch({executablePath: process.env.CHROMIUM});
  await exercise(url);
  assert(!(await readdir(dir)).some(f => f.startsWith("untouched.db")));
  console.log("Studio OK · 2 sessions, 10 views, 5 widths, keyboard navigation, retry, restores, checkpoints, citations, conflict resolution, merged histories, concurrent block edits, search and review");
} finally {
  if (browser) await browser.close();
  server.kill("SIGINT");
  await stopped;
  await rm(dir, {recursive: true, force: true});
}
