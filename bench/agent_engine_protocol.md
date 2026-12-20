# Agent engine acceptance plan

Frozen before implementation. Keep the production default unchanged until
the safety and quality case is strong. The prior 500 SWE-bench Verified
questions are exposed regression data. Do not tune to them.

## Real repair pilot

Use the latest six non-merge commits on b60f860 matching ^fix (case insensitive)
that change exactly src/teresis/store.py and one tests/test_*.py, with no other
paths. Fix IDs before running a model. Use the parent source and the changed
test file at the child commit. Run that file before editing and on the reference
fix. Report invalid cases separately if the parent passes or reference fails.
Never expose the reference implementation. Use the commit subject and failing
test output. This leaks maintainer clues and simulates a bug report.

A single local qwen2.5:3b attempt per arm per valid task, temperature zero,
seed 7, 8192 context, 512 generated tokens, 180 seconds. One literal unique
replacement in store.py, JSON old/new. Supply a common traceback-local window
when available. Compare no additional context, current native v1 lexical
hybrid, and the replacement engine. Index every top-level function and method
of store.py at the parent. Same five results and 10000 character additional
budget. No tuning or rewriting prompts after grading. Run tests with no network
or access to personal files. Count malformed edits, refusals, timeouts and
regressions as failures. Report individual outcomes, tokens and elapsed time.
This small local model pilot is not a general coding leaderboard.

## Engine

Require deterministic recovery of all acknowledged writes, no partial
transactions, no stale guarded publication, branch-local dependency invalidation,
no silent lost correction after a restart, no duplicate commits after retries,
and exact historical search. Test damaged frames, torn tails and independent
processes. Compare durable runs with the same inputs, I/O policy and hardware.
Report costs of retained history and reopening. Separate lexical, vector and
end-to-end measurements. No default switch on the strength of a speed win.
