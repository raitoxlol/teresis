# Agent engine evaluation

These are the initial results before mapped vectors and compaction. See
the [follow-up evaluation](agent_followup.md) for the current build.

The [C++ agent journal](../docs/agent-engine.md) is opt-in. Keep the current
defaults. The [frozen plan](agent_engine_protocol.md) separates finding
evidence, using it to repair code and safely publishing work.

## File localization

On all 500 exposed SWE-bench Verified issues the journal's expanded ranker
returned the same five paths in the same order as the shipping native engine.
The first result was a changed file in 130 cases. At least one changed file
appeared in the first five in 313 cases, and all changed files appeared
in 277. The original BM25-only prototype scored 142, 286 and 246 respectively.
Every journal ranking, including IDs and scores, survived checkpoint, close,
reopen and reverse replay.

The [original protocol](snapshots/protocol.md) fixes the inputs and scoring.
This run wrote one transaction per changed checkout, keyed by path. It
compared against the recorded v1 lists. It exercises the shared ranker with
different storage, including within-view term frequencies. These cases are
regression tests. They cannot establish generalization or autonomous solves.
[Raw paths and scores](snapshots/journal.jsonl.gz).

## Historical repairs

**No arm fixed a bug in this pilot.** Five frozen cases failed on the
parent and passed the reference tests. The sixth, daa43c4, passed on the
parent too. It is reported separately. Four of the five remaining fixes
involve expiry behavior in the same module. Do not extrapolate to other work.

| Context | Passed | Invalid edits | Failed tests | Timeout | Prompt / generated tokens | Elapsed seconds |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| No retrieval | 0/5 | 5 | 0 | 0 | 1,274 / 197 | 79.5 |
| Native v1 | 0/5 | 3 | 1 | 1 | 10,209 / 689* | 736.2 |
| Agent journal | 0/5 | 4 | 1 | 0 | 12,208 / 356 | 382.0 |

\* Ollama did not return token counts for the timeout. The timeout applies
to the model request. Per-attempt wall time includes retrieval and grading.
The local model ran while other builds and tests were active. The arms ran in
fixed order and prompt caching can favor later calls. These times do not
compare engine speed.

Each attempt proposed one exact replacement. Invalid JSON, nonunique
text and unchanged edits fail. Only two edits were applicable and both
failed their test file. This is evidence of a limitation of this model
and edit interface. It does not measure a full coding agent with tool calls,
iteration, handoffs or replanning. No prompt changes or model retries after
grading. The pilot used the journal's plain BM25 path, before the expanded
ranker was connected. The model had no access to reference source changes.
Tests ran in a disposable Bubblewrap environment with no network and
read-only project files. [Individual attempts](results/agent-repair.jsonl).

## Recovery and concurrency

Tests include all byte cuts in a final two-record transaction, damaged headers,
payloads and markers, an interrupted process with ten acknowledged transactions,
a four-process 48-increment race, repeated publications after dropped replies,
and corrections across server restarts. The native stress test uses four
shared-handle readers during 50 changes across two handles. The snapshot
oracle exercises 2,400 searches. A second test compares 50 expanded queries
to v1 before and after reopening. ASan/UBSan and TSan reported no errors
on the local agent tests. Process death and truncation are not physical
power-loss tests.

## Scale

The benchmark uses the existing agentic generator with seed 20260419,
384-dimensional inputs and all 300 queries at each size. It isolates search
and storage. Both stores receive the same text, one vector per record and
identical keys, with synthetic unique keys for unkeyed episodes. To isolate
the common API, generated session and dependency fields are omitted in both
arms. This does not replay the mixed operations in the broader suite.
We time reading ten full records. V1 requires a separate get_many. Its
ranker includes key terms, while the journal indexes content. Dense fusion
policies also differ. All 100 labeled needle queries have a synthetic vector
near the target. They check wiring and cannot substitute for the real tasks.

Both stores were populated on tmpfs, copied to Btrfs and flushed before
timing. Bulk loading is excluded. V1 has no corresponding batch API. The
journal loads up to 256 rows per import transaction, flushing earlier on
repeated keys. The serial measurement pass runs 50k v1, 50k journal, 250k
journal and 250k v1. Each process opens a checkpointed store, runs the queries
then commits 100 individual keyed updates with normal durability. A Python
test run overlapped the initial pass. The second pass started from copies
of the same checkpointed prefixes after the tests completed. Peak RSS includes Python and recovery. Warm page
cache, one pass, Linux 7.2, Intel Core i5-8259U, 4 cores, 31 GiB RAM,
Btrfs, GCC 16.2, CPython 3.12.14. Checkpoints ran under heavier background
load during preparation. Their times are [recorded separately](results/agent-checkpoints.jsonl).

