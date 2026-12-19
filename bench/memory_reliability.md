# Memory reliability baseline

This follow-up to #138 measures quality and recovery, not speed. No engine, ranking or durability changes. Baseline: `b60f860`, Linux x86-64 (Intel Core i5-8259U, 8 logical CPUs, 31.1 GiB RAM). History and evidence replays used tmpfs; fault trials used Btrfs.

## Frozen lifetime replay

Eight synthetic histories, each with 4,428 writes, scored at days 1, 30, 180 and 365. Ground truth comes from the event stream, not retrieval. The same queries check exact ranked-score parity on a live control and a checkpointed, reopened reader, plus retired-hit exclusion and keyed head/resume correctness. The live control shares the same engine and may share its bugs. Two-source retrieval is not multi-hop reasoning. Words are whitespace counts, not model tokens.

- Opaque keys: **4,096 queries, zero invariant failures**. Day 365 literal recall@1 was 100%; paraphrase recall@1 was 16.7%, recall@5 83.3%. Both sources were retrieved in the top ten for 95.8% of day-30 questions and 100% at day 365.
- None of the **256 unanswerable queries** returned an empty top ten. This measures unfiltered lexical retrieval, not whether an agent would abstain. The named-key control also had zero invariant failures and the same paraphrase/empty-result scores; named keys can supply searchable hints, so opaque keys are the primary result.
- Separate **1,000,148-write** history: **512 queries, zero invariant failures**. One seed, not a statistical estimate. Repeated templates and a small fact vocabulary do not represent a real year of agent activity.

```bash
export PYTHONPATH=src
WORK=$(mktemp -d)
DIGEST=$(python bench/memory_lifetime.py freeze "$WORK/plan" --opaque-keys \
  --seeds 617 1931 8117 3793 4079 2591 6733 9403 --per-day 12)
python bench/memory_lifetime.py run "$WORK/plan" --sha256 "$DIGEST" --work "$WORK" --out "$WORK/lifetime.json"
SOAK=$(python bench/memory_lifetime.py freeze "$WORK/soak" --opaque-keys --seeds 825113 --per-day 2740)
python bench/memory_lifetime.py run "$WORK/soak" --sha256 "$SOAK" --work "$WORK" --out "$WORK/soak.json"
```

Plan hashes (SHA-256): opaque `c71e18996c1c0af5d786e757bdf9cd9c44a322bf6a1905d93152dc57d781ebf1`; named control (omit `--opaque-keys`) `efb9876ed4179dc773702c51ba482ea1a8530f1cadf4e8829768a2cb0f3d6b67`; soak `fa255ac58fa606f13eb4e2cf13b5a5434619813fc288dee84dbe5294aa590bac`. Raw rankings, failures and per-day metrics are written to JSON. Intervals resample whole seed histories and are omitted for fewer than five seeds. These plans are public and reproducible, not blind holdouts.

## Paired evidence retrieval

LoCoMo10: 1,536 questions across ten conversations, identical turn units and judgments, lexical-only, no answer generation. Native vs FTS5 recall@10 (mean evidence fraction) **64.25% vs 62.23%**, paired difference **+2.02 percentage points** (95% conversation-cluster bootstrap interval **+1.29 to +3.02**). nDCG@10 **0.5104 vs 0.4860**. Conversations 5–9: recall@10 **62.92% vs 60.84%**. Eight questions had at least one gold ID missing from the indexed units; retained in the denominator and flagged in the raw output. Tokenizers and ranking implementations differ; this is not a timing or durability comparison. Ten clusters give limited inference, and the split is not a new unseen dataset.

```bash
TZ=UTC python bench/memory_evidence.py locomo /path/to/locomo10.json \
  --work "$WORK" --out "$WORK/locomo.json"
```

Fixture SHA-256: `79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4`. The LongMemEval adapter was exercised on a tiny fixture only, not scored on the external corpus. BEAM and MemoryAgentBench were not run. Existing RULER and hybrid LoCoMo protocols are separate. Native v1 does not provide scoped authorization or a forget API; the separate product-level `bench/integrity.py --system teresis` run found 0/3 scope leaks and passed 4/4 forget scenarios. Those are not native v1 results or general security guarantees.

## Recovery faults

```bash
c++ -std=c++20 -O2 -Wall -Wextra -Werror -pthread -I native \
  bench/memory_faults.cpp native/engine.cpp -Wl,--wrap=pwrite,--wrap=fdatasync \
  -o "$WORK/memory_faults"
"$WORK/memory_faults" /path/to/scratch/on/disk
```

**13/13 cases passed**: short writes and ENOSPC, injected sync EIO, process kills around append/checkpoint sync and after acknowledgment, all proper prefixes of a sample final frame, a marker with damaged payload, and corrupt-index fallback versus committed-log rejection. The harness checks an existing reader, an opened recovery handle and continued writes where applicable. A full frame may survive even without an acknowledgment. Linker wrappers affect only the Linux test binary. These are process faults and constructed file images, not physical power-loss tests, filesystem-wide exhaustion or a model of arbitrary device reordering.
