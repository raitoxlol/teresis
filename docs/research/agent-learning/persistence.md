# What should still be true when the next agent wakes up?

Start with LangChain's [Building Persistent Agents](https://www.langchain.com/blog/building-persistent-agents), published December 8, 2026. The article describes agents that pursue an outcome over many runs, respond to events between conversations, learn from results and remain usable by different people in different interfaces. It separates shaping behavior, observing what actually happened and enforcing who can do what. A chat window is only one way to reach the work.

For Teresis, the most interesting experiment is replacing the entire agent while keeping its responsibility intact. The person should be able to close Hermes, open a different client and still know what deserves attention, what needs approval and which conclusion is no longer trustworthy.

The following design choices are proposals for Teresis. [The product design](../../superpowers/specs/2026-12-14-agent-learning-design.md) specifies the behavior. [The runnable exercise](lab.md) demonstrates the narrower behavior available today.

## Use the same project to teach the difference

Imagine dogfooding this in Teresis itself. A maintainer asks an agent to **keep retrieval fast as the store grows, without changing the memories another agent sees**. One afternoon's indexing experiment is a task. Keeping that guarantee through the next ten changes is the goal.

### Start with one durable agreement

| Field | Illustrative value |
| --- | --- |
| Outcome | Lower time to the first useful action after an agent switch. |
| Scope | Local retrieval on one approved project and one fixed benchmark corpus. |
| Starting evidence | The [measured baseline](performance.md), reference output sequence and entity tests. |
| Success | Halve warm p95 on both retrieval paths and keep first-query latency within its target. Compare under the same conditions. |
| Hard requirements | Preserve visible text, citations, access effects, correction order and linked facts. Keep private projects isolated. |
| What may start a review | A new benchmark receipt, a changed ranking component, a reviewer correction or a scheduled check approved by the owner. |
| What may happen without a person | Reconcile saved results, identify stale conclusions and prepare a local report. An enabled host may run the approved synthetic benchmark under its budget. |
| What requires a person | Changing the criteria, sharing a private dataset, approving an inferred rule or releasing a change. |
| When to stop | Pause when no comparable baseline exists. End future checks when the owner closes the goal. |

A new model, provider or chat thread does not reset that agreement. A new measurement method does. Preserve the old series and start a labeled series for the new method.

### Test a week of work in a few seconds

This is a hypothetical scenario for a simulated clock. The control results in the first two rows are real observations from the [measurement study](performance.md). The later events and outcomes are invented test inputs.

| When | New evidence | What the next agent should see |
| --- | --- | --- |
| Monday | A control disables entity expansion. The high-overlap workload gets faster and its output matches. | A promising diagnostic with incomplete coverage. No recommendation to remove the feature. |
| Monday, later | A separate test shows that a linked absence disappears when expansion is disabled. | A failed compatibility check. Keep the counterexample with the original result. |
| Tuesday | The maintainer selects a short report containing the counterexample and rejects a long timing dump. | A report-format choice. It cannot change what qualifies as correct retrieval. |
| Wednesday | Agent A proposes a bound for skipping unproductive links. A host records a test for revision 41, then goes offline. | The last confirmed action, the pending check and the name of the current worker. No repeated run while its outcome is unknown. |
| Thursday | The owner transfers the task to B. B learns that the corpus changed and starts a separate comparison on revision 42. | The same goal, a new measurement series and a reason the old figures cannot complete this task. |
| Friday | A's result for 41 arrives twice through different clients. | One historical receipt. Only evidence for 42 can satisfy the current check. |
| Following Monday | The owner pauses the recurring check while changing hardware, then resumes it. | One catch-up review. Ask for a comparable baseline if the machine changed. Do not enqueue a backlog of duplicate runs. |

Now swap only the model receiving Wednesday's handoff. If it repeats the failed shortcut, inspect whether it could see the counterexample, whether it understood its condition and whether another presentation would have helped. If the necessary evidence was missing, fix collection or access before optimizing a template.

## Four improvements to the memory model

### 1. Make feedback reusable at the right scale

LangChain's [Goal Engineering](https://www.langchain.com/blog/goal-engineering) argues that grouping similar work makes useful feedback easier to give. In Teresis, group comparable benchmark reviews within a project. Show the person three short reports and the one edit they made repeatedly. Let them say “Lead with the failed compatibility check in performance reviews.”

That preference should affect the next performance review from any authorized model. It should leave release notes and public copy alone. Show all affected examples before approval. One batch correction supplies a single judgment, even if it changes twenty future reports.

Record explicit intent separately from inferred taste. The editor can authorize a report style with one instruction. A learner guessing from repeated edits needs evidence and review. A preference for brevity cannot remove a failed check from the evidence.

### 2. Separate elapsed time from evidence

