# Native tool replay: does the agent redo the right work?

These are offline correctness and work-count comparisons against a full
rebuild. They do **not** measure question answering, generated text quality
or a speedup over SQLite. SQLite remains the default. No encoder or LLM
was used. We froze the scheduling logic before downloading these graphs;
there are no dataset-specific rules or tuned thresholds.

## Coding agent: refresh a public API index

[The example](../examples/native_resume.py) reads twelve successive
first-parent snapshots that touched Teresis Python sources, ending at
`dc5dec0642fe91c6524b568e3ac512ac70b0ce40`. It reads blobs without
executing them. A local tool extracts public top-level symbol names via
Python's AST; another assembles an index. After initial materialization,
the agent reopens the file for each snapshot and updates changed inputs
by blob identity. The goal ID stays fixed even when the goal is replaced.

All **11 updated indexes** equaled independent full parses of the same
inputs. Incremental replay called the parser **20 times vs 858** for
reparsing the 78 fixed file slots on each update (absent files are empty).
Counts exclude the initial build, reference checks and index assembly.
The fixture uses a fixed union of paths; adding a new task outside that
union would require declaring it. This tests real edits, not a live agent
deciding what to track.

## Shared and high-fanout dependencies

[The isolated runner](mmap_replay.py) takes every package and declared
dependency from each pinned Cargo lockfile, not a hand-selected subgraph.
A simulated tool hashes its name and ordered direct input values. After a
checkpoint and reopen, change each leaf once in sorted order, retaining
prior changes. For each update, refresh all original terminal goal IDs.
Compare every step's value with a full rebuild in Python topological order
and require the callback list to contain each changed result exactly once,
with no unaffected tasks. The engine receives edges, never expected results.

| Graph | Nodes / edges | Leaf changes | Values checked | Calls: rebuild | Calls: refresh |
| --- | ---: | ---: | ---: | ---: | ---: |
| ripgrep 14.1.1 | 61 / 131 | 23 | 1,403 | 874 | 200 |
| bat 0.25.0 | 208 / 367 | 89 | 18,512 | 10,591 | 652 |
| uv 0.7.0 | 630 / 2,375 | 201 | 126,630 | 86,229 | 8,600 |
| Total | | 313 | 146,545 | 97,694 | 9,452 |

No mismatches. **90.3% fewer tool calls** here does not mean 90.3% less
time. These are real dependency shapes but synthetic changes and cheap
hash functions, not Cargo builds. A refresh still plans the reachable graph
and durably appends every recomputed result. A change at a shared input
can invalidate nearly everything. Replacing an input with identical content
still creates a new revision; there is no semantic equality shortcut.

## Reproduce

Linux, CPython 3.12, full Git history. From the repository root, build
the [optional extension](../docs/mmap-engine.md) in place and stage data
before disabling networking. Nothing from a downloaded lockfile is run.

```sh
python -m pip install 'setuptools>=77' pybind11==3.1.0
TERESIS_BUILD_MMAP=1 python setup.py build_ext --inplace
mkdir -p .data
curl -fLsS https://raw.githubusercontent.com/BurntSushi/ripgrep/14.1.1/Cargo.lock -o .data/ripgrep.lock
curl -fLsS https://raw.githubusercontent.com/sharkdp/bat/v0.25.0/Cargo.lock -o .data/bat.lock
curl -fLsS https://raw.githubusercontent.com/astral-sh/uv/0.7.0/Cargo.lock -o .data/uv.lock
unshare -Urn env PYTHONPATH=src python bench/mmap_replay.py .data/ripgrep.lock .data/bat.lock .data/uv.lock
unshare -Urn env PYTHONPATH=src python examples/native_resume.py dc5dec0642fe91c6524b568e3ac512ac70b0ce40
```

SHA-256 reported by the runner:

```text
1a99f2f04d96411238379485e36623a19b0158d9446796e6d85d58746023f441  ripgrep.lock
a37c0c3c83eb1358c6fb36c54647a8b62746f036e6a7c1396f74d6735535fcab  bat.lock
1358b17e828a9f8f15b49044dab1082355055b294520b7f08f253c8118c98924  uv.lock
```
