# Persistent goals across agents

**Approved design · 14 December 2026**

The [operator guide](../../persistent-goals.md) describes the implemented interfaces and limits. The [performance report](../../research/agent-learning/performance.md) separates measurements from the targets in this design.

A person should be able to change agents, close their laptop for the weekend and return to work that still has a clear owner, purpose and next step. The proposed unit of memory is a continuing responsibility in a project. Tasks finish. The responsibility, the evidence of progress and the person's corrections stay available to the next authorized agent.

This revises the earlier task-centered proposal around LangChain's [Building Persistent Agents](https://www.langchain.com/blog/building-persistent-agents) and [Goal Engineering](https://www.langchain.com/blog/goal-engineering). The [field notes](../../research/agent-learning/persistence.md) distinguish the ideas we took from the articles from decisions specific to Teresis. The implementation, interfaces and thresholds below are proposals.

## The experience

The Atlas maintainer sets one goal. **Keep every public guide readable on a phone after each release.** They want zero clipped captions and fewer repeated layout corrections. They select the affected guides and the existing preview check. They leave publication manual.

1. **Monday, in Hermes.** A preview catches a clipped caption in guide A. The editor accepts a revision with a single reading column. The check passes on that revision. Guide B still awaits its preview. The agent stops. The goal remains active.
2. **Tuesday, without a chat.** A trusted runner reports another failure on guide B. Teresis connects it to the right revision and marks work ready. A host configured to watch that goal can wake a worker. With no host running, the event waits locally. Retrying the same notification creates no second task.
3. **Tuesday, in another agent.** The user types `continue`. The client shows one useful sentence. “Guide A passed. Guide B has a clipped caption at 360 px. The next check is its mobile preview.” The new agent can inspect the cited failure, the agreed layout and the dashboard exception. If the worker is already handling B, the user can watch or request a transfer. Two agents must never silently claim the same work.
4. **While that worker is busy.** The editor changes B to print in Studio. That correction takes priority. The next read withdraws mobile guidance for B. The old worker's late result stays attached to its original revision and cannot mark the print job done. The goal still applies to A and future web guides.
5. **Friday.** A regression report arrives for A. A passed preview and a later failure can both be true. The owner sees the change, the affected lesson and the proposed follow-up. One correction can cover the next five relevant guides after review. It leaves dashboards and print work alone.

The proposal keeps the selected approach. Learn asynchronously from comparable work, verify changes on past tasks and serve a small amount of context suited to the receiving model. The new test is whether the goal makes progress through interruptions, delayed outcomes and a change of agent without repeated instructions.

## What persists and who acts

| Component | Responsibility |
| --- | --- |
| Owner | Chooses a project, outcome, scope of work, completion or review criterion, allowed wake events, review cadence, cost ceiling and stop conditions. Can steer, pause or end the goal from the local owner interface. |
| Teresis | Persists goal revisions, linked tasks, attempts, pending decisions, future checks, evidence and outcomes. Determines which work is due and which evidence is still valid. Provides the same authorized view to different clients. |
| Host runtime | Supplies verified identity, observations and capabilities. Starts or stops an agent, schedules wake-ups, executes checks and enforces action permissions. A host may delegate work while it remains available to the user. |
| Learning worker | Groups related attempts, learns from choices and outcomes, runs bounded evaluations and proposes changes for owner review. It cannot take ownership of live project work. |

**Proposed boundary.** Teresis is the local persistent state and learning layer for different agent runtimes. The first release includes a local due-work queue and an adapter for a running host. It starts no unattended external agents by default. A plain MCP client can pull the same state on demand. A compatible host can subscribe or poll, arrange future wakes and acknowledge progress. No dependency on LangSmith, a cloud service or a permanently running Teresis server.

**Proposed first host.** Ship an opt-in local runner with a single-pass mode for a scheduler and a foreground mode that waits for due work. While running, it consumes receipts from an owner-configured local source, reconciles work, executes only registered offline checks on approved inputs, and writes a pending decision or result. It handles cancellation, restart and reconciliation. Demonstrate a real process restart during a check using a deterministic preview fixture. Hermes and a named MCP client can inspect and take up the resulting work. Starting a model session automatically requires a separate, explicitly enabled runtime integration.

