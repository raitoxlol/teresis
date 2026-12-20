# A memory engine for work that branches

**Original 0.8 proposal.** The [snapshot index](snapshots.h) now backs the
[opt-in journal](../../docs/agent-engine.md). See the [evaluation](../../bench/agent_engine_results.md)
for what was tested. This design sketch includes ideas beyond the implemented
API, such as automatic query revalidation and history reclamation.

## The operation to build around

An agent investigates a failing job at a pinned revision, hands its work to
another agent and returns tomorrow to publish a fix. Meanwhile the project
moved on. It needs to answer three different questions.

1. What evidence did we have when we made that decision?
2. Which assumptions still hold in the target project?
3. Can we save this result exactly once, even if a response is lost?

Give each task a snapshot and a private branch. A read returns evidence IDs
and a receipt bound to the store, scope, branch, snapshot and session. Record
both observed versions and observed absences. A tool result names its inputs
and the tool version. Commit a result against the receipt. If the target
moved, validate those dependencies under the writer lease. Changes to
unrelated keys can proceed. A changed dependency returns its old and new
value and the affected conclusions. A missing observation cannot protect
against a change. For completeness claims, record the query and recheck it
or conservatively require an unchanged scope.

For example, a test verdict depends on a checkout, test command, environment
and inputs. A green run on a private branch stays useful evidence there.
It cannot become a green run on another checkout by merging a note.

## What to implement next

* **Storage.** Append checksummed transactions to a log. A single commit
  contains the parent revision, facts, dependency edges, a request ID bound
  to the complete request, and the outcome needed for a retry. Publish after
  durability. Reusing an ID for a different request is an error. Replay the
  stored outcome on a retry. This covers memory writes. External actions
  require cooperation from the tool that performs them.
* **Delivery.** Keep a durable outbox for corrections per session. Retry an
  unacknowledged correction with the same sequence number. Require an explicit
  acknowledgment before accepting a dependent write. A fresh session after
  compaction must establish its own read state. An acknowledgment establishes
  delivery, never comprehension.
* **Views.** Use immutable indexed segments and share unchanged bitmap pages
  between views. Intersect visibility, authorized scope and live evidence
  before scoring, including corpus statistics. Make the same selection apply
  to vector search, citations, graph walks and rewind. A user-supplied agent
  name is not authorization. Keep the existing hybrid ranker as a control.
* **Lifetime.** Pin roots for active tasks and retained history. Reclaim
  unreachable segments only after readers release them. Bound sessions,
  receipts and retry history with explicit expiry. Reject expired requests
  instead of treating them as new. Benchmark disk amplification and peak
  writer memory during compaction.

Keep the new format opt-in. Build it from a read-only export and verify a
round trip of keys, evidence and historical queries before offering migration.
Do not overwrite a user's only copy.

## What would justify replacing the current engine?

Run independent agents on fresh, previously unseen work. Freeze the tasks,
revision IDs, model, tools, budgets, stopping rules and grader before changing
ranking. Include a handoff after a real dependency changes, a parallel branch
with a conflicting result, a lost write reply, and a restart. Include unchanged
controls to measure unnecessary refusals. Compare no memory, current Teresis
and the replacement. Grade patches with the projects' tests in isolated
checkouts. Report solves, regressions, stale actions, duplicate writes, tokens,
wall time and cost per passing task. Count timeouts and failed runs.

Separately require randomized replay equivalence, power-loss and corruption
tests, and cross-process races on durable storage. One acknowledged write
lost, cross-scope leak or accepted write on a known stale input blocks rollout.
A lower search latency alone cannot justify switching the default.
