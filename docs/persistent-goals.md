# Keep work moving when you switch agents

Use a goal for a responsibility that survives a finished task. A guide can pass its preview on Monday and regress on Friday. Teresis keeps the approved brief, assignments, reported progress and dated checks in one local project. The next authorized agent can see what changed and what needs checking. **Resume reads. Taking over requires a separate action.**

## Try the whole sequence offline

From this checkout, run the [example](../examples/persistent_goals.py).

```sh
PYTHONPATH=src python3 examples/persistent_goals.py
```

It uses a temporary database, two guide tasks, the Hermes provider and a named MCP server. A worker disappears after claiming a preview. A second host recovers the check after its lease expires. Delivering the same event twice produces one issue on the original task. When the owner transfers guide B, the new agent sees the following first.

> Guide B · widest caption 396 px at 360 px (36 px over). Fix the overflow and recheck the updated draft at 360 px.

The next line cites the release, a SHA-256 prefix and the receipt ID. The previous writer's report and the owner's approved layout choice stay distinct from that measurement. Changing B to print withdraws the preview. Guide A remains eligible. Pausing three days produces one catch-up. No model, cloud account or external service is involved. [The restart test](../tests/test_goal_runner.py) also kills a real child process.

In **Studio → Resume**, select an exact project. For your first goal, open **Optional workflows → New goal** below your pinned and recent memories. Once a goal exists, its controls appear there directly. Choose **Progress & review** to link an offer, save progress, transfer a task or change its brief. **Change brief** stops that task, withdraws linked checks and asks for a fresh offer. **Edit goal** changes the whole responsibility. A new outcome or measure starts a new revision. Pausing stops new work and delivery. Reopening a closed goal starts a new revision.

MCP and initialized Hermes sessions advertise `memory_goal` to a named client when it can read an active or paused goal. If your host caches tools, refresh its tool list or reconnect after creating the first goal. Each call still checks the client's access.

## Run the switch from a terminal

These commands use the checkout, a new temporary store and three local client names. Keep the same shell for this section. For your real project, use your existing database and grant only the access each client needs.

```sh
export PYTHONPATH="$PWD/src"
export TERESIS_DB="$(mktemp -d)/atlas.db"
teresis() { python3 -m teresis "$@"; }
read_id() { python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])'; }
scope=project/atlas
for client in editor writer reviewer
do
  teresis clients grant "$client" "$scope" --write
done
goal=$(teresis goal create -s "$scope" --learning --interval 3600 \
  --outcome "Keep public guides readable on phones" --metric "Zero clipped captions" --json | read_id)
task=$(teresis remember "Check captions in the second guide" --key guide.b -s "$scope" --json | read_id)
teresis handoff offer_review "$task" --client editor -s "$scope"
teresis goal link "$goal" -s "$scope" --task "$task" --revision 1 --family "public guide"
teresis handoff accept "$task" --client writer -s "$scope"
teresis goal progress "$goal" -s "$scope" --client writer --task "$task" --version 1 \
  --event-id draft-1 --done "Rewrote the caption" --next-check "Check the 360px preview"
teresis resume -s "$scope" --client reviewer
teresis goal transfer "$goal" -s "$scope" --task "$task" --version 2 --to reviewer
teresis resume -s "$scope" --client reviewer
teresis goal steer "$goal" -s "$scope" --task "$task" --version 3 --brief "Use the print edition"
teresis goal history "$goal" -s "$scope" --json
```

Use a distinct memory key for each task. Similar unkeyed text can be deduplicated. The offer stays immutable. Its offering client reviews the draft. A worker can explicitly `release` the task. A transfer invalidates the old worker's right to submit. A worker who regains the same task must send the current `task_version` with the submission. In the CLI, use `--task-version`.

- `goal show ID --task TASK -s SCOPE --json` reads an individual task, including one beyond the first page. Use its **task version** for progress, release, transfer and changes of brief. Use the **goal version** for edit, manifest, pause, activate, close or delete. Use the goal **revision** to bind a new offer to a reviewed outcome.
- On a version conflict, read the current record and reconcile the reports. Repeat the same event ID only with the same payload. Omitting a progress field keeps it. Send JSON null to clear a field. A nonempty `waiting` question suppresses the next check until cleared.
- `goal history` returns a per-goal cursor. Pass it back with `--cursor`. Check `reset` before continuing. Named clients receive event headers. The owner can inspect details. The current owner, eligibility and grants are checked again when acting.
- `goal close` preserves history. `goal delete` removes local goal records and invalidates old linked offers. It leaves the underlying project memories. Use the existing memory controls to remove those.

## Connect the hosts