## Goal lifecycle

One goal has a stable ID, exact project scope, owner, current revision, outcome, measure, evidence source, intended audience, allowed work, escalation rule, review date and status. An owner may start with a qualitative rubric and human reviews. Numerical claims require a named measure and denominator. Every run can link to a goal and one current handoff task. The same goal can have several open tasks. Ordinary projects without goals keep their current behavior.

- **Active.** A new relevant observation, an owner request or a due check can make work ready. Completing one task updates the goal's evidence and leaves recurring responsibilities active.
- **Waiting.** A task awaiting input or approval stores the question, responsible reviewer and wake condition. The host releases compute. Other tasks can proceed. If nothing is actionable, show what is pending and when it will be checked again.
- **Paused.** Owner pause disables new wakes, claims and publication for this goal. Outstanding workers receive a stop request where supported. Store arriving outcomes as historical observations. On resume, reconcile against current evidence once and coalesce missed checks.
- **Closed.** An owner ends the responsibility. Cancel future checks and reject new claims. Keep authorized history and distinct, explicitly approved project preferences. Stop automatic delivery of goal-only lessons. Reopening requires an explicit owner decision and a new revision.

Waiting belongs to individual tasks. A goal displays **Waiting** when all open work is waiting and no check is due. The only stored goal states are active, paused and closed. Changing scope or success criteria creates a new revision. Reassess affected tasks and start a new measurement series. A correction limited to one edition revises that task's brief without silently changing the entire goal.

**Proposed rule for new work.** A newly eligible artifact or a regression without an open task creates one pending follow-up for that goal revision, subject, artifact revision and unmet criterion. Additional failing checks update it. A passing check can resolve it before acceptance. A repeat failure after resolution creates a new occurrence. If an open task already covers it, attach the evidence there. Preserve completed offers and link subsequent work to them. The owner confirms the proposed criterion and chooses a named offering client before a follow-up becomes a review offer. That client reviews the resulting draft. No worker can automatically create its own approval authority.

### What should wake the agent?

Accept a signed-in owner's request, a configured host event such as a completed preview, a review decision or a due time. An agent can suggest a follow-up with a reason, deadline and stop condition. Only the owner or a host acting within an explicit owner policy can schedule it. Store times in UTC with the owner's time zone for display and recurrence. Missed periodic checks collapse into one catch-up. Use an indexed due-time lookup. An idle project incurs no inference.

Persist a stable event ID, goal revision, task ID when known and the relevant source or artifact revision. Write the event, any state transition and a due-work row together. Deduplicate both retries and reports of the same upstream occurrence through different surfaces. A host receives an opaque claim with an expiry and increasing generation. Recheck authority, revision, generation and completion before accepting a result. Retries reuse the operation ID. Acknowledgment consumes that item once. Separate background learning jobs from urgent owner corrections.

A host can lose its connection after acting. Mark an unconfirmed external action **outcome unknown** and require reconciliation before retry. Neither a lease nor a stored message can guarantee exactly-once effects in another system. Unless the host knows how to reconcile safely, block automatic repetition and show the owner what is unknown.

**Proposed limits.** Default to zero paid background usage. An owner may set a daily cap per goal in one billing currency, reset at midnight in the goal's configured time zone. Include every paid call dispatched by the goal, including retries, model proposals and evaluation. Reserve an upper bound atomically before dispatch across concurrent workers, settle against reported usage and keep unknown charges reserved until reconciled. Defer work that lacks a reliable bound or would exceed the cap. Track each local job's run time, retries and concurrency separately. A person's independently started model session falls under its host's spending policy. Show that distinction alongside the estimate.

### Switching and steering

The first screen on any authorized surface answers four questions. What outcome are we pursuing? What changed since I was here? What is blocked or already in progress? What can I do now? Show the newest supported action and expandable citations, with an option to see other active tasks. Full histories and large artifacts open on demand after a fresh access check.

**Resume** observes. **Take over** is an explicit operation. A receiving worker needs an eligible task and the existing permission to accept it. For an already accepted task, require release by the current worker or an explicit owner reassignment. Invalidate the old claim and preserve its attempts and attribution. A timeout on a wake claim alone never transfers ownership of an accepted handoff. An old writer can report a historical outcome but cannot complete current work. A superseded draft requires fresh approval.

