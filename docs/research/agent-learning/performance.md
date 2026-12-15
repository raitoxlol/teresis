# Where a switch spends time

On a project with 10,000 synthetic memories, MCP spent substantial time following a project name shared by every record. In a separate controlled run, switching off those links cut the median run's p95 from 77.87 to 49.57 ms. Every returned string happened to match. A [small counterexample](../../../tests/test_entities.py) immediately shows what the shortcut loses. Search for the billing service and the fact that its owner is on leave disappears.

The engineering opportunity is to prove when following a link cannot affect the answer. Keep the path that finds the owner's absence. The results compare the original settings with the implemented optimizations.

## Implementation results

The three [optimized runs](measurements/optimized-1.json) ([second](measurements/optimized-2.json), [third](measurements/optimized-3.json)) used an archive of `41c869e` and the frozen script below. The comparison point is `2647f1c`. Medians across runs follow. The later fixes for surrogate-escaped queries, source changes, goal state and the owner interface were outside these timing runs.

| Local path | First request, ms | Warm median, ms | Warm p95, ms | Warm p95 speedup |
| --- | ---: | ---: | ---: | ---: |
| Hermes | 316.33 → 190.89 | 39.43 → 13.07 | 53.21 → 18.54 | 2.87× |
| MCP | 191.74 → 125.46 | 58.72 → 25.00 | 79.95 → 35.23 | 2.27× |

First-request time fell 39.7% and 34.6% respectively. Every warm-up hash, ordered response hash and mean token count matched. The workload includes an empty prefetch for one of ten prompts. The [additional checks](measurements/novel.json) include full packet details, response references, access counts and times. For the frozen prompts, 4,418 access credits agreed. These runs compare local retrieval only.

The first candidate (`5419314`) reached 25.97 and 32.24 ms warm p95 in [three](measurements/candidate-1.json) [initial](measurements/candidate-2.json) [runs](measurements/candidate-3.json). The [next](measurements/recheck-1.json) [three](measurements/recheck-2.json) [runs](measurements/recheck-3.json) on `d1a55c5` after a query plan fix measured 28.70 and 41.55 ms. Both missed the 2× target. Variability on a shared laptop matters. The final change retains only lexical channel scores within a validated visible index, keyed by query hashes and candidate budget. It discards those scores when the visible index changes. The store still reads current records, handles permissions, reranks, renders and applies access credit.

### New prompts and concurrent reads

One paired run of [80 distinct prompts](measurements/novel.py) with no warm-up, shared project and references enabled gave the following p95s. The concurrent run used two synchronized readers of the same database, one per host, with MCP access credit disabled. No writer competed in that run.

| Path | Baseline, ms | `41c869e`, ms | Ratio |
| --- | ---: | ---: | ---: |
| Fresh Hermes prompts | 54.514 | 28.690 | 1.90× |
| Fresh MCP prompts | 97.112 | 41.823 | 2.32× |
| Concurrent Hermes | 141.668 | 85.645 | 1.65× |
| Concurrent MCP | 201.497 | 100.903 | 2.00× rounded |

The 2× goal remains unmet for fresh Hermes prompts and both concurrent measurements before rounding. Response, reference and access hashes agreed in each paired run, including 3,228 credits for the single-reader novel workload. Peak process RSS there rose from 80,080 to 84,756 KiB (+5.8%). The 10,000-row import including record generation measured 2,775 and 2,864 rows/s. The timing includes Python object construction. One pair cannot establish sustained write performance.

### What it costs to add guidance

[The switch fixture](measurements/switch.py) uses two linked guide tasks, one named worker and a preference from two project memories. In [250 alternating pairs](measurements/switch.json) on `f1367fc`, the p95 of each enabled-minus-disabled resume time was **1.35 ms**. Measured separately, enabled p95 was 3.55 ms, disabled was 2.83 ms, and direct context lookup was 1.45 ms. This small fixture met the 2 ms overhead target. The first tick consumed 4.11 ms process CPU. Single observations for scheduling through visible work, steering the brief and the first resume after reopening were 4.07, 0.81 and 3.44 ms. The reopen timing starts after the store opens. No host startup, network, model or human review is included.

The timing logs keep the local commit IDs used to collect them. After integrating past-session search, the corresponding revisions are `968eb38` (first candidate), `e266f6a` (recheck), `6e217a6` (optimized) and `cc0dc78` (switch). To repeat the optimized experiment, substitute `6e217a6` as the source revision in the Bash example below. Use a fresh directory and run `python3 "$scripts/novel.py" 6e217a6` once per mode, with no flag, `--frozen` or `--concurrent`. Run `PYTHONPATH=src python3 docs/research/agent-learning/measurements/switch.py` from a checkout containing persistent goals. Each fixture uses disposable databases.

The larger study of at least 100 independent switches across two model families has not been run. No provider comparison, improvement in first-action quality or model-side cost reduction follows from these results.

