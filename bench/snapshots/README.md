# Searching different versions of the same project

A coding agent can investigate a production bug in yesterday's checkout while
another agent changes the same files today. A shared search index has to give
each agent the same results it would have seen alone. Even the word frequencies
in a future patch can leak into an earlier ranking.

[The C++ experiment](../../native/experimental/snapshots.h) splits a record's
identity from its visibility. Append each immutable version once. Fork any view
by specifying the IDs to remove and add. A view stores a bitmap, document count
and total length. Each term has a sorted list of nonempty 64-document blocks
and packed term frequencies. A bitwise intersection gives the matches in a
view. Counting the bits gives the exact document frequency used by BM25.
Switching back to an earlier view takes one handle lookup. No replay or
per-branch copy of the postings is needed.

The original run below used the standalone index. The [journal evaluation](../agent_engine_results.md)
covers the later integration with durable storage and expanded ranking. The
caller keeps the source, maps keys to version IDs and chooses which versions
belong in each view. It can select multiple versions of a key. Snapshots do
not provide access control. Appends and forks need external serialization
against readers. There is no durability, garbage collection, semantic search
or delivery protocol here. The original flat bitmaps cost one bit per addressable
document per view. The current version shares unchanged bitmap pages on fork. Queries allocate scratch space up to the
highest block in the view and visit historical blocks even for sparse views.

## Reproduce

Use recent Git with partial clone and `--no-lazy-fetch`, Python 3.12 with
SQLite FTS5, and a C++20 compiler. From the repository root on Linux run

```sh
work=$(mktemp -d)
python3.12 -m venv "$work/env"
. "$work/env/bin/activate"
python -m pip install pyarrow==26.0.1 pybind11==3.1.0
c++ -std=c++20 -O3 -Wall -Wextra -Werror -Inative -shared -fPIC \
  $(python -m pybind11 --includes) bench/snapshots/bindings.cpp -o "$work/_snapshots.so"
c++ -std=c++20 -O3 -Wall -Wextra -Werror native/experimental/test_snapshots.cpp -o "$work/test"
"$work/test"
python bench/snapshots/prepare.py "$work"
export PYTHONPATH="$work"
python bench/snapshots/replay.py "$work" sqlite "$work/sql.jsonl"
python bench/snapshots/replay.py "$work" snapshots "$work/new.jsonl"
python bench/snapshots/score.py "$work" "$work/sql.jsonl" "$work/new.jsonl"
```

Preparation fetches the pinned dataset and Git objects for all twelve public
projects. It never executes their code. Run the two replays serially. Missing
objects, a changed ranking on revisit or an incomplete run fail the comparison.
An ASCII byte filter treats NUL and non-ASCII bytes as separators in both
systems. Each path and Git blob ID pair gets a stable integer at first sight.
Reappearing versions reuse their original ID. Queries use all distinct terms
in order of first appearance. Only the grader reads solution paths.

See the [frozen protocol](protocol.md) for scoring and limitations.

### Additional control using Teresis on main

After the paired run I added a separate quality check against the native v1
engine at `b60f860`. For each issue it builds a fresh unkeyed store in path
order, one file per record, using the same ASCII input. It calls `hybrid`
without vectors. V1 has its own tokenizer, expansion and scoring. This control
uses parallel workers on tmpfs and reports quality only. It cannot establish
a speedup versus Teresis. From the environment above run

```sh
c++ -std=c++20 -O3 -fPIC -shared $(python -m pybind11 --includes) \
  native/engine.cpp native/python.cpp native/agent/store.cpp native/agent/python.cpp -o "$work/_mmap_native.so"
TMPDIR=/dev/shm python bench/snapshots/current.py "$work" "$work/v1.jsonl" 5
python bench/snapshots/score.py "$work" "$work/sql.jsonl" "$work/new.jsonl" "$work/v1.jsonl"
```

## First run

500 issues, 12 repositories, 837,380 file appearances, 59,035 distinct
path/blob pairs. Both BM25 systems returned identical top-five IDs and
scores on all 500 questions and on all 500 revisits. Each found at least one
changed file first on 142 issues, within five on 286, and all changed files
within five on 246. Django accounts for 231 issues. This is a heavily skewed
workload. See [the full report](results.json) for each project.

The shipping C++ engine found a changed file first on 130 issues, within
five on **313**, and all changed files within five on **277**. It hit 51
issues the prototype missed at five, while the prototype hit 24 that v1
missed. Keep v1 as the quality baseline. The subsequent journal run applies that ranking
policy to snapshot-local statistics. Fresh tasks are still needed.

| Forward pass unless specified | SQLite FTS5 | C++ snapshots |
| --- | ---: | ---: |
| Search p50, ms | 54.576 | 0.499 |
| Search p95, ms | 184.829 | 1.477 |
| Search p99, ms | 323.425 | 2.262 |
| Index change p50, ms | 75.975 | 19.897 |
| Index change p95, ms | 390.917 | 128.645 |
| Total indexing, seconds | 60.27 | 17.97 |
| Peak process RSS, MiB | 377.3 | 311.8 |

Single run on a 4-core Intel Core i5-8259U, 31 GiB RAM, Linux 7.2, Btrfs,
GCC 16.2 `-O3`, CPython 3.12.14, SQLite 3.53.1. The machine was in ordinary
use, including development builds during the SQLite run. SQLite ran first.
These are indicative measurements. Timings include query preparation but
exclude tree differences, assigning IDs, reading source, ASCII filtering,
and model or tool execution. RSS includes Python, dataset loading, Git tree
metadata and transfer buffers, excludes Git subprocesses and is measured
across both passes. Neither system flushed a database to disk.

SQLite maintains one current FTS5 table with stored text, positions and
transactional updates. It has to update that table on revisit. The C++ index
keeps frequencies and visibility only and reuses an existing view on revisit.
Long OR queries over whole source files favor this specialization. The gap
does not measure the value of snapshots in isolation, nor predict a speedup
for short questions. An initial SQLite `contentless_delete=1` run failed the
exact-score revisit check on `astropy__astropy-14598` with the same five IDs.
I restarted the full run with ordinary FTS5 storage. The cause is unconfirmed.
The workload and ranking policy were unchanged. After timing, the reader
was restricted to the columns it uses. Scoring the saved rows again gave
identical results.

The native test compares 2,400 searches across 1,200 random forks with
exhaustive scoring. It passed with GCC and with Clang ASan/UBSan on x86-64.

To regrade the saved rows without downloading any repositories, run the
following with the Python environment above. The grader fetches the pinned
issue dataset if it is missing.

```sh
audit=$(mktemp -d)
for run in sql new v1; do
  gzip -dc "bench/snapshots/$run.jsonl.gz" > "$audit/$run.jsonl"
done
python bench/snapshots/score.py "$audit" "$audit/sql.jsonl" "$audit/new.jsonl" "$audit/v1.jsonl" \
  | diff - bench/snapshots/results.json
```
