# How Teresis learns what to carry to another agent

**Design for review · 14 December 2026**

The selected approach learns in the background, checks its work on past tasks and serves a small amount of context tailored to the receiving model. The specific interfaces, thresholds and rollout below are proposals. The current release does not implement them.

## One switch that should feel different

You pick an editorial layout over a grid of cards for a public guide. You keep the grid for an operational dashboard. In a later review you replace a large photo with a small illustrated detail. Hermes has seen the decisions. A new agent has never worked with you.

Halfway through the next public guide you switch agents and type `continue`. The incoming agent gets the current task, what is still unresolved, a relevant example and the check that caught your last rejected draft. It can see that the choice was about the reading experience. It leaves a dashboard alone. If the evidence only establishes that you preferred one screenshot, Teresis records that choice and leaves the reason open.

A proposed entry in Studio's existing **Review** view might read like this.

> **Public guides**
>
> You chose a single reading column in two guides. You kept a grid in the dashboard.
>
> Apply to public guides in Atlas?
>
> **Review examples** · Remember for Atlas · Dismiss

After approval, **Why** shows the examples, the exception, which check passed and the reason this agent received this version. Changing the exception immediately retires the old version. **Resume** shows active work separately from learned preferences. If two tasks fit, present their short titles and let the user pick. Never silently choose a different task because it was touched last.

The product test is the next action on an unfamiliar task. Can another agent meet the person's standards with fewer corrections, even when a supporting fact has changed?

## Approaches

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
| Observation | Event ID, scope, task and attempt, observed time, actor class, exact source IDs and revisions, outcome and evidence kind | Trusted host adapter or owner |
| Choice | Alternatives, selected attribute or unknown, context, scope, rejected alternative and optional rationale | Owner, with imported guesses awaiting review |
| Attempt | Goal, preconditions, ordered steps, environment fingerprint, result, independent check, related failed attempts | Host adapter |
| Proposal | Version, source references, conditions, exception, examples, evidence for and against, superseded version | Background learner |
| Trial | Frozen case, available evidence cutoff, model and host versions, context variant, check results, cost and failure reason | Isolated evaluator |
| Delivery policy | Project, task family, model revision, host capabilities, budget class, template and selection parameters, approval and evaluation references | Local publisher |

Add local tables for observations, dependency links, jobs, proposals, trials and active policy versions. Keep source text in existing scoped memory where possible. Save typed references and short approved descriptions. Keep proposals in owner-only review storage until approval. Ordinary tool recall can expose some existing candidates, so a review flag alone is insufficient. Do not copy whole transcripts into the learning tables. User-selected visual assets live in an opt-in private project store indexed by digest. Exclude them from default sync, diagnostics and exports. Explain asset retention before import. Keep original user files untouched.

Suggested module boundaries are `learning/events` for validated input, `learning/taste` and `learning/procedures` for proposals, `learning/replay` for evaluation, `learning/policies` for publishing and `learning/select` for live lookup. Keep transport-specific code in existing Hermes, MCP and Studio adapters. The local worker is the only background writer. The owner can pause, drain, inspect or clear the queue.

### Capture and switching

1. The host explicitly opts a project into capture. At a turn or task boundary, record the goal, last completed action, failed attempts, pending check, referenced files or revisions and open questions. Keep a compact active task record in project memory with a revision guard. Update it incrementally so a crash loses at most unreported work.
2. Record a correction, choice or tool result in a short transaction. Deduplicate retries using scope, trusted host and event ID. Include the job in that transaction. A crash before commit leaves neither row. Retries with different contents for the same ID fail visibly.
3. A new agent uses the existing project resume path. A compatible start hook may request it automatically. A plain MCP host calls `memory_resume` explicitly. Recheck source revisions, project membership and current worktree evidence. State missing observations as unknown. An older test result cannot certify a changed file.
4. If a required premise changed, show what needs inspection and omit the obsolete action. If work is still supported, include the last verified step, one relevant failed approach and the next check. Preserve explicit task offers and their acceptance rules. Reading a report never claims a task.
5. Learning can lag. The current handoff always uses the latest allowed project records. A pending job cannot hold up a switch.

**Proposed first integration.** Bind a Hermes session to an existing [handoff task](../../../src/teresis/handoff.py) chosen by the owner or passed by a trusted launcher. Store progress separately against the task ID and current task digest. Updating progress must leave the offer's content unchanged. Validate both the task digest and previous progress revision on update. On conflict show both reports and require reconciliation. Keep private project checkpoints for change tracking.

For an ordinary Hermes installation, provide an explicit **Save progress** action in the owner interface. It accepts a short report even without a test runner. Show reported steps as such. Automatic verified progress requires a host adapter that supplies the task binding, observed revision or artifact digest, registered check ID and result. An imported transcript, agent message or turn hook alone cannot assert success. If the receiving host cannot inspect the current artifact, show the last reported revision and ask it to check the current one before proceeding. Ordinary MCP requires a tool call. The single-word switch assumes a compatible host.

