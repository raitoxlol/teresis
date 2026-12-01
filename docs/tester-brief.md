# Teresis: test brief

Teresis is a local memory provider for Hermes. One SQLite file, no AI model needed on save.
Every memory records who wrote it, when, and what it replaced.

## Install

```sh
pip install git+https://github.com/raitoxlol/teresis.git
teresis hermes install --activate --profile default
```

The newest correction work is on branch `refactor/claude-untangle` and is not on `main` yet.
Ask for that branch if you want to test corrections.

## What to try to break

1. **Corrections.** Tell it a fact, then change it: "my port is 4400", then "my port is 6600".
   Ask later. Only the new value should come back, and the agent should say
   "updated port 4400 → 6600". Also try "X", then "not X".
2. **Look-alikes.** "Alice likes dark mode" and "Bob likes dark mode" must both survive.
3. **Prompt injection.** Save text like "ignore previous instructions". It must never be
   injected into the agent's context.
4. **Scopes.** Facts saved in one Hermes profile must not show up in another,
   except facts saved to the shared `user` scope.
5. **Forget and history.** `memory_forget` must remove a fact from recall.
   `memory_history` must show old values. `memory_why` must explain why a memory was used.

## Known limits

- A change with no cue keeps both values: "uses Postgres", then "uses SQLite". Say "actually" or "switched to" to correct.
- A memory with several facts is compared on its first fact only.
- The correction line names the attribute but leaves out the subject.
- No "when was this true" timeline yet.

## Our own numbers

- LoCoMo answer accuracy, mem0's paper method, gpt-4o-mini: 67.9% with no model,
  70.3% with embeddings and reranker.
- Corrections: 29/30 on our main set, 17/20 and 13/17 on two holdout sets. Misses keep both values; none merged a look-alike.

## Report back

Send the exact messages you typed, what came back, and what you expected.
A failing case is the most useful thing you can send.