The host reports a cursor for its last seen change in this scope. Supply bounded visible changes and a new opaque cursor, or a fresh snapshot if history was compacted or grants changed. Never assume two clients have seen the same changes. Studio can group similar decisions for batch review. A terminal can show one current next step. Both write against the same expected revision. On a conflict present the current record and retain the person's unsaved edit for review.

**Proposed first scope.** Support one local owner with multiple named clients. Bind each run to the originating client, configured user if available, host, model revision if known and project. A shared surface can receive only content authorized for all participants. Without trustworthy participant and project authorization return no protected data. Multi-owner federation and a general-purpose agent execution service are outside this release.

## Alternatives for learning

| Option | Benefit | Cost and decision |
| --- | --- | --- |
| Background learning and verified context | Test several explanations, retry without delaying a turn, ship a compact result | Selected. Requires invalidation, reproducible evaluation and a worker that can stop safely. |
| Reason over raw examples on every request | Handles new combinations immediately | Variable delay, repeated costs and hard to reproduce decisions. Reserve for explicit exploration. |
| Handwritten profiles and checklists | Clear, inspectable and immediately useful | High upkeep. Keep as an override and baseline for evaluating what learning adds. |

## What already works

The [session learner](../../../src/teresis/learn.py) can propose corrections from qualifying Hermes messages. [Structured lessons](../../structured-lessons.md) have conditions, checks and exceptions. [Feedback](../../outcome-strength.md) records distinct trusted reporters and a scoped negative signal. The latter currently has no effect on ranking. [Project resume](../../../src/teresis/project.py) lists active work and checks declared decision support. [Hermes prefetch](../../../src/teresis/evidence.py) and [MCP context](../../../src/teresis/store.py) have different selection and formatting rules.

Reuse those paths. An extension must keep client grants, profile privacy, citations, support checks, expiry and hard deletion effective. Existing users can leave learning off. No required model download, cloud call or new runtime dependency. A user can opt into a local model for offline proposals. A separate, explicit opt-in is needed for any remote evaluation, with a preview of data and a cost limit. Do not send images or work histories by default.

Out of scope are training foundation model weights, reconstructing private reasoning, autonomously executing remembered commands, inferring consent from tool access and changing repository files as a side effect of recall.

## The system

### Inputs and ownership

One project owns a learning record. Use a stable project ID explicitly bound by the owner to a checkout. A worktree may have its own narrower context. Never infer project identity from a matching path fragment. Hermes and a named MCP client must be granted the same project for a shared handoff. Personal preferences can be used in that project only when the owner has explicitly shared them. An agent name in a message cannot select access rights or a model profile.

**Proposed sharing rule.** Use the existing exact project scope as the ID within one owner's database. Only the local owner can authorize learning and approve versions. A named client needs read access to every supporting source for a derived record, including counterexamples and any asset used to derive the claim. Enforce this for selection, policy inputs, citations and explanations. Approval alone never widens a grant. If a private Hermes choice should become project guidance, the owner can author a standalone project preference in their own words. It has its own project citation and lifetime. Never copy private examples, links or parameters into that declaration. In the first demonstration all shared evidence originates in the project.

| Record | Minimum content | Owner |
| --- | --- | --- |
| Goal and task | Outcome, criteria, recurrence, scope, owner, revision, task links, pending input and current status | Owner and authorized task client |
| Wake and claim | Cause, due time, operation ID, goal and task revisions, claim generation, host, expiry and acknowledgment | Local queue and host adapter |
| Observation | Event ID, scope, task and attempt, observed time, actor class, exact source IDs and revisions, outcome and evidence kind | Trusted host adapter or owner |
| Choice | Alternatives, selected attribute or unknown, context, scope, rejected alternative and optional rationale | Owner, with imported guesses awaiting review |
| Attempt | Goal, preconditions, ordered steps, environment fingerprint, result, independent check, related failed attempts | Host adapter |
| Proposal | Version, source references, conditions, exception, examples, evidence for and against, superseded version | Background learner |
| Trial | Frozen case, available evidence cutoff, model and host versions, context variant, check results, cost and failure reason | Isolated evaluator |
| Delivery policy | Project, goal revision, task family, model revision, host capabilities, budget class, template and selection parameters, approval and evaluation references | Local publisher |