### Finding a failed check in a full release

The [continuation fixture](measurements/continuation.py) puts one failing check last in a manifest of 1,000 checks. The worker owns the final task. Each timed response must show the 36 px overflow and omit the submission prompt. In the [local run](measurements/continuation.json) with 100 tasks, 250 warm requests per adapter gave **7.33 ms p95** for the in-process MCP report and **2.34 ms p95** for the shorter Hermes continuation. They deliver different amounts of context. The measurements exclude process startup, transport, running the checks, inference and review.

Run `PYTHONPATH=src python3 docs/research/agent-learning/measurements/continuation.py` to repeat both the two-task and 100-task cases. One separate warm-up counts SQL statements. The switch reads the highest-priority registered check through an index maintained on each result. The inbox reuses content validation only for identical input fingerprints. Permission, expiry, task support, ownership and workflow checks still run on every read.

## Baseline on 14 December 2026

Measured [source revision 2647f1c](https://github.com/raitoxlol/teresis/tree/2647f1c878bb5b6e9856659cde90772673517cdf) from a clean archive. This was the main branch snapshot available locally. The design was written on the 0.7 release branch. The timed paths are local Hermes prefetch and the in-process MCP tool call. They exclude agent startup, the stdio transport, inference, network, human review and the time until a useful first action. These are different contracts with different content budgets.

| Path | First request, ms | Warm median, ms | Warm p95, ms | Mean estimated tokens | Budget |
| --- | ---: | ---: | ---: | ---: | ---: |
| Hermes `prefetch` | 316.33 | 39.43 | 53.21 | 443.7 | 1,500 |
| MCP `memory_context` | 191.74 | 58.72 | 79.95 | 1,184.0 | 1,200 |

Each latency is the median of the corresponding statistics in [run 1](measurements/run-1.json), [run 2](measurements/run-2.json) and [run 3](measurements/run-3.json). The warm p95 ranges were 50.37–54.79 ms and 69.14–82.45 ms respectively. Do not divide these numbers to rank hosts. The existing [retrieval benchmarks](../../benchmarks.md) also time different work.

- Linux x86-64, Intel Core i5-8259U, Python 3.14.8, SQLite 3.54.0. Shared machine, ordinary scheduling. No optional embedding model or reranker. Random seed 110, Python hash seed 42, Japan time, fixed store clock.
- Each process imported 10,000 short English records into a temporary store. Each has the name Atlas and five sampled terms. Forty percent are episodes, with equal shares of facts, lessons and preferences among the rest. Repetition makes this a stress test for broad matches.
- Open a fresh store for each path. The first request excludes database creation and provider initialization. File pages may already be warm. Next run all ten prompts once, then time 100 calls in the same cyclic order. Use the nearest rank for p95. Profile another ten calls outside the measurements.
- Hermes uses turn capture and its standard prefetch budget. MCP uses the unqualified local server in a project scope. Access credit can change rankings across repeated reads. Compare the full ordered sequence of output hashes within each path. Both sequences repeated across all three processes and a separate check of the cleaned-up script. This checks text stability. A release test must also compare references and database effects.
- These figures describe one repeated workload. They do not establish production latency, answer quality, end-to-end switch time or a speedup against any provider.

## A controlled experiment with two existing options

The [control script](measurements/ablate.py) copies a fresh imported database for each variant. Each receives the same query sequence and independent access history. It randomizes the order of variants at every step and repeats the process with three seeds. Results are medians across the [three runs](measurements/controls.json).

| MCP variant | Warm median, ms | Warm p95, ms | Changed responses per 100 in each run |
| --- | ---: | ---: | ---: |
| Defaults | 58.78 | 77.87 | 0 |
| Set `entity_hop` to zero | 37.16 | 49.57 | 0 |
| Skip optional background | 45.53 | 61.95 | 40 |
| Both switches | 24.54 | 35.96 | 40 |

The fastest row changes the product. A task-only caller can already opt out of background records with `include_background=false`. This is a useful user option when unrelated context is undesirable. It cannot establish a compatible performance improvement. The entity suite passed all 14 tests on this revision, including the pair that demonstrates the loss of the linked fact with hops disabled.

## Reproduce from a checkout

Use a checkout with the revision above available locally. Run in Bash from the repository root. All databases contain synthetic data. The scripts write only to temporary working directories and standard output. They need Python and SQLite with the extensions used by Teresis.

```bash
set -eu
scripts="$PWD/docs/research/agent-learning/measurements"
work=$(mktemp -d)
git archive 2647f1c878bb5b6e9856659cde90772673517cdf src/teresis tests/test_entities.py |
  tar -xf - -C "$work"
export PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=42 TZ=Asia/Tokyo
export ROWS=10000 RUNS=100 PYTHONPATH="$work/src"
for run in 1 2 3
do
  mkdir "$work/$run"
  (cd "$work/$run" && python3 "$scripts/measure.py" > run.json)
done
(cd "$work" && python3 "$scripts/ablate.py" > controls.jsonl)
(cd "$work" && python3 -m unittest discover -s tests -p test_entities.py)
printf 'Results in %s\n' "$work"
```

[The measurement script](measurements/measure.py) refuses to overwrite existing profiles. The control script prints one JSON object per run. The checked-in file wraps them in a JSON array. Run again from an archive of the candidate revision with a fresh directory. Interleave baseline and candidate processes for reliable comparisons. Compare input shapes and output digests before interpreting times.

## What to optimize first

These are experiments. The [Hermes](measurements/hermes-profile.txt) and [MCP](measurements/mcp-profile.txt) profiles come from the final original run. Function timings include profiling overhead and nested calls overlap. The driver was reformatted for publication, so its line numbers can differ.

### 1. Eliminate unproductive entity expansion

In MCP, `_expand_entities` consumed 335 of 1,047 profiled milliseconds in `context` over ten calls. [The implementation](../../../src/teresis/store.py) reads the allowed links for keys found in top matches, counts mentions, then computes the best contribution per candidate. It correctly ignores counts from other scopes.

For an inferred link with nonnegative scores and weights, the contribution is at most

```text
anchor score × entity_hop / log2(max(2, readable mentions))
```

The current cutoff is 5% of the top score. With the default 0.2 weight and anchor no greater than the top score, more than 16 readable mentions puts this upper bound strictly below the cutoff for a positive top score. **At 16 the bound equals the cutoff. Keep ties.** Explicit links have a different formula and always need separate handling.

Try obtaining scoped counts and explicit flags without materializing every link in Python. Skip only inferred links that provably cannot qualify. Check custom weights, a mix of explicit and inferred links, correction chains, tied anchors, expiration and the exact readable population. Preserve link order where the winning explanation depends on ties. For sparse keys a second SQL pass may cost more than it saves. Measure both shapes. Never use database-wide popularity to optimize a scoped read.

### 2. Reduce context packing work

MCP spent 260 profiled milliseconds in `fill` and called [`recorded_line`](../../../src/teresis/rendering.py) 2,231 times in ten requests. Some rows fail to fit only after formatting. Try a safe lower bound on the next line including required punctuation, heading and citation. Stop an entire scan only when no remaining record can fit. A long rejected row may be followed by a short valid one.

Measure how many rows enter each stage, how many pass support and attribution checks and how many fit. Preserve the order of pins, corrections, linked parents, background rows and access credit. Never trim off a condition or reuse a rendered line across visibility changes.

### 3. Reduce repeated scoring work in Hermes

[Hermes packet assembly](../../../src/teresis/evidence.py) reserves room for conversation. Its two searches per request have different eligible records. In ten calls, `_rank_once` took 572 of 720 profiled milliseconds, including 252 in indexed lexical ranking and 103 in trigram search.

Share normalized query work where identical. Investigate compact per-scope postings for frequently requested ASCII trigrams, bounded by memory and invalidated with the existing index. Preserve exact substring membership, deduplication, overlap cutoffs, row order and the native Unicode path. Keep [lexical statistics](../../../src/teresis/classical.py) separate for each eligible corpus. A single merged search can starve one section or change its scores.

Inspect the cost of loading full winning rows. Delay decoding optional metadata only where ranking and correctness permit it. Access, time boosts, corrections, strength, answer type and support can all alter the result. A query-only cache is unsafe even when no user edited a memory.

## Release criteria worth enforcing

Aim to halve warm p95 on both paths and reduce first-query medians by 30% against a same-machine baseline. Measure startup through first answer too, so moving work into initialization cannot win. The adaptive selector should add less than 2 ms at p95 on top of the optimized path. These are proposed targets.

| Challenge | What would invalidate a claimed win |
| --- | --- |
| Fresh queries, typos, Unicode and rare entities at 1k, 10k and 50k records | Only repeated English queries improve, rankings change, or the fallback path deteriorates. Include sizes around the 25k index limit. |
| Tight budgets, pinned rows, superseded values and long citations | Different rendered text, reference order, omissions, access counts or explanation in compatibility mode. |
| A concurrent writer, expiry, correction, grant removal and hard deletion | Any stale delivery on a later snapshot. Run once with the background worker paused and once during publication. |
| Sustained writes with learning on | Report throughput, lock waits, memory, disk growth, work queued and end-to-end p95. Investigate a write loss above 5% or peak memory growth above 10%. |
| New task and model | More corrections, missed exceptions, repeated failed actions or higher total cost per verified completion. Use the [paired trial protocol](context.md). |

Count empty answers, errors, timeouts and degraded fallbacks. Publish raw samples, code revisions and the checks that failed. A switch ends when the next agent takes a useful action. An improvement in local retrieval is only one part of that elapsed time.

[Field guide](README.md) · [Design](../../superpowers/specs/2026-12-14-agent-learning-design.md)
