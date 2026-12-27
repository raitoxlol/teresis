# Native cutover measurements for the 0.9.0 candidate

These comparisons isolate two C++ operations. The first measures an agent
editing one key and explicitly saving an incremental index. The second
measures partial words through the separate mmap engine. Neither measures
the time to migrate a database.

## Performance

On Linux x86-64 in Boat, we pinned CPython 3.12.3 to one CPU and ran the
same [script](native_cutover.py) on disk in baseline, candidate, candidate,
baseline order. Each build had its own native extension. The baseline used
the runtime at 02d6d3e0 with updated version metadata. The candidate
included the two optimizations and the new journal verifier. The separate
conversation rule below was added afterward. The table gives both process
medians per build. Setup and final verification are outside the timer.

| Operation | Earlier build | Candidate |
|---|---:|---:|
| Observe, read, publish and checkpoint one change among 75,000 keys, 31 trials | 49.31, 52.58 ms | 2.86, 3.35 ms |
| Partial word, first five perfect matches by record 33 of 30,000 | 2,220, 2,227 µs | 13.2, 8.4 µs |
| Same search, five matches at the very end | 2,215, 2,132 µs | 1,991, 1,571 µs |
| Same search, no matches | 2,102, 2,128 µs | 2,044, 1,892 µs |

The first checkpoint still builds the whole index. The partial-word shortcut
only stops once no later record can improve the best five. Misses and late
matches still scan the file. Small full-scan differences vary with the host.
Each search result was checked against expected IDs. Each journal was reopened,
verified and checked for all 31 updated values.

To repeat, use the same compiler and build options for both extensions.
Set `PYTHONPATH` to each build's source directory and run
`taskset -c 2 python bench/native_cutover.py` on an available Linux CPU.
Use an otherwise quiet machine and a local disk for the temporary directory.

## Conversation retrieval

With `speaker_first=True`, a question mentioning both “I” and “you” now
keeps the ordinary reply order. In a [replay](reasoning/speaker_replay.py)
of saved LongMemEval windows, using 10 excerpts and 4,096 bytes, the
number containing all labeled evidence changed as follows.

| Set | Earlier | Candidate | Gained | Lost |
|---|---:|---:|---:|---:|
| S | 332/470 | 376/470 | 46 | 2 |
| M | 281/470 | 322/470 | 46 | 5 |

Requiring every source to be present in full gave 320 → 324 on S and
275 → 274 on M. Both sets use the same questions and informed development.
This replays stored rankings with the C++ speaker rule. It does not measure
model answer accuracy or change the default search mode. Run
`python -m bench.reasoning.speaker_replay DIR` with the pinned `DIR/lme`
input from the [reasoning study](reasoning/README.md).

For startup and complete sessions, see the [separate Blood trial](../experiments/blood/SESSION_BENCHMARKS.md#v090-candidate--reopening-a-saved-index).

## Python clients of the private journal

The baseline here is the earlier native 0.9.0 candidate at `a59c7fcd`.
These tests measure individual client operations on Linux x86-64 in Boat.
They do not predict the time a language model takes to answer.

Run [journal_clients.py](journal_clients.py) with each installed CPython
3.12 native wheel, on the same local disk. We ran baseline, candidate,
candidate, baseline. The ranges below span the two medians for each build.

| Operation | Before | After |
|---|---:|---:|
| Fresh Python agent process to first sync reply | 98–110 ms | 47–48 ms |
| Read the same 50 rows | 3.51–4.86 ms | 0.060–0.102 ms |
| Repeat a 25-result search | 1.69–2.32 ms | 0.085–0.152 ms |
| Read a different 50 rows each time | 3.30–4.72 ms | 3.98–4.32 ms |

Startup uses an empty journal and 30 processes after two warmups.
The other rows use 60 reads after one warmup on a single handle with
10,000 synthetic facts. Each read fetches live records. A handle remembers
at most 1,024 successful key and text validation digests. Reading different
pages still incurs validation cost. The search for `atlas/check-in` picked
a different fact mentioning those terms on both baseline runs. It found
the exact key first on both candidate runs.

### Hermes mirror hooks

Run `python bench/hermes_mirror.py --size 100000 --repeats 5` on each
build, then reverse the order. The [script](hermes_mirror.py) places older
mirrored entries behind 100,000 unrelated synthetic notes. It excludes
startup and checks the final history and live contents after timing.

| Median per hook, two runs | Before | After |
|---|---:|---:|
| Check an older duplicate | 1,735–1,761 ms | 0.36–0.44 ms |
| Correct an older entry | 1,682–1,693 ms | 1.70–1.97 ms |
| Add a new entry | 1,683–1,695 ms | 1.30–1.43 ms |
| Remove a recent entry | 3.61–3.68 ms | 1.04–1.16 ms |

The C++ lookup still scans live keys. Only matching prefixes require a
body comparison. Disk flush latency varies. In separate 10,000-note trials,
a new entry took 70–84 ms on the candidate. These timings precede the
follow-up contention fix. After unrelated writes the mirror now rechecks
the specific match under the writer lock. If the same facts keep changing,
the hook warns after 32 conflicts. A writable Hermes session can now
[recover the pending change](../docs/agent-engine.md#recover-a-missed-hermes-update)
using current profile data.

### Opening a bulk journal

On Linux x86-64 in Boat, we timed Hermes `MemoryManager.initialize_all`
after resolving the copied native plugin, with CPython 3.12.3 on one CPU,
disk-backed ext4 storage and a warm filesystem cache. We compared
`e2f4b738` with the same build plus the record-count threshold. Each
profile opened five times per process in old, new, new, old order. All 40
opens checked the engine, record count and first prefetch answer.

For 200 batches of 1,000 records, the first open took 846 ms before
and 1,576 ms after the change. That extra work built a 62.3 MB index
beside the 23.6 MB journal. Median initialization across the next nine
opens fell from 665 ms to 6.3 ms. With 20 individual saves, neither
build created an index and both medians stayed below 0.4 ms.
These timings cover initialization only. They exclude launching Python
and generating a response.

### Cost of separate histories

A compacted journal with forks can use four more bytes per retained record
to keep a reused key separate from its old history. In 25 interleaved
compaction and reopen trials with 10,000 records and 1,000 edits, a forked
snapshot grew by 44,000 bytes. Median time went from 21.92 to 24.46 ms.
The single-branch fixture kept its previous size and went from 27.81 to
28.84 ms. Timings overlapped in both cases.