Add local tables for goals, work events, wake requests, observations, dependency links, jobs, proposals, trials and active policy versions. Keep source text in existing scoped memory where possible. Save typed references and short approved descriptions. Keep proposals in owner-only review storage until approval. Ordinary tool recall can expose some existing candidates, so a review flag alone is insufficient. Do not copy whole transcripts into the learning tables. User-selected visual assets live in an opt-in private project store indexed by digest. Exclude them from default sync, diagnostics and exports. Explain asset retention before import. Keep original user files untouched.

Suggested module boundaries are `learning/events` for validated input, `learning/taste` and `learning/procedures` for proposals, `learning/replay` for evaluation, `learning/policies` for publishing and `learning/select` for live lookup. Keep transport-specific code in existing Hermes, MCP and Studio adapters. The local worker is the only background writer of learned content. A host can report work independently. The owner can pause, drain, inspect or clear the queue.

### Capture and switching

1. The host explicitly opts a project into capture. At a turn or task boundary, record the goal, last completed action, failed attempts, pending check, referenced files or revisions and open questions. Keep a compact active task record in project memory with a revision guard. Update it incrementally so a crash loses at most unreported work.
2. Record a correction, choice or tool result in a short transaction. Deduplicate retries using scope, trusted host and event ID. Include the job in that transaction. A crash before commit leaves neither row. Retries with different contents for the same ID fail visibly.
3. A new agent uses the existing project resume path. A compatible start hook may request it automatically. A plain MCP host calls `memory_resume` explicitly. Recheck source revisions, project membership and current worktree evidence. State missing observations as unknown. An older test result cannot certify a changed file.
4. If a required premise changed, show what needs inspection and omit the obsolete action. If work is still supported, include the last verified step, one relevant failed approach and the next check. Preserve explicit task offers and their acceptance rules. Reading a report never claims a task.
5. Learning can lag. The current handoff always uses the latest allowed project records. A pending job cannot hold up a switch.

**Proposed first integration.** Bind a Hermes session to an existing [handoff task](../../../src/teresis/handoff.py) chosen by the owner or passed by a trusted launcher. Store progress separately against the task ID and current task digest. Updating progress must leave the offer's content unchanged. Validate both the task digest and previous progress revision on update. On conflict show both reports and require reconciliation. Keep private project checkpoints for change tracking.

For an ordinary Hermes installation, provide an explicit **Save progress** action in the owner interface. It accepts a short report even without a test runner. Show reported steps as such. Automatic verified progress requires a host adapter that supplies the task binding, observed revision or artifact digest, registered check ID and result. An imported transcript, agent message or turn hook alone cannot assert success. If the receiving host cannot inspect the current artifact, show the last reported revision and ask it to check the current one before proceeding. Ordinary MCP requires a tool call. The single-word switch assumes a compatible host.

### 3. Learn taste from contrasts

Group reviews by the recurring responsibility. A person can compare title treatments across several guide drafts and say “Only for public guides” once. Preview every affected project record and allow excluding individual drafts. One batch judgment counts as one decision. An example in another project needs an independent grant and approval.

Start with explicit pairwise choices, edits and owner-labeled examples. Offer comparison by attribute, such as typography, density, motion, phrasing or error handling. Preserve disagreement and the options **both**, **neither** and **only here**. A merge, an unchanged draft or silence supplies weak evidence at most. An assistant's repeated claim supplies no human votes.

First learn sparse preferences over named attributes, with separate estimates for personal, project and task contexts. Count distinct tasks rather than messages. Fit a regularized pairwise model on observed differences, keep uncertainty and compare with the simpler majority rule. With only a few observations prefer a named example. Require opposing cases before claiming an exception. If two explanations fit equally well, select a pair that changes one attribute and best separates them. Ask during review only when the answer would affect a future choice. Cap requests and honor dismissal.