### 3. Learn taste from contrasts

Start with explicit pairwise choices, edits and owner-labeled examples. Offer comparison by attribute, such as typography, density, motion, phrasing or error handling. Preserve disagreement and the options **both**, **neither** and **only here**. A merge, an unchanged draft or silence supplies weak evidence at most. An assistant's repeated claim supplies no human votes.

First learn sparse preferences over named attributes, with separate estimates for personal, project and task contexts. Count distinct tasks rather than messages. Fit a regularized pairwise model on observed differences, keep uncertainty and compare with the simpler majority rule. With only a few observations prefer a named example. Require opposing cases before claiming an exception. If two explanations fit equally well, select a pair that changes one attribute and best separates them. Ask during review only when the answer would affect a future choice. Cap requests and honor dismissal.

Optional visual analysis derives candidate attributes from a selected image or design token diff. Persist extractor version, region chosen by the user and confidence. A crop or caption is a separate approved example. For text-only agents supply an attributed description. For image-capable hosts pass a reference only when both sides allow that asset. Reject a design that infers the user's entire taste from one selected screen.

**Acceptance case.** Train on public guides and dense dashboards. Hold back a new guide, a dashboard and a deliberately ambiguous page. Test whether the incoming agent selects the preferred layout, preserves the exception and abstains when the deciding attribute is missing. Swap color and typography between examples to expose accidental correlations.

### 4. Learn procedures from finished work

Group attempts by goal, prerequisites and verified outcome. Compare the successful run with the closest failed run. Extract the smallest supported procedure, the conditions that make it applicable, a check, failed alternatives and the condition under which those alternatives deserve another try. Keep alternate explanations when several things changed together.

Use test results bound to the exact artifact, subsequent reversals, explicit user decisions and durable corrections as distinct signals. A passing build cannot validate visual taste. A thumbs-up cannot prove a numerical improvement. A changed dependency can invalidate a failed attempt. Require independent evidence for each kind of claim.

Emit an existing accountable lesson plus typed dependency links. Keep procedure bodies behind the existing applicability check. The background worker may propose checks from an approved registry. The evaluator only runs registered, bounded, offline checks on disposable inputs. Historical tool strings are data. Keep external writes and messages disabled.

**Acceptance case.** A ranking change improves LoCoMo and regresses on LongMemEval. A second candidate improves the former and holds the latter steady. Teach the need for an independent holdout. On an unseen search change, check that a new agent evaluates both criteria. Include a copy-only edit on which the expensive benchmark would be inappropriate.

### 7. Choose context for the receiving model

The host supplies a trusted model revision and capabilities independently from client identity. With no reliable model ID, use the existing baseline. Store portable meaning separately from presentation. A preference has the same scope and exception on every model.

**Proposed offline behavior.** With no inference configured, structured choices, paired outcomes and registered local checks still produce proposals. Replay their applicability on prior examples and at least one contrasting case. Reject a contradiction or unsafe disclosure. If evidence is missing, keep the proposal in review. After those checks and owner approval, an eligible preference or lesson can appear through the standard renderer on any allowed client. This verifies the record's conditions. A claim that a particular model does better requires a separate agent trial.

Evaluate a small menu of variants. Start with unchanged context, a concise rule with an exception, one worked example, and a contrasting pair with a verification check. Vary order and budget separately. Reuse identical examples across candidates to isolate formatting effects. Score the agent's resulting work. Cached tokens, latency and completion cost break ties only after quality passes. Keep the simplest variant when the evidence is inconclusive.

Publish an immutable policy per exact model revision, task family, project and budget class. It stores template choices and references, never a permanently rendered prompt. If the model changes, revert to baseline until retested. Expose **Why this context?**, **Try the default**, **Stop using this example** and **Compare results** through existing review and explanation controls.

**Proposed activation rule.** Require a versioned host adapter, fixed model revision, capability fingerprint and stable template version from trusted configuration. A moving model alias falls back to the default. Use separate local development cases to select one candidate for that exact configuration. Require at least 30 fresh independent tasks in that project and configuration for paired confirmation against the standard renderer using the same approved records. Require a positive lower bound on a paired 95% interval for first-action gain, zero invariant failures, owner approval and compliance with the configured cost ceiling. Thirty is a floor. An inconclusive result leaves the default active. Freeze one comparison per batch and retire those cases from confirmation. The larger product study below uses separate projects and measures the complete system. It cannot authorize a particular owner's policy.

At request time read grants and active evidence in the same snapshot. Resolve explicit instructions and scoped corrections before optional examples. For a shared key, an explicit approved project override hides the inherited default in automatic guidance only for that project. An authorized `wrong_here` report suppresses the reported revision for that reporting context until review. Preserve direct search and history. Show unresolved disagreement where it matters. Do not convert a missing permission into an explanation revealing a hidden record.

