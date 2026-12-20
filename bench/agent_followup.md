# Mapped recovery, retention and combined search

The [protocol](multistep_protocol.md) and [repair list](multistep_tasks.txt)
were committed before implementation. All three search modes used the same
module and question. The test changes and reference edits stayed out of the
index. Keep embeddings optional.

## Reopening a journal

Each figure is the median of three warm opens in fresh processes. Times are
milliseconds. Peak resident memory includes Python, mapped pages and native
state during open. Disk sizes use decimal MB.

| Records | Version | Open ms | Peak MiB | File MB |
| ---: | --- | ---: | ---: | ---: |
| 50,000 | Previous journal | 983.80 | 275.60 | 137.68 |
| 50,000 | Mapped vectors | 338.97 | 277.20 | 157.28 |
| 50,000 | Mapped vectors with page release | 379.56 | 166.99 | 157.28 |
| 250,000 | Previous journal | 4369.08 | 1202.79 | 690.66 |
| 250,000 | Mapped vectors | 1665.52 | 1216.81 | 788.66 |
| 250,000 | Mapped vectors with page release | 1751.94 | 662.11 | 788.66 |

The first change stores each packed vector and inverse norm alongside
the postings. A reopened reader skips decoding and repacking the original
floats. It retains pointers to the checked, immutable vector bytes.
The second change lets the OS release complete command pages after validation
and again after decoding. This trades some reopen time for a lower peak.
A file with mostly sub-page commands may see less benefit. The journal
still verifies every frame and rebuilds in-memory state. The previous
journal is PR head 4e4f036, distinct from the shipping v1 native store.
V1 still opens much faster in the [initial measurements](agent_engine_results.md).

The same uncheckpointed bytes fed both versions. Creating a checkpoint once
took 171.13 vs 151.87 ms at 50k and 761.72 vs 804.00 ms at 250k, previous
then new. Additional vectors cost 98 MB at 250k. At each size a separate comparison process
checked the full 300-query workload at revision 1 and latest across vector,
expanded text and expanded hybrid search. All 3,600 lists of ten IDs and
scores matched across implementations. Revision 1 is a small import batch.

[Initial paired measurements](results/agent-recovery.jsonl) alternate
versions, previous first at 50k and new first at 250k.
[Page release](results/agent-pages.jsonl) ran subsequently on the same
new checkpoints. The model, tests and builds overlapped portions of these
runs. The variation between opens is significant. These are development
measurements with warm filesystem caches. There is no cold boot measurement.
Hardware was a four-core Intel Core i5-8259U with 31 GiB RAM running Linux
7.2 on Btrfs, GCC 16.2 and CPython 3.12.14.

## Retention under repeated edits

With seed 20260419, both journals received 500 durable batches of ten edits
across 100 keys, each with roughly 1 KiB of text and a 384-dimensional vector.
Every 100 batches the second journal kept the last 20 revisions. All 100
retained views across the five passes matched full history on IDs, scores
and contents for a hybrid query returning up to 100 records. The final
journal occupied 1,037,666 bytes versus 13,814,850 with full history.
The five maintenance passes took 24.95 to 126.73 ms including reopen.

This workload favors reclamation. It repeatedly overwrites the same keys.
Forks, active evidence and retained retry outcomes pin data. Even here the
compacted file grew from 1,027,207 bytes at the first pass as request IDs
accumulated. See [raw results](results/agent-retention.jsonl) and the
[retention contract](../docs/agent-engine.md#limit-revision-history).

## Five historical repairs

All five changed test files failed on the parent and passed on the reference
fix. The table gives the first retrieved window overlapping a changed line.
A dash means no overlap in five windows.

| Parent module | Fix | Expanded text | Vector | Combined |
| --- | --- | ---: | ---: | ---: |
| sync | 04bc9d4 | 1 | 2 | 2 |
| store | 8fa436a | 2 | 1 | 1 |
| threats | 6b2ec89 | 1 | 3 | 1 |
| hermes | 55d3b7f | 1 | — | 4 |
| provenance | 76645f9 | — | 5 | — |

Each system hit four out of five within five. Expanded text led at rank
one with three hits, combined search had two and vectors had one.
Combined search promoted the right section of store.py and demoted the
right section of hermes.py. Only the vector arm hit provenance.py.
One module had just three windows. These are small, heavily assisted cases.

The two-turn agent ran against the existing native equal-weight rank
fusion in 4e4f036 with explicitly supplied local all-minilm vectors.
The new MCP and Python paths automate encoding and use that same ranker.
Ollama served all-minilm (1b226e2802db) and qwen2.5:3b (357c53fb659c).
A 24-line window can exceed the embedding model's context. Ollama can
truncate it. Only the first 3000 characters of the numbered hits reached
the edit model. The five-hit measure can include windows beyond this limit.
The model saw the changed module name, commit subject and test failure
excerpt. Tracebacks may contain line numbers and test timing can vary.
Grading covers one changed test file per case. Assume training overlap is
possible. The model could choose one displayed edit and ask for another
search after feedback. It had no shell access or unrestricted tools.

**Neither arm solved a repair.** Eleven edits applied and each failed its
test file. Seven more were invalid. An HTTP error stopped the first text
case on turn one. It stays in the denominator. No model calls were rerun.

| Context | Passed cases | Calls | Invalid edits | Failed tests | HTTP errors | Prompt / generated tokens |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Expanded text | 0/5 | 9 | 2 | 6 | 1 | 10,882 / 698 |
| Combined | 0/5 | 10 | 5 | 5 | 0 | 13,516 / 765 |

The failed HTTP call reported no tokens. The [individual turns](results/agent-multistep.jsonl)
include time spent generating and checking an edit. Retrieval, indexing and
prompt construction are outside that timer. The experiment supports no claim
that fusion improves repairs. The final build also reproduced every saved
path, ID and score on the earlier 500-issue localization regression.

## Reproduce

Use Linux with a full checkout, Python 3.12 and a working native build.
Build the pre-change wheel in a separate environment from a Git archive.
The scale fixture uses /dev/shm during preparation. Keep the work directory
on the disk you want to measure. The two runs below use the previous and
final versions. The intermediate measurement is retained in the raw data.

```sh
work=$(mktemp -d "$PWD/recovery.XXXXXXXX")
mkdir "$work/base" "$work/old" "$work/new"
git archive 4e4f036 | tar -x -C "$work/base"
python3.12 -m venv "$work/old-env"
python3.12 -m venv "$work/new-env"
old="$work/old-env/bin/python"
new="$work/new-env/bin/python"
TERESIS_BUILD_MMAP=1 "$old" -m pip install "$work/base" numpy
TERESIS_BUILD_MMAP=1 "$new" -m pip install . numpy
for n in 50000 250000; do
  "$old" bench/agent_scale.py "$work" "$n" agent prepare
  for backend in old new; do
    cp "$work/$n.agent" "$work/$backend/$n.agent"
    sync "$work/$backend/$n.agent"
  done
  for action in checkpoint open open open compare; do
    "$old" bench/agent_recovery.py "$work" "$n" old "$action"
    "$new" bench/agent_recovery.py "$work" "$n" new "$action"
  done
done
"$new" bench/agent_retention.py "$work"
```

For the repair run, install Bubblewrap, prlimit and /usr/bin/python.
Start local Ollama with both models available. Check the cases without
model calls, grade retrieval alone or run the full loop in a new evaluation.

```sh
"$new" bench/multistep.py --check
"$new" bench/multistep.py --rank-only
"$new" bench/multistep.py
```
