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