Give both clients the same exact project grant and database. Set `db_path`, `scope` and `client` on a named Hermes profile. With an exact primary project scope, `continue`, `resume` or `pick up where we left off` can find the one live goal task already assigned to that client. Extra readable scopes do not participate. Multiple assignments produce a choice of up to four tasks. To inspect one, call `memory_goal` with `operation: "show"`, its goal `id` and `task`. A launcher can also pin `goal_id` and `goal_task`. The linked family supplies approved examples unless the launcher specifies `goal_family`.

`memory_why` checks the current assignment, grants, check receipt and lesson sources again. A changed delivery makes the old explanation unavailable. A zero prefetch budget or zero result count disables this shortcut.

Start a second client with `teresis serve --client reviewer --scope project/atlas`. Its host calls `memory_resume`. A suggested action on a linked task can include approved guidance for its owner-selected family. `memory_goal` provides list, show, history, progress, release, context and evaluate. Pass the current `task` to context and evaluate for task-specific checks. `memory_handoff` handles accept and submit. An unrelated unnamed MCP session receives no goal state. Local Studio and the owner CLI have management authority. A local process with direct database access is inside the owner's trust boundary.

## Checks, recovery and spending

Use `teresis goal tick -s project/atlas` for one pass or `teresis goal watch -s project/atlas --inbox /path/to/preview.json` for a foreground poll every five seconds. A scheduler can invoke tick with the same inbox. There is no installed daemon. A host must be running for new notifications to be read. Interrupt watch to stop it. It starts no agent sessions. Jobs due while offline wait in SQLite. A missed interval coalesces into one review.

The owner registers each release with `goal manifest ID -s SCOPE --input manifest.json`. Use a new release ID whenever the eligible artifacts change. Each item identifies a subject, a lowercase SHA-256 of the exact bytes, a check ID and an optional width. A check ID can carry its version. To have results follow an open task, put its linked handoff ID in the optional `task` field. An invalid assignment rejects the entire manifest. Replace the sample ID and digest below with the real values.

```json
{
  "version": 1,
  "release": "web-4",
  "complete": true,
  "items": [{
    "task": "7f5a2168ce9d3b04",
    "subject": "Guide B",
    "digest": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "check": "captions",
    "width": 360
  }]
}
```

An owner-selected runner supplies a JSON array with at most 100 entries and 1 MiB. Write the file atomically. Each entry repeats the subject, digest, check and width, and supplies `id` (goal ID), `release`, `origin`, `event_id` and `observed_at` (Unix seconds). The manifest controls assignment. Supply `result` as `pass` or `fail` for an external observation. The registered local `captions` check instead takes `widths`, a list of measured caption widths. Teresis compares the widest value with the viewport. Your preview host has to measure the layout. A text summary cannot stand in for a check. Teresis trusts the owner's choice of inbox and runner, and verifies the declared identifiers against the manifest. It cannot prove that a remote runner measured the real artifact.

### How the next agent picks up the work

- For a worker, a failed check takes priority over pending checks, then passes. Within each group the most recent observation wins. `repair` and `check` are suggested actions on the draft. Existing handoff operations and approval rights stay the same. Reading a receipt never submits or approves anything.
- A newer reported plan can prompt another check. It cannot change a failed result. A transfer or a status-only update leaves a superseded reminder hidden. A waiting question takes precedence over work.
- A transition from pass to fail or fail to pass cites the previous receipt. Comparisons across consecutive releases require the same goal revision, task, subject, check and width. A matching submission can be reviewed against its check. Different submitted bytes require fresh evidence. Unsaved files outside Teresis remain unknown.
- Inspect the full checked digest and timestamp with `goal show ID --task TASK -s SCOPE --json` or open **Check receipt** in Studio. The handoff list omits artifact text and hashes. The named goal view includes the registered digest for the selected check.
- An existing task attached in the manifest stays open when a check passes. If the task has already finished, a later regression opens an unassigned follow-up. An offer explicitly linked to resolve a follow-up stops when the issue resolves. Changing the brief withdraws only the affected checks, even on a page with several tested widths.

Retries must preserve the origin and execution ID across hosts. A conflicting event fails. The worker continues with earlier committed jobs if an inbox is malformed. Each distinct failure opens work, a repeated failure updates the same open occurrence, and a later pass can resolve it. Link an open offer with `goal link … --followup ID`. Only an owner can authorize a task. Later contradictory checks withdraw dependent guidance.

`goal metrics ID -s SCOPE --json` reports per-release counts and verdicts. Set `observe_until` to a future epoch time for a provisional window. Missing checks become missed when it closes. `complete: false` withholds the verdict. Supply an `exclusions` object mapping excluded subjects to reasons. Changed coverage is flagged. `--as-of SECONDS` reconstructs what had arrived then, and `--revision N` inspects an older series. A changed brief can make prior mobile evidence historical. Original receipts retain their timestamps.