Optional visual analysis derives candidate attributes from a selected image or design token diff. Persist extractor version, region chosen by the user and confidence. A crop or caption is a separate approved example. For text-only agents supply an attributed description. For image-capable hosts pass a reference only when both sides allow that asset. Reject a design that infers the user's entire taste from one selected screen.

**Acceptance case.** Train on public guides and dense dashboards. Hold back a new guide, a dashboard and a deliberately ambiguous page. Test whether the incoming agent selects the preferred layout, preserves the exception and abstains when the deciding attribute is missing. Swap color and typography between examples to expose accidental correlations.

### 4. Learn procedures from finished work

A new goal starts with owner-selected material such as a style guide and a check registry. Preserve owner feedback, externally observed outcomes and facts discovered during work as distinct kinds of evidence. Group attempts by goal, prerequisites and verified outcome. Compare the successful run with the closest failed run. Extract the smallest supported procedure, the conditions that make it applicable, a check, failed alternatives and the condition under which those alternatives deserve another try. Keep alternate explanations when several things changed together.

Use test results bound to the exact artifact, subsequent reversals, explicit user decisions and durable corrections as distinct signals. A passing build cannot validate visual taste. A thumbs-up cannot prove a numerical improvement. A changed dependency can invalidate a failed attempt. Require independent evidence for each kind of claim.

Emit an existing accountable lesson plus typed dependency links. Keep procedure bodies behind the existing applicability check. The background worker may propose checks from an approved registry. The evaluator only runs registered, bounded, offline checks on disposable inputs. Historical tool strings are data. Keep external writes and messages disabled.

**Acceptance case.** A ranking change improves LoCoMo and regresses on LongMemEval. A second candidate improves the former and holds the latter steady. Teach the need for an independent holdout. On an unseen search change, check that a new agent evaluates both criteria. Include a copy-only edit on which the expensive benchmark would be inappropriate.

### 7. Choose context for the receiving model

The host supplies a trusted model revision and capabilities independently from client identity. With no reliable model ID, use the existing baseline. Store portable meaning separately from presentation. A preference has the same scope and exception on every model.

**Proposed offline behavior.** With no inference configured, structured choices, paired outcomes and registered local checks still produce proposals. Replay their applicability on prior examples and at least one contrasting case. Reject a contradiction or unsafe disclosure. If evidence is missing, keep the proposal in review. After those checks and owner approval, an eligible preference or lesson can appear through the standard renderer on any allowed client. This verifies the record's conditions. A claim that a particular model does better requires a separate agent trial.

Build a short view of the goal, current task, changed premises, pending decisions and the next supported action first. Expand a past example or artifact only on demand with fresh access checks. Evaluate a small menu of variants. Start with unchanged context, a concise rule with an exception, one worked example, and a contrasting pair with a verification check. Vary order and budget separately. Reuse identical examples across candidates to isolate formatting effects. Score the agent's resulting work. Cached tokens, latency and completion cost break ties only after quality passes. Keep the simplest variant when the evidence is inconclusive.

Publish an immutable policy per exact model revision, host capabilities, goal revision, task family, project and budget class. It stores template choices and references, never a permanently rendered prompt. If the model changes, revert to baseline until retested. Expose **Why this context?**, **Try the default**, **Stop using this example** and **Compare results** through existing review and explanation controls.

**Proposed activation rule.** Require a versioned host adapter, fixed model revision, capability fingerprint and stable template version from trusted configuration. A moving model alias falls back to the default. Use separate local development cases to select one candidate for that exact configuration. Require at least 30 fresh independent tasks in that project and configuration for paired confirmation against the standard renderer using the same approved records. Require a positive lower bound on a paired 95% interval for first-action gain, zero invariant failures, owner approval and compliance with the configured cost ceiling. Thirty is a floor. An inconclusive result leaves the default active. Freeze one comparison per batch and retire those cases from confirmation. The larger product study below uses separate projects and measures the complete system. It cannot authorize a particular owner's policy.

At request time read grants and active evidence in the same snapshot. Resolve explicit instructions and scoped corrections before optional examples. For a shared key, an explicit approved project override hides the inherited default in automatic guidance only for that project. An authorized `wrong_here` report suppresses the reported revision for that reporting context until review. Preserve direct search and history. Show unresolved disagreement where it matters. Do not convert a missing permission into an explanation revealing a hidden record.

