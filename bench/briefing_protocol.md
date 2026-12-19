# Briefings: frozen protocol

Written before the implementation. A *briefing* is one agent's record of what the native store has already told it. It returns new matches once, reports when something it already delivered stops holding, and can refuse a write made on a retracted premise.

## What would make this a failure

- A fact delivered to an agent changes, the agent asks again, and no correction arrives (a **silent stale**). Zero allowed.
- A correction for something that still holds, or the same correction twice. Zero allowed.
- A guarded write that commits although a told record was superseded, became stale or was newly disputed before the commit. Zero allowed, including across processes.
- A rewound store that returns a different ranking or score from the one recorded when that commit was newest. Zero allowed.
- Any change to existing `search`, `hybrid`, `resume` or file bytes for callers that do not use briefings.

## 1. Randomized model check

Compare every `ask`, `look`, `sync` and guarded write against a plain-Python model that keeps the full history and recomputes the answer from scratch. Random revisions, derivation chains, disputes, repairs, checkpoints, reopen from a saved token, and foreign writes from a second handle. Seeds 8101–8140, at least 400 operations each. Any mismatch fails.

## 2. Lost updates across processes

Eight processes each add 1 to a shared keyed counter 50 times: read it, then write the new value. Compare a plain `add` with a guarded write that syncs and retries. Expected final value 400. Report the plain result too; it is the normal behavior of a keyed write, not a bug.

## 3. Cost

At 50,000 and 250,000 records (the existing agentic workload generator), one agent holding 20, 200 and 2,000 told records. Measure p50/p95 of `sync` when nothing changed, when an unrelated record was committed, and when one told record changed. Compare with the two ways to get the same guarantee today: re-fetching every told ID with `get_many`, and asking the question again with `hybrid`. Report characters sent to the model per turn for a 40-turn session: resend everything current each turn, against the briefing. Also report rewind open time, which rebuilds an index and is expected to be slow.

## 4. Do models act on a correction?

The engine can be right and the feature still useless if a model ignores the notice. Use the local models already installed here, `qwen2.5:3b` and `qwen3.5:4b`, temperature 0, seed 7, no network. Forty generated scenarios, seed 80. Each has six facts, two conclusions derived from them, and one later change. Three questions per scenario: the changed fact, the conclusion that depended on it, and an unrelated fact that did not change.

Three transcripts, same question and same wording otherwise:

1. **silent:** facts delivered once, nothing said about the change. This is what plain retrieval leaves in a context when the agent does not ask again.
2. **briefing:** the same, plus the exact text the briefing renders.
3. **resend:** the old facts are removed and every current fact is sent again. An upper bound that costs the most tokens.

Grade by exact value match on the answer. For the dependent conclusion the correct reply is that it needs to be redone, or its correct new value. Report all three questions, including whether corrections damage answers about unchanged facts. Do not reword the notice after seeing these results. If it needs rewording, report both and use a new seed.

## Not claimed

- Change tracking inside a store, validity windows and cascading invalidation exist elsewhere. Cache coherence between agents has been proposed for shared documents ([Token Coherence](https://arxiv.org/abs/2603.15183)). This applies it to individual memories and conclusions within the memory engine.
- The engine knows about recorded revisions, derivations and disputes. It cannot notice a contradiction nobody recorded.
- A guard covers records the agent was told and keys it looked up. A new, relevant, unkeyed record is reported by `sync` for watched questions but does not block a write.