Paid work defaults to zero. The built-in poller handles only free jobs. A trusted adapter can explicitly call `goal_runner.claim(project, allow_paid=True)` on a scheduled job with a declared `max_cost` and a goal with `daily_cap`. Use integer minor units of one billing currency per goal. The limit resets at local midnight in the configured IANA `timezone`, UTC by default. Reserve before dispatch. Call `finish(project, ticket, cost=actual)` within 60 seconds, with an explicit amount for paid work. A lost paid claim keeps the reservation as unknown. Check the upstream receipt before using `goal reconcile ID --job JOB --cost AMOUNT -s SCOPE`. Check `goal queue` for unknown and failed jobs. External model sessions and independently submitted trial results have their own host billing. Teresis cannot stop an external action already underway.

## Learn from the work you approve

Enable `--learning` on the goal. `goal settings -s SCOPE` inspects the project switches. Use `--no-capture` to stop new training observations, `--no-compute` to pause background proposals or `--no-delivery` to stop serving approved guidance. Restore with `--capture`, `--compute` or `--delivery`. A host can exclude a receipt with `"capture": false`. Existing goal progress remains usable independently. Pausing a goal stops all automatic delivery for it.

**#3 · Choices.** Use **Compare examples** in Studio. Supply two alternatives, one named attribute, a task family, the root task ID and a current source memory in the exact project. Mark both, neither or only here when appropriate. A conflicting pair prompts at most one dismissible question at a time. The learner requires agreement across at least two independent tasks and source IDs. It fits a regularized pairwise score and checks each withheld choice, retaining up to eight direct supporting examples. Its uncertainty estimate is local to that contrast. A declared exception is an owner instruction. Silence is never a vote.

`goal choice` also accepts `--input` for a user-selected PNG or JPEG. Supply base64 `image`, `retain_local: true` and optionally a descriptive `example`, `region` and `extractor`. The private copy is limited to 2 MiB. Raw pixels stay out of prompts, Dream, ordinary exports and sync. This release uses owner-provided visual descriptions. It does not run an image model.

**#4 · Procedures.** To learn from measured previews, add the same `learn` object on both release items, with a current project `source` memory ID, `family`, `when` and optional `exception`. When a failed measurement is followed by a passing measurement on changed bytes, the worker can propose a check. It replays the two widths and checks the condition, missing evidence and exceptions. The proposal makes no claim about which edit fixed the page. For other procedures, `goal attempt` accepts `failed` and `passed` receipt event IDs from history, `when`, a list of observed steps in `how`, optional `exception`, and `source`, `family`, `task` and `event_id`. A human reviews the steps. An agent gets steps only after `evaluate` matches the condition and rules out any exception.

Use `goal learn` or tick to process new observations. `teresis dream` shows pending proposals to the local owner without modifying the database. `goal review` shows the tested text, references, information about the worker and published formats. Approve or reject a `--proposal`. Withdraw it with `revoke`. Remove an observation with `exclude --sample ID`. Excluding or hard-deleting a source removes dependent proposals and presentation policies. A full SQLite backup includes retained image bytes and local history. Managed backups pause active goals and return active lessons and policies to review in the copy. Direct copies and older backups have separate lifetimes.

**#7 · Model-specific context.** Compare standard, compact, example and contrast output with `goal preview ID -s SCOPE --family "public guide" --budget 300`. The default works without a model identity. For a local experiment, a trusted adapter supplies `goal_model` as a pinned `model@revision` and `goal_host` as a versioned capabilities identifier. MCP uses `--goal-model` and `--goal-host`. Changing the version, budget, family or evidence falls back to standard.

1. Select a candidate on separate development tasks. Use `goal freeze ID -s SCOPE --input trial.json` with `family`, `model`, `host`, `budget`, `variant`, sorted approved `proposals`, a `development` array of task IDs, and a `tasks` array of fresh confirmation IDs. Save the returned policy ID and two exact rendered prompts. The two formats must include the same approved records.
2. Run the two arms in your own isolated host, with the same evidence cutoff and scoring rule. `goal compare ID -s SCOPE --policy POLICY --input results.json` accepts a `cases` array. Each case needs `task`, boolean `baseline` and `candidate` first-action verdicts, and integer `violations`. Score timeouts as failures. Include every frozen task. These are owner-supplied judgments. The adapter must establish independence, capability identity and actual spend.
3. Publication requires at least 30 fresh paired tasks, zero invariant violations and a positive lower bound on the paired 95% bootstrap interval for improvement. The owner still has to `publish --policy POLICY`. Use `revert --policy POLICY` for the default. Used task hashes stay retired even after excluding a source. A changed model needs its own trial.

The [measurement report](research/agent-learning/performance.md) covers retrieval and local delivery. Real cross-model first-action quality and cost reductions remain unproven. The [design](superpowers/specs/2026-12-14-agent-learning-design.md) calls for a separate 100-switch study before general release. The [provider field guide](research/agent-learning/README.md) explains the design choices and remaining experiments.
