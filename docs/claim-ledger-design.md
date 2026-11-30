# Claim ledger (design, not built)

Goal: Teresis knows what each memory claims, notices when a new memory corrects an old one, and
says so. No model call on write. Existing behavior stays the same for text it cannot parse.

## Problem today

A memory is a block of text. `remember()` decides "duplicate", "refine" or "new" by comparing word
sets (`store._near_duplicate`). Word sets drop "not", "no" and "don't", so "We do not deploy on
Fridays" merged into "We deploy on Fridays". Only a stable `key` or `replaces=<id>` gives a real
correction, and the agent must think to pass one.

## Design

1. **Claim.** A parsed memory gets one row: `subject`, `attribute`, `value`, `polarity`
   (`+` or `-`), `scope`, `memory_id`. Example: "Kestrel listens on port 6600" →
   `kestrel / port / 6600 / +`. A memory with a `key` (`user.editor`) is a claim with
   `subject.attribute` = the key and `value` = the content.
2. **Events.** Each change to a claim is a row: `asserted`, `confirmed`, `corrected`,
   `retracted`, `expired`, with `at` (when it became true, default: write time),
   `recorded_at` (when Teresis learned it), `memory_id`, `prev_memory_id` and `source`.
3. **Write path.** `remember()` parses the text. If no claim parses, nothing changes. If one
   parses, it looks up the active claim with the same `scope`, `subject` and `attribute`:
   - same value and polarity → `confirmed` (reinforce, as "duplicate" does today);
   - different value or polarity → `corrected`: the old memory is superseded through the existing
     `superseded_by` path, so recall, history, sync and vault already handle it;
   - none → `asserted`.
   Near-duplicate merging never runs across opposite polarity (the fix already on this branch).
4. **Confirmation.** `RememberResult` gains an optional `correction` field (`{"old": ..., "new": ...}`);
   `status` keeps its current values. The Hermes and MCP tools add one line to their reply:
   `updated kestrel.port 4400 → 6600`. This is original concept 6, "corrections that confirm".
5. **Parser.** Rules only, tested case by case. First patterns: `<X>'s <attr> is <v>`,
   `<X> <attr> is <v>`, `<X> (uses|prefers|lives in|listens on port|runs on) <v>`, `X is now Y`,
   leading `no, it's <v>` (corrects the last claim on that subject in the same session), and
   negation via `review.polarity`. Text that matches nothing stays a plain memory.
6. **Derived, not synced.** Claims and events live in 2 new local tables. They are rebuilt from
   `memories` plus the supersession chain on open, import and sync. The sync, vault and export
   formats do not change, and older builds ignore the tables. Only `confirmed` events are
   local-only.
7. **Read path.** `memory_why` shows the claim timeline ("6600 since 30 Nov, was 4400 from
   25 Nov"). `recall(as_of=...)` can use `at` once user-stated dates ("since March") parse; that
   is phase 2.

## What it unlocks later

- Work ledger (concept 5): `outcome` claims on cron and kanban tasks ("last run failed: X").
- Gap memory (concept 7): an `open` event when prefetch finds nothing for a real question.
- Per-person claims (concept 4): `subject` = the turn author in group chats.

## Proof

- New corrections benchmark, 30 cases: value change, negation (not, no, don't, never), "no, it's
  …", keyed and unkeyed, unrelated look-alikes that must not merge. Scored on Teresis before and
  after, and on Holographic.
- Full test suite, plus `bench/locomo.py`, `bench/compare.py` (LongMemEval) and
  `bench/locomo_qa.py` before and after. Scores may not drop.

## Ownership and order

Touches `store.remember()`, which the release owner is changing. Build on a new branch from his
release commit after it lands. Until then: parser, tables and benchmark only, in new files.

## Open questions

- Should a `corrected` claim also hide old conversation snippets (episodes) that state the old
  value? Proposal: yes in prefetch, no in `memory_recall`.
- Parser reach: start narrow (high precision) and grow it from the corrections benchmark misses.
