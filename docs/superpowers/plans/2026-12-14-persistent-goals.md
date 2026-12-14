# Persistent goals implementation plan

> For agentic workers, follow Superpowers subagent-driven development or executing plans task by task. Track work with checkboxes.

**Goal**
Continue a project responsibility through a change of agent, a late result and a revised brief, with local learning that earns its place in context.

**Architecture**
Use the existing project access boundary and SQLite transactions. Add tables lazily when the owner opts in. Separate work state, evidence, learning and rendering. Hosts keep execution authority.

**Tech stack**
Python 3.10+, SQLite, stdlib, Hermes and MCP adapters, existing Studio assets.

**Spec**
[Persistent goals across agents](../specs/2026-12-14-agent-learning-design.md)

## Implementation record

The [owner guide](../../persistent-goals.md) and [offline example](../../../examples/persistent_goals.py) cover the opt-in product. The [measurements](../../research/agent-learning/performance.md) include the slower intermediate builds, reference and access comparisons, and remaining performance gaps. The checkboxes track engineering work. Independent model trials and general availability remain open.

The full Python run exercised 1,677 tests, with three native integrations skipped on the system interpreter. All three passed separately against a local Hermes checkout. The added two-connection budget reservation test passed in a separate targeted run. All 122 behavior scenarios passed. The example ran from the packaged wheel. The standalone application passed the Chromium Studio workflow. The clean-copy test fixture needed the benchmark modules and registry metadata for five suites, which passed after including those files.

The benchmark version includes the retrieval optimizations. Later hardening covers Unicode queries, source changes, workflow and receipt history. There is no measured model-quality improvement or cross-provider win. The model study needs independent real work, judgments and model configurations. Approved learning remains local, explicit and experimental.

## Global constraints

- No required model download, cloud call or new runtime dependency.
- Default to zero paid background usage.
- Existing clients without a goal retain their current behavior. Recheck scope, client grants, expiry, support and revision on use.
- Use the project design system for Studio, preserve current API defaults and keep Dream read-only.
- Run tests with `PYTHONPATH=src python3 -m unittest` followed by the modules below. Commit each tested change by explicit file path.

## Review focus

- A worker returns after a change of ownership and must not finish another worker's task.
- A late result arrives under two client identities. It counts once.
- A deleted example cannot survive in an approved summary.
- A model update or untrusted model ID cannot select an old policy.
- A common entity must never crowd out a rare explicit link or expose counts outside the project.

## 1. Retrieval work

**Files** · `src/teresis/store.py`, `src/teresis/classical.py`, `tests/test_indexed_reads.py`, `tests/test_retrieval_cost.py`. Public signatures stay unchanged.

- [x] Reproduce the SQLite 3.54 instruction failure and add parity tests for broad inferred and explicit entities. Assert `self.assertEqual(actual, reference)` including order, at 16 and 17 mentions.
- [x] Run `tests.test_indexed_reads tests.test_retrieval_cost`. Confirm the original failure.
- [x] Reduce unnecessary scans, hydration, lexical scoring and rendering work without changing scopes or output. Preserve existing weighting and Unicode behavior.
- [x] Run the indexed reads, packet, entity and recall suites. Compare both output digests and p95 with the [study](../../research/agent-learning/performance.md).
- [x] Commit only retrieval changes and tests.

## 2. Durable goals and handoff

**Files** · `src/teresis/goals.py`, `src/teresis/handoff.py`, `src/teresis/project.py`, `tests/test_goals.py`. Expose `goals.run(project, operation: str, data: dict) -> dict` and `goals.resume(project, limit: int) -> list[dict]`. Use exact scopes and one owner. Link existing offers by digest and keep progress separate.

- [x] Add lifecycle, lost-response, transfer and interrupted update tests. Assert `self.assertEqual(old_result["status"], "historical")` and `self.assertEqual(len(duplicates), 1)` for a repeated receipt.
- [x] Run `tests.test_goals` before adding the module.
- [x] Implement goal revisions, task binding, private progress, release manifests, outcomes and pending follow-ups. A paused or unsupported task cannot be claimed. Require explicit reassignment.
- [x] Run `tests.test_goals tests.test_project tests.test_handoff_decisions` with two stores and changing grants. Verify no extra fields for an unconfigured project.
- [x] Commit the core and tests.

## 3. Local runner and durable events

**Files** · `src/teresis/goal_runner.py`, `tests/test_goal_runner.py`. Use `tick(project, *, source=None) -> dict` and the goal dispatcher. Consume one bounded local receipt batch per pass. Reconcile a lease on restart. No execution of historical tool strings.

- [x] Create a process-restart test with a temporary inbox and repeated notification, a missed interval test with `self.assertEqual(len(catch_up), 1)` and a concurrent spending cap test.
- [x] Run `tests.test_goal_runner` and see missing interfaces.
- [x] Implement due claims, acknowledgments, recovery, stop handling, bounded registered checks and budget reservations.
- [x] Run the runner tests and verify the first owner pause prevents new dispatches.
- [x] Commit the runner and tests.

## 4. Learning and evaluation

**Files** · `src/teresis/learning/`, `tests/test_goal_learning.py`. Use `learning.run(project, goal: dict, operation: str, data: dict) -> dict`, `learning.context(project, goal: dict, *, family: str, model: str, host: str, budget: int) -> dict` and `learning.process(project, goal: dict) -> dict`. Each goal supplies id, revision and status.

- [x] Test one vote across retries, distinct contrasts, evidence deletion, scoped exceptions, failed versus repaired attempts, and policy selection for an unseen version. Assert `self.assertEqual(new_model["variant"], "standard")`.
- [x] Run `tests.test_goal_learning` before creating the package.
- [x] Implement versioned local proposals, evidence links, optional assets, replay, review, retraction, selection and paired trial evaluation. Require 30 independent fresh tasks and a positive paired 95% lower bound. Do not certify a model using untrusted input.
- [x] Verify atomic invalidation, changed conditions, insufficient data and zero-budget behavior. Use synthetic trials for logic tests only.
- [x] Commit the learning package and tests.

## 5. Clients and acceptance

**Files** · `src/teresis/project_cli.py`, `src/teresis/cli.py`, `src/teresis/mcp.py`, `src/teresis/hermes.py`, `src/teresis/ui.py`, `src/teresis/studio/`, `docs/guide.md`, `tests/test_goal_surfaces.py`. Reuse project resume and named clients. Restrict management to owner surfaces.

- [x] Exercise create, report, resume, change, pause and review. Assert `self.assertNotIn("goals", unconfigured_resume)` and verify a denied client receives no title.
- [x] Run `tests.test_goal_surfaces` against the old clients.
- [x] Wire CLI, host adapter, MCP and Studio to the same calls. Provide a runnable multi-day example and instructions for automatic and manual operation.
- [x] Run unit tests and the frozen benchmark against a clean copy. Publish measured values separately from targets. Keep cross-model learning experimental until an independent study of at least 100 switches across two model families.
- [x] Review the complete diff, address findings, and commit only intended changes.