Reserve the existing budget for current constraints, required checks and citations first. When a lesson would lose a necessary exception, omit the whole lesson. Fit examples into remaining space. Use the existing renderer and attribution rules. A policy can change presentation and select eligible examples. It cannot change access, factual validity, workflow support or lesson applicability. Never apply an extra LLM call in the live path. Existing optional search settings remain under owner control.

### Background work and invalidation

Use leased jobs with bounded concurrency, a retry limit and a visible failed state. Coalesce repeated updates. Work on a read snapshot outside write locks. On publication compare input revisions and approval versions again inside a short transaction. A stale worker must discard its result. The project master switch stops enrollment and delivery. With it on, allow capture and delivery to be disabled independently per session. Never backfill a session excluded from capture. Pausing computation leaves valid approved versions available.

A proposal moves through draft, tested, owner approved and active. An ordinary grant to write memories confers no authority to approve a proposal. Treat corrections to the scope, condition, examples or evidence as new versions requiring fresh tests and review. A rejection stays out of prompts. A failed or inconclusive test keeps the current valid policy. An explicit owner preference is usable directly without waiting for the learner. Retiring a source invalidates dependent derived data on the next read, including cached choices. Maintain a reverse index so cleanup can find every derivative. Hard deletion removes dependent text, assets without remaining references, test copies and learned parameters that used that source. Recompute from remaining eligible evidence. Backups and copies the owner already exported have separate lifetimes.

Do not share learned policies across independent owners or copy learning state through ordinary sync. Replayed or imported proposals require local approval. A managed backup restore disables automatic delivery until owner review. An unmanaged copy of the entire database can retain old grants and data. Teresis cannot detect every copy or recall data already handed to another process. A revoked grant on the live store takes effect on the next read even if cleanup or the worker has stopped.

## Proof and performance

These are proposed gates. The attached [measurements and methodology](../../research/agent-learning/performance.md) establish the starting point. They measure local work, excluding model inference.

| Area | Proposed release test |
| --- | --- |
| Warm retrieval | At least 2× faster p95 for both Hermes prefetch and MCP context on the same 10,000-record workload. Match every output and access-credit effect in compatibility mode. Repeat on novel queries. |
| First query | Reduce median time by at least 30% on each path. Include cost of index preparation wherever it moves. |
| Adaptation overhead | Under 2 ms extra p95 for lookup, validation and packing against the optimized baseline, with no inference or network calls added. Charge background CPU and memory separately. |
| Resources | Report peak memory, write throughput and concurrent p95. Investigate increases above 10% in peak memory or losses above 5% in write throughput before release. |
| Task outcomes | Beat the strongest baseline on the share of switches leading to a correct first action without a recap. Target at least 10 percentage points of improvement and a paired 95% interval above zero. |
| Cost | Aim for 30% fewer memory input tokens per successful task on models that benefit. Count retries, evaluation cost and model-side usage separately. |
| Invariants | Zero observed out-of-scope records, obsolete actions after an invalidated premise, budget overruns or unapproved lessons across the test suite. A single violation blocks activation. |

Use distinct project and task families for development and a frozen final evaluation. Split by time inside each family. Exclude near-duplicate tasks and later verdicts from input. Freeze the baseline, candidate and scoring before opening the holdout. Reuse a revealed holdout only for regression testing. Compare with current Teresis, handwritten profiles, ordinary retrieval, identical context on all models and the best component removed one at a time. For provider comparisons match accessible evidence, action budget, agent versions and compute limits. Publish runs that fail or abstain.

For the first product release study collect at least 100 independent switches across two or more model families and multiple projects. Include both directions, a missing example, a revoked source, a changed dependency, a changed preference and tasks requiring abstention. Use blinded owner choices for taste and artifact-specific checks for procedures. A pause counts as correct only on cases labeled in advance as requiring clarification. Count unanswered cases and failures in the denominator. Resample paired results by project or task group. If uncertainty remains large, report that and collect fresh cases.

## Delivery order

1. Freeze the benchmark, record current outputs, add negative controls and optimize the existing retrieval paths without changing their meaning.
2. Ship an opt-in end-to-end example. One accepted layout comparison and one verified procedure survive a switch from Hermes to a named MCP client. Change the premise and demonstrate a correct pause. Revoke access and demonstrate absence.
3. Add background proposals, selective comparison questions, supervised visual descriptors and procedure replay. Show the owner what will change before activation.
4. Evaluate model-specific variants on separate tasks, enable only proven variants and retain one-step rollback. Expand to additional hosts and task families after publishing the evidence.

The implementer chooses the physical table layout, queue polling mechanism, exact feature representation and profiling tools. Keep the project boundaries, manual overrides, offline defaults, approval requirements, measurement protocol and fallback behavior intact. See the [field guide](../../research/agent-learning/README.md) for prior art, open research questions and experiments.
