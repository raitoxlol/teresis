# What an agent session pays

[agent_scale.py](agent_scale.py) loads 256 records per transaction and calls
`checkpoint()` by hand. Agents do neither. The MCP server commits one fact at
a time, never checkpoints and starts a new process per session, so every
launch replayed the whole journal. [agent_fleet.py](agent_fleet.py) measures
that pattern: one fact per commit, 12 to 45 words from a skewed vocabulary,
one clustered 384-dimensional vector each and a tenth of commits revising an
existing key.

v0.8.0 against this change on the same journal bytes, alternating builds, new
process per row. Linux 7.2, Intel Core i5-8259U, 4 cores, 31 GiB RAM, Btrfs,
GCC 16.2, CPython 3.12, warm page cache, on a desktop in normal use.
[Every run](results/agent-fleet.jsonl).

## Opening

| Memories | v0.8.0 | First open, builds the index | Later opens | Memory added by an open |
| ---: | ---: | ---: | ---: | ---: |
| 10,000 | 163–181 ms | 228 ms | 1.2–1.3 ms | 44 → 5 MiB |
| 50,000 | 816–899 ms | 1,056 ms | 2.8–3.8 ms | 206 → 15 MiB |
| 250,000 | 4.7–5.6 s | 5.3 s | 11–18 ms | 1,167 → 61 MiB |

The memory figure is peak resident growth and includes shared pages of the
mapped file. Launching `teresis agent` up to its first `memory_sync` reply,
including Python startup, takes 975 → 141 ms at 50,000 and 4,485 → 151 ms at
250,000 (medians of four launches after the first).

The index costs disk: 47 MB beside a 96 MB journal at 50,000 and 228 MB beside
479 MB at 250,000. The first open is 10 to 30 percent slower than a replay, and
one like it returns after at most 2,048 new revisions.

## Saving

10,000 memories, one shared handle, every write durable before it returns.
Ranges over three runs.

| Workload | v0.8.0 | This change |
| --- | ---: | ---: |
| 1 writer | 154–157 /s | 159–161 /s |
| 8 writers | 150–161 /s | 621–651 /s |
| 32 writers | 156–161 /s | 2,344–2,547 /s |
| 32 writers, median wait | 194 ms | 12–13 ms |
| 1 writer beside 4 busy readers, saves in 5 s | 10–24 | 642–701 |
| Those readers, searches in 5 s | 24,878–27,149 | 23,494–24,827 |

A single writer gains nothing: it is two disk flushes either way. Neither do
separate processes, which still flush one after another. Readers give up a
little so the writer can get in.

## Searching

Search speed is about the same. The work here was to keep results identical.
All 2,400 searches (200 queries, four modes, three sizes) returned the same IDs
and floating-point scores as v0.8.0. A random differential run of 190 histories
with forks, merges, corrections, retries, compaction, reopening and old
revisions compared 726,475 results against v0.8.0 without a difference. It is
not evidence of better recall.

## Reproduce

Build each version with `TERESIS_BUILD_MMAP=1` and put its `_mmap_native*.so`
in its own folder. Build the journal with v0.8.0, then give each version a copy.

```sh
python bench/agent_fleet.py path/to/v080 "$work" 50000 build
for action in open open open query; do
  python bench/agent_fleet.py path/to/new "$work" 50000 "$action"
done
```

`dump` prints IDs and scores for comparison. `writers` and `mixed` add to the
journal, so give every run a fresh copy. v0.8.0 cannot open a copy the new
build has written to from several threads.