Search and commit latency in milliseconds, **p50 / p95**. The v1 lexical
and hybrid calls include expansion. Compare them to the corresponding
expanded rows. Plain BM25 is a different ranking policy. Every mode found
all 100 labeled needles at ten at both sizes.

| Operation | 50k v1 | 50k journal | 250k v1 | 250k journal |
| --- | ---: | ---: | ---: | ---: |
| Expanded lexical | 4.43 / 6.89 | 6.49 / 11.94 | 8.93 / 15.66 | 16.49 / 26.21 |
| Vector | 2.31 / 3.44 | 1.74 / 2.09 | 13.04 / 14.46 | 8.76 / 10.28 |
| Expanded hybrid | 7.55 / 11.08 | 7.71 / 10.77 | 22.52 / 26.88 | 25.75 / 35.23 |
| Plain BM25 | — | 0.54 / 1.26 | — | 2.70 / 5.80 |
| Plain BM25 + vector | — | 2.29 / 3.25 | — | 11.21 / 14.88 |
| Durable update | 6.49 / 8.89 | 6.20 / 6.74 | 6.14 / 11.92 | 6.34 / 7.00 |
| Open once, ms | 8.3 | 552.5 | 39.7 | 2,789.4 |
| Peak RSS, MiB | 125.6 | 275.4 | 472.2 | 1,202.9 |
| File after checkpoint, decimal MB | 88.5 | 137.7 | 444.3 | 690.7 |

The journal's contiguous packed vectors and bounded heap performed well.
Expanded text search still costs more. The first implementation materialized
every visible posting just to count documents for each candidate stem.
Counting the union of visible spelling masks and decoding frequencies only
for scoring reduced observed median journal lexical latency from 16.82 to
6.49 ms at 50k and 74.31 to 16.49 ms at 250k. V1 also varied across runs.
[First pass](results/agent-scale-before.jsonl) and [second pass](results/agent-scale.jsonl)
include p99 and mean times. These single runs cannot isolate the exact speedup.

The biggest costs are recovery and memory. The journal still replays
transactions, repacks source vectors and rebuilds document, dependency,
branch and retry state. Peak RSS includes the mapped journal during recovery.
File size includes original float vectors and appended term checkpoints.
The [follow-up](agent_followup.md) adds explicit retention and mapped vector recovery.

## Reproduce

Use a full Git checkout on Linux and a fresh Python 3.12 environment. Set
the work directory on the filesystem being measured. The scale run also
needs at least 600 MB of free space on /dev/shm. Each measurement modifies
its store. Use a fresh directory for a repeat.

```sh
TERESIS_BUILD_MMAP=1 python -m pip install . numpy pyarrow==26.0.1
work=$(mktemp -d ./replay.XXXXXXXX)
for scale in 50000 250000; do
  for engine in v1 agent; do
    python bench/agent_scale.py "$work" "$scale" "$engine" prepare
    python bench/agent_scale.py "$work" "$scale" "$engine" checkpoint
  done
done
for spec in '50000 v1' '50000 agent' '250000 agent' '250000 v1'; do
  python bench/agent_scale.py "$work" $spec measure
done
```

For issue localization, use recent Git with partial clone support and
network access during preparation. To grade saved rows alone, skip the
first two commands and decompress the checked-in journal rows.

```sh
python bench/snapshots/prepare.py "$work"
python bench/snapshots/journal.py "$work" "$work" "$work/ranks.jsonl"
gzip -dc bench/snapshots/journal.jsonl.gz > "$work/saved.jsonl"
python bench/snapshots/journal.py "$work" "$work" "$work/saved.jsonl" --grade
```

For the repair pilot, install Bubblewrap, prlimit and system Python at
/usr/bin/python. Start local Ollama with qwen2.5:3b available. The first
command verifies parents and reference fixes without a model. The second
makes the model calls. The recorded pilot predates integration of the v1
tokenizer with the journal. Replaying retrieval with the final
wheel produced identical prompt excerpts
to the original ASCII index on all five valid cases. Model versions, prompt
caching and machine load can change results.

```sh
python bench/agent_repair.py --check
python bench/agent_repair.py
```
