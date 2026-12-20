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

## Results

### 1. Model check: no uncorrected belief in 16,000 operations

All 40 seeds passed. The checker tracks what an agent believes using only the messages it received, then compares that with a plain history. It also caught each fault injected on purpose: a dropped correction, only undercuts or only disputes dropped, repeats, a dropped match and an unguarded write. Rewound rankings matched the recorded IDs and scores exactly.

Two changes after the freeze. The guard also withholds a write that would replace a record the agent has never seen; a two-agent trial showed the original rule allowed that. And the checker itself first mishandled forgotten disputes and the order of entries within one message; both were checker errors, and the engine was not changed for them.

Separately, 6,000 mixed writes and 600 searches produced byte-identical files and identical scores on the engine before and after this change. ASan, UBSan and TSan runs of the native tests were clean.

### 2. Lost updates: eight processes, 400 increments, Btrfs, four runs

| Write | Final count | Time |
| --- | ---: | ---: |
| Plain `add` | 50 to 53 | 2.6 to 2.7 s |
| Guarded `add` | **400** | 2.7 s |

### 3. Cost

p50 / p95 in milliseconds, 4-core x86-64 laptop CPU, 31 GiB RAM, Linux 7.2, Btrfs, warm cache. The machine was in ordinary use.

| 250,000 records | 20 told | 200 told | 2,000 told |
| --- | ---: | ---: | ---: |
| `sync`, nothing committed | 0.010 / 0.012 | 0.010 / 0.013 | 0.010 / 0.011 |
| `sync`, unrelated commit | 0.029 / 0.062 | 0.120 / 0.182 | 0.805 / 1.044 |
| `sync`, a told record changed | 0.028 / 0.075 | 0.137 / 0.276 | 0.741 / 1.044 |
| Re-read every told ID | 0.018 / 0.032 | 0.135 / 0.212 | 1.243 / 1.856 |
| Ask again with `hybrid` | 25.1 / 36.4 | 25.7 / 34.8 | 25.3 / 30.5 |

At 50,000 records `sync` cost about the same, because it depends on what the agent holds and not on the size of the store. **Re-reading told IDs is just as fast**; a briefing's advantage there is the cause, disputes, absent keys and the atomic guard, not speed. A watched question adds one `hybrid` search per sync that follows a commit.

Forty-turn session, one question per turn, characters sent to the model:

| | 50,000 | 250,000 |
| --- | ---: | ---: |
| Matches once, no corrections | 415,416 | 403,309 |
| **Briefing** | **418,422** | **406,134** |
| Everything current, every turn | 8,439,949 | 8,465,841 |

Corrections were rare here: one at 50,000 records and none at 250,000, since the workload's writes are spread over thousands of keys. At 50,000 the uncorrected transcript still carried an outdated record for 19 of 40 turns. This workload does not show how often that happens to real agents.

Rewind rebuilds its index: 393 ms to 1.6 s at 50,000 records and 2.1 to 8.7 s at 250,000. Returning to the latest commit took 8 and 39 ms.

### 4. Models act on corrections

Correct answers out of 40, with answers that repeated the outdated value in brackets.

| Model | Transcript | Changed fact | Conclusion built on it | Unchanged fact |
| --- | --- | ---: | ---: | ---: |
| `qwen2.5:3b` | silent | 0 (40) | 0 (40) | 40 |
| | **briefing** | **37 (0)** | **40 (0)** | **33** |
| | resend | 40 (0) | 39 (0) | 40 |
| `qwen3.5:4b` | silent | 0 (40) | 0 (40) | 40 |
| | **briefing** | **40 (0)** | **40 (0)** | **40** |
| | resend | 40 (0) | 40 (0) | 40 |

With a correction, neither model repeated an outdated value. For the conclusions, REDO and the new value both count as correct; the models said REDO 22 and 17 times. The smaller model paid for it: it answered REDO to seven questions about facts that had not changed, and to three about the changed fact. The notice was not reworded. The silent row is certain to fail by design, since nothing in that transcript mentions the change; it shows what is at stake, not a competitor. These are short generated scenarios with two small models and an explicit instruction about unreliable notes. They do not show how a correction fares deep in a long, busy context.

Raw answers: [`qwen2.5:3b`](results/briefing-qwen2.5-3b.json), [`qwen3.5:4b`](results/briefing-qwen3.5-4b.json). Timings: [cost](results/briefing-cost.json).

### Reproduce

```sh
TERESIS_BUILD_MMAP=1 python -m pip install -e . numpy
for s in 8101 8111 8121 8131; do
  (cd tests && TERESIS_BRIEFING_SEEDS=$s:10 python -m unittest test_mmap_briefing)
done
PYTHONPATH=src python bench/briefing_race.py "$WORK"
PYTHONPATH=src python bench/briefing_models.py --model qwen3.5:4b --out models.json   # local Ollama
PYTHONPATH=src:bench python bench/briefing_cost.py --fixture-dir "$WORK/fixtures" \
  --work-dir "$WORK/store" --seed-dir /dev/shm --out cost.json
```