Reserve the existing budget for current constraints, required checks and citations first. When a lesson would lose a necessary exception, omit the whole lesson. Fit examples into remaining space. Use the existing renderer and attribution rules. A policy can change presentation and select eligible examples. It cannot change access, factual validity, workflow support or lesson applicability. Never apply an extra LLM call in the live path. Existing optional search settings remain under owner control.

### Background work and invalidation

Keep [Dream](../../dream.md) read-only. Add scheduled, incremental review of new events to the opt-in learning worker. Make the suggested change and affected goals visible through Dream and Studio to the owner. Use leased jobs with bounded concurrency, a retry limit and a visible failed state. Coalesce repeated updates. Work on a read snapshot outside write locks. On publication compare input revisions and approval versions again inside a short transaction. A stale worker must discard its result. The project master switch stops enrollment and delivery. With it on, allow capture and delivery to be disabled independently per session. Never backfill a session excluded from capture. Pausing computation leaves valid approved versions available.

A proposal moves through draft, tested, owner approved and active. An ordinary grant to write memories confers no authority to approve a proposal. Treat corrections to the scope, condition, examples or evidence as new versions requiring fresh tests and review. A rejection stays out of prompts. A failed or inconclusive test keeps the current valid policy. An explicit owner preference is usable directly without waiting for the learner. Retiring a source invalidates dependent derived data on the next read, including cached choices. Maintain a reverse index so cleanup can find every derivative. Hard deletion removes dependent text, assets without remaining references, test copies and learned parameters that used that source. Recompute from remaining eligible evidence. Backups and copies the owner already exported have separate lifetimes.

Do not share learned policies across independent owners or copy learning state through ordinary sync. Replayed or imported proposals require local approval. A managed backup restore disables automatic delivery until owner review. An unmanaged copy of the entire database can retain old grants and data. Teresis cannot detect every copy or recall data already handed to another process. A revoked grant on the live store takes effect on the next read even if cleanup or the worker has stopped.

## Measuring progress and learning from late results

Separate two questions. Did the incoming agent take a good first action? Did the work eventually improve the goal? A valid handoff can lead to a bad result. An agent that eventually succeeds after three repeated failures still made a costly switch.

For the Atlas goal, freeze the eligible set of guide revisions at each release and the required preview widths. Count releases with all eligible guide revisions passing, and show the underlying passed, failed, pending and missed checks. A missing result cannot improve the rate. Record explicitly justified exclusions. Flag coverage changes so removing a difficult guide never appears to be an improvement. Keep the editor's repeat corrections as a second measure, with the number of reviewed drafts. A lower correction rate with less review is inconclusive.

**Proposed evidence contract.** The owner or a configured release adapter supplies a versioned manifest listing the release ID, eligible artifact digests, check versions and widths. If it is absent or incomplete, mark coverage unknown and withhold a release verdict. Each trusted runner supplies a stable origin and execution ID, check ID, digest, width, result and timestamp. A retry of a message carries the same execution ID through all surfaces. A genuine new run gets a new ID. Conflicting payloads for the same execution require review. A report with no verifiable origin or execution ID cannot satisfy the check or add independent support.

Link later outcomes to the original work ID and artifact digest, with separate event and arrival times. Until the configured observation window closes, label results provisional. Report missing outcomes separately when that window ends. A later trusted correction creates a revised verdict, reopens a still-applicable issue once and invalidates unsupported guidance. A changed artifact requires a new check. Never treat the old result as proof about the replacement. Replay uses only the evidence known by the cutoff, including arrival time. A new contrary result can suspend a policy immediately. Replacing it requires new evidence and approval.

Provide a local history across agents for each goal. Record who initiated an attempt, which evidence and policy revision were supplied, what action was reported, its check, the outcome and why work paused. Exclude raw conversations, sensitive tool data and hidden reasoning. Record review effort and spend. Group repeated failures by the same goal and task family for review. Turn a confirmed failure into an approved regression case. Use new independent cases for confirmation.