A future result can change the interpretation of work already completed. [LangSmith Engine's goal documentation](https://docs.langchain.com/langsmith/engine-goals) discusses metrics that settle after a delay. For Teresis, every outcome needs both the time it happened and the time it became available to the agent.

Suppose a compatibility test ran at noon, the result was ingested at 15:00 and an agent switched at 13:00. At 13:00 it was correct to say “waiting for the result.” At 15:01 it may be correct to say “the candidate failed.” An offline replay of the 13:00 switch must withhold the later answer. Otherwise the benchmark rewards time travel.

Use a pending state until a result arrives. At the deadline, show what remains unknown. A missed deadline can count against operational reliability without becoming evidence that a particular engineering fix failed. A later receipt updates the historical verdict with an explanation.

### 3. Let a person interrupt without losing the work

When an owner says “Keep the Unicode fallback,” the change should immediately restrict the next suggestion. Do not wait for an overnight consolidation job. Preserve whatever the worker already measured. If the old draft assumed removal of that fallback, hold it for review.

A durable task owner, a temporary right to process an event and permission to approve a result answer different questions. A worker that times out can lose its short lease on an event. That alone must never let a second client approve its own draft or silently take over an accepted task. The existing [handoff checks](../../../src/teresis/handoff.py) provide the starting point.

A practical stop control needs two truthful statuses. **No further work will start** is a local guarantee once a pause commits. **The running host has stopped** requires its acknowledgment. If the host is disconnected, say so.

### 4. Give each interface a different amount of the same truth

| Surface | What belongs there |
| --- | --- |
| Agent startup | The active outcome, last supported change, blocker and next step. Omit private examples the client cannot read. |
| A short terminal resume | One next action, current owner, age of evidence, later changes and a way to inspect the receipt. |
| Studio review | Comparable failures, before-and-after drafts, exceptions and a preview of which future tasks a change would affect. |
| Background worker | Only approved event ranges and scoped records needed for one evaluation. A hard spending limit and a stop condition. |
| Maintainer history | Which model received which revision, the action it took, what was checked and what happened later. Recheck current access before showing evidence. |

A user reopening Studio may want a week of changes. A model about to act may need 100 words. Both should agree on the goal revision and the validity of each result. Optimize the size of the view after establishing those facts.

## Lessons for the architecture

| Existing Teresis component | Keep | Add for ongoing work |
| --- | --- | --- |
| [Project](../../../src/teresis/project.py) | Exact scope and consistent reads | An optional goal and a bounded view of changes since the caller last visited. |
| [Handoffs](../../../src/teresis/handoff.py) | Explicit offer, acceptance, artifact identity and independent review | Many linked tasks per goal, progress guarded by revision and an explicit transfer history. |
| [Decisions](../../../src/teresis/decisions.py) | Current support for a task or decision | Cancel invalid follow-ups and withdraw guidance when an underlying premise changes. |
| [Session learning](../../hermes-session-learn.md) and [Dream](../../dream.md) | Human-source checks and a read-only digest | A separate worker for new event ranges, late results and draft proposals. Opening Dream must remain read-only. |
| [Evidence](../../../src/teresis/evidence.py) and [rendering](../../../src/teresis/rendering.py) | Budgets, provenance and omission reasons | A small summary of ongoing work and optional evidence fetched only when needed. |
| [Client grants](../../guide.md#owner-control-which-agents-may-read-or-write-what) | Launcher-controlled identity and scoped reads | A fresh authorization decision when the audience, user, agent or destination changes. |

LangChain's [reference application](https://github.com/langchain-samples/Persistent-Agent) is a useful way to study how an integrated runtime owns tools and recurring work. In this proposal Teresis supplies the portable record that several such runtimes could use. It can preserve a pending action across a crash. It cannot revive a process on a powered-off machine or undo an action a disconnected host has already taken.

## A stronger acceptance test

The user should have to state the goal once, correct a repeated mistake once and approve any expansion of authority explicitly. Measure three costs over time.

- **Repeating yourself.** Of corrections that apply to more than one task, how often did the user have to say the same thing again? Count distinct decisions and include corrected exceptions.
- **Reconstructing progress.** After each switch, count minutes and tool calls until the next supported action. Separate discovery of genuinely new facts from re-reading work another agent already verified.
- **Recovering from a wrong assumption.** After a correction, measure time to withdrawal, stale deliveries, stale writes accepted and tasks that required manual repair.

Pair these with the real goal outcome. Less interaction is a poor result if an agent quietly stops asking necessary questions or abandons difficult tasks. Keep every assigned task in the report, including blocked, never-started and inconclusive work.

[Field guide](README.md) · [Design](../../superpowers/specs/2026-12-14-agent-learning-design.md) · [Performance study](performance.md)
