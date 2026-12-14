# What an agent can learn from a failed run

A build can pass while the package it produced is unusable. If another agent later asks for help packaging a project, the useful lesson might be one missing check. Can a clean installation import the library from outside the checkout?

Teresis could learn that check from the failed run, link it to the repair, and measure whether showing it actually helps the next model. The most revealing test changes just one condition. A tool distributed only as an executable might have no public library to import. Can Teresis withhold the advice even when almost every word in the task matches?

This is a design proposal. The external results below come from their authors. None measures Teresis.

## What other systems already do

### Zep Agent Skills supplies the closest comparison

[Zep’s service](https://help.getzep.com/agent-skills) captures objectives, events and outcomes, produces cited procedures, checks revisions and serves descriptions before full skill bodies. It groups a run and its retries as one source of support. [Admission settings](https://help.getzep.com/agent-skills/learning-and-admission) include automatic approval by default, review by task or tool, and required external evaluations.

A failed attempt can still teach something when its retry succeeds. [Sections 5–6 of the authors’ paper](https://arxiv.org/html/2611.01386v1) explain how a failed attempt can substantiate a warning. A procedure step needs evidence from a strongly verified success. The verifier’s identity determines the strength of that evidence. A separate curator checks the proposal. Deleting a cited trace immediately removes dependent skills from service pending repair.

The [main experiments in section 7](https://arxiv.org/html/2611.01386v1#S7) ask whether another model can repeat tasks the teacher saw. ALFWorld supplies a separate transfer test. Treat same-task savings and gains on unfamiliar work as separate claims. Automatic compilation, failure comparisons, citations, rollback and teacher-to-student reuse all have direct precedent.

### Letta shows what verifier feedback adds

In [Letta’s Skill Learning experiment](https://www.letta.com/blog/skill-learning/), a reflection stage examines an attempt and a second stage writes reusable approaches, pitfalls and checks. On 89 Terminal-Bench 2.0 tasks with Sonnet 4.5, Letta reports gains over baseline of 9 percentage points from trajectories alone and 15.7 points with verifier feedback. Baseline runs supplied the learning material for those tasks. This measures the value of extra information on a revisit. It leaves transfer to new tasks open.

[Letta Code’s skill scopes](https://docs.letta.com/configuration/skills) distinguish project skills from those carried in an agent’s persistent memory. A packaging rule tied to one repository belongs with that project. Generalizing it across projects warrants a separate experiment with independent examples.

### Hindsight explains how to retract a conclusion

[Hindsight](https://github.com/hindsightai/hindsight/blob/main/skills/hindsight-docs/references/developer/index.md) distinguishes an agent’s experiences from observations synthesized across facts. An observation retains its supporting memories. During consolidation, reflection checks stale observations against current evidence. [Saved answers to recurring questions](https://github.com/hindsightai/hindsight/blob/main/skills/hindsight-docs/references/developer/mental-models.md) can refresh when relevant evidence changes.

The important engineering detail is what happens to the **surviving** sources. [Hindsight invalidates affected observations and queues remaining sources for consolidation](https://github.com/hindsightai/hindsight/blob/main/skills/hindsight-docs/references/developer/api/operations.md). If two runs supported a rule and one disappears, decrementing a counter can leave an entire clause copied from the deleted run. Rebuild the claim from evidence still available. An observation backed by several memories can still describe a procedure that nobody has tested successfully.

### ReasoningBank tests whether failures improve memory

[ReasoningBank](https://arxiv.org/html/2509.25140v1) uses a model to classify attempts without access to ground truth. It distills successful strategies and pitfalls, then retrieves related experience by query similarity. Its parallel variant compares several attempts at the same goal. This can surface a useful difference even when only one attempt finished.

In the [WebArena-Shopping ablation](https://arxiv.org/html/2509.25140v1#S5.SS2), adding failures raised ReasoningBank’s score from 46.5 to 49.7 and lowered Agent Workflow Memory’s from 44.4 to 42.2 with Gemini 2.5 Flash. The representation matters. Keep an agent’s explanation as a hypothesis until a check distinguishes it from other explanations. Retain a short diagnostic and the condition under which it occurred.

### Three studies sharpen the evaluation

| Study | What to carry into a Teresis experiment |
| --- | --- |
| [Break It Down, Pass It On](https://arxiv.org/html/2608.20274v1) | Across three benchmarks and eleven models, text procedures for individual subtasks transferred better on average than whole-task routines. Compare a single installation check with an entire release recipe. Match each approach to its own baseline because planning and retrieval frequency also change. |
| [AFTER, sections 4.3–4.4](https://arxiv.org/html/2606.23127v1) | In the PDF experiment, skills improved work in the role that produced them and hurt when transferred between product management and data science. Record the intended outcome alongside the tool name. Separately test lessons derived from several models while holding the amount of evidence fixed. |
| [Skill Following](https://arxiv.org/html/2609.00549v1) | Agents can retrieve more often on easier tasks. Compare matched executions of each task with and without guidance. Publish both the whole population and the subset where guidance was returned. Retrieval alone cannot establish that the agent followed a step. |

## A proposed learning loop for Teresis

The current [Hermes session pass](../../hermes-session-learn.md) extracts human statements into a local review queue. Repeated corrections can become proposals. The [accountable lesson evaluator](../../structured-lessons.md) checks a confirmed observation and requires explicit clearance of an exception. Preserve those rules. Add a separate opt-in path for evidence from tools so agent output never acquires the authority of a human correction.

1. **Capture the minimum evidence.** Record a scoped task ID, retry parent, goal, tool and environment versions, observed preconditions, action, result, check identity and outcome. Give each event a stable ID. Record the producing model separately from the model that later uses a lesson. Keep redacted observations and artifact references. Exclude private reasoning, raw transcripts and unneeded tool output.
2. **Identify what passed.** A successful build verifies that a build happened. A separate import check verifies a different property. Bind each verdict to the artifact it examined. Treat missing checks, cancellations and unrelated infrastructure failures as unknown for the procedure. Keep self-reports distinct from results supplied by a trusted test runner or authorized reviewer.
3. **Compare attempts.** Group retries, copied traces and delegated work on the same job under one root. Find the closest success and failure with the same intended result and compatible conditions. List what changed. When several things changed together, retain the observed symptom and propose a test to isolate the cause. A failure alone can open a diagnostic proposal. It cannot establish a remedy.
4. **Draft one bounded lesson.** Derive the condition, actions, check and exception from observable events. Attach supporting and conflicting event IDs to individual fields. A local rule can assemble these fields from structured checks without a model call on save. An optional background model could suggest wording for incomplete evidence. Reject unsupported additions and keep proposals outside recall until locally approved.
5. **Evaluate before supplying steps.** Search can suggest a lesson by similarity. Recheck scope, approval, version, evidence, observation and exception before returning the procedure. Unknown state calls for an observation or abstention. Record which revision was suggested, returned, used and verified as separate events. A successful job that ignored the suggestion gives no credit to its steps.
6. **Repair or retire.** Suspend a revision when its prerequisites change or an independent check contradicts it under matching conditions. On deletion, invalidate every dependent revision, cached presentation and derived score in the same local transaction. Regenerate from remaining evidence and repeat review. Revocation should block use even if an old version is restored or imported. Previously exported files and disconnected copies need separate cleanup.

An early implementation can automate capture, pairing, drafting and replay while preserving local review. A later experiment could allow unattended promotion of narrowly specified, read-only checks in expressly enabled projects. Keep that policy separate from the existing review-only queue. Repeated observations alone should never turn into permission to act.

## Worked example with synthetic evidence

The task is to verify an importable Python wheel. All records below are hypothetical and local to one project.

| Evidence | Observation | Permitted inference |
| --- | --- | --- |
| Job A, attempt 1 | The build and a checkout import pass. Outside the repository, a clean installation of the same artifact fails to import the declared public module. | A checkout import missed a packaging defect in this run. |
| Job A, retry | After package discovery changed, a new wheel passes the clean installation check. The runner confirms the imported module belongs to that wheel. | The check distinguishes these artifacts. The two attempts count as one job. |
| Job B | A second change omits a different module. The same check catches the omission. After repair, the runner verifies both the import and the origin of the module. | Independent support for the check. The specific repair can vary. |
| Job C | A command-only package with a similar name passes its declared executable check. Its distribution name has no corresponding public import. | The task looks similar but has a different contract. Withhold the import procedure. |

The proposed lesson would use the following existing fields. Event references here are abbreviated for readability. A future evidence index could resolve each reference to its source revision.

| Field | Draft for review |
| --- | --- |
| `when` | The artifact is a wheel with a declared public Python import. |
| `exception` | The check environment can import the source checkout. |
| `how` | Install the selected wheel in a clean environment. From outside the checkout, import the declared public module. |
| `check` | Verify the import succeeded and the resolved module belongs to the installed artifact. |
| `source` | Both attempts from Job A and independent verification from Job B. Job C limits applicability. |

Before evaluation, the host must independently observe the declared import and check that the checkout is absent from the import path. Running from another directory alone can leave the checkout on that path. Current Teresis compares the supplied observation with the recorded text after normalization. A future adapter could map structured test results to that text. Copying the lesson’s own condition back into the evaluator would defeat the check.

If Job B is forgotten, withdraw the revision and recompute what A and C still support. If Job C is forgotten, rebuilding must also reconsider the boundary it supplied. Loss of evidence for an exception should never silently broaden the lesson.

## Optimize presentation for each model

Keep one approved procedure. On eligible examples, compare no suggestion, a compact checklist and a checklist with the diagnostic that motivated it. Both checklist formats must preserve checks, exceptions, order and evidence references. Supply the procedure only after evaluation. If the budget cannot fit the required content, withhold it and report the omission.

Track performance by consuming model version, host, available tools, task family and budget. Record actual token usage when available and label estimates otherwise. Select a presentation using a development set. Freeze that choice before scoring fresh tasks. Sparse groups should fall back to the standard rendering. A model upgrade starts a new comparison. No formatting preference may change whether a procedure applies.

## Tests that expose overfitting

- **Split before drafting.** Keep retries, forks, near-duplicates and generated variants together. Separate source, tuning and final test sets. Reserve later changes and distinct projects for transfer tests. Give every trial a fresh database snapshot. Keep held-out verifier output out of the learning pass.
- **Change one decisive condition.** Preserve the prompt and filenames while switching between a declared library, an executable-only package and an unknown contract. Only the first can qualify. These look-alikes are hard negatives when the decisive condition is absent. Repeat with an editable checkout on the import path, a stale tool version, a revoked lesson and a sibling profile without access.
- **Remove shortcuts.** Rename packages, vary paths, change the packaging backend and include a distribution whose public import differs from its name. Add a broken wheel whose checkout import passes and a valid wheel whose clean import passes. Check both missed defects and false alarms.
- **Isolate failure learning.** Compare the same successes alone, successes plus failure labels, and successes plus bounded verifier diagnostics. Include an unrelated timeout and ten duplicate retries. Neither should create a new prohibition or inflate the independent evidence count.
- **Test deletion under interruption.** Forget a supporting source while rebuilding, interrupt the worker, reopen the store and try recall, evaluation and cached output. No dependent procedure should become available before fresh evidence and review. Re-import an old copy and repeat.
- **Score paired outcomes.** Keep model, tools, initial state and spending limits fixed. Randomize trial order and repeat noisy tasks. Count a win when only the guided run passes and a loss when only the baseline passes. Also report how often both pass or both fail. Net gain in percentage points is `100 × (wins − losses) / all pairs`. Report uncertainty by resampling independent jobs together with their retries. Count wrongly served procedures among ineligible cases and missed opportunities among eligible cases separately.

For cost, divide all execution and learning costs, including failed runs, by verified completions. Show the number of reuses over which learning cost was spread. If nothing passed, report that count directly. Publish same-task reuse, unseen-task transfer and cross-model transfer separately. A useful result tells a maintainer which check prevented a repeat failure, which nearby case escaped bad advice, and what it cost.

[Field guide](README.md) · [Choosing context](context.md)