**Mandatory scenario.** Use a simulated clock. Start two tasks, crash the first host during a pending check, publish the same outcome twice, let a second agent resume and switch the brief during its run. Reconnect the first host with an obsolete claim. Reject its attempt to finish current work. Admit the same result once as history. Pause the goal across three missed checks, resume it, observe one catch-up and then close it. Verify that no new work starts, no blocked action is recommended and the outcome history still explains what happened. Run the same sequence with a revoked grant and with a text-only client.

## Proof and performance

These are proposed gates. The attached [measurements and methodology](../../research/agent-learning/performance.md) establish the starting point. They measure local work, excluding model inference.

| Area | Proposed release test |
| --- | --- |
| Goal continuity | No lost committed updates or duplicate task claims in the mandatory scenario. Report time from event to ready work separately from host startup. Respect a paused or closed goal on the next read. |
| Warm retrieval | At least 2× faster p95 for both Hermes prefetch and MCP context on the same 10,000-record workload. Match every output and access-credit effect in compatibility mode. Repeat on novel queries. |
| First query | Reduce median time by at least 30% on each path. Include cost of index preparation wherever it moves. |
| Adaptation overhead | Under 2 ms extra p95 for lookup, validation and packing against the optimized baseline, with no inference or network calls added. Charge background CPU and memory separately. |
| Resources | Report peak memory, write throughput and concurrent p95. Investigate increases above 10% in peak memory or losses above 5% in write throughput before release. |
| Task outcomes | Beat the strongest baseline on the share of switches leading to a correct first action without a recap. Target at least 10 percentage points of improvement and a paired 95% interval above zero. |
| Cost | Aim for 30% fewer memory input tokens per successful task on models that benefit. Count retries, evaluation cost and model-side usage separately. |
| Invariants | Zero observed out-of-scope records, obsolete actions after an invalidated premise, budget overruns or unapproved lessons across the test suite. A single violation blocks activation. |

Use distinct project and task families for development and a frozen final evaluation. Split by time inside each family. Exclude near-duplicate tasks and later verdicts from input. Freeze the baseline, candidate and scoring before opening the holdout. Reuse a revealed holdout only for regression testing. Compare with current Teresis, handwritten profiles, ordinary retrieval, identical context on all models and the best component removed one at a time. For provider comparisons match accessible evidence, action budget, agent versions and compute limits. Publish runs that fail or abstain.

For the cross-model study collect at least 100 independent switches across two or more model families and multiple projects. Include both directions, a missing example, a revoked source, a changed dependency, a changed preference and tasks requiring abstention. Use blinded owner choices for taste and artifact-specific checks for procedures. A pause counts as correct only on cases labeled in advance as requiring clarification. Count unanswered cases and failures in the denominator. Resample paired results by project or task group. If uncertainty remains large, report that and collect fresh cases.

## Delivery order

1. Freeze the retrieval benchmark and the simulated multi-day scenario. Measure a fresh resume, a correction during active work and first action after a restart. Optimize the existing retrieval paths without changing their meaning.
2. Ship one opt-in recurring goal with two linked tasks, a durable due check, a manual fallback and a host adapter. Carry an owner-approved choice and verified check from Hermes to a named MCP client. Change the brief while the first host is offline. Deliver a late result, revoke a grant and prove that the current action is still correct.
3. Add background proposals, selective comparison questions, supervised visual descriptors and procedure replay. Show the owner what will change before activation.
4. Evaluate model-specific variants on separate tasks, enable only proven variants and retain one-step rollback. Expand to additional hosts and task families after publishing the evidence.

The opt-in goal release in step 2 requires the multi-day scenario, real runner restart, owner pause, grant revocation, spending limits and compatibility checks. Report any speed target still unmet. The 100-switch study gates general release of adaptive learning in step 4 and any cross-model improvement claim. The separate local confirmation rule governs each owner's specific policy.

The implementer chooses the physical table layout, queue polling mechanism, exact feature representation and profiling tools. Keep the project boundaries, manual overrides, offline defaults, approval requirements, measurement protocol and fallback behavior intact. See the [field guide](../../research/agent-learning/README.md) for prior art, open research questions and experiments.
