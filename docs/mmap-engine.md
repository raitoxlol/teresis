# C++ mmap engines

Teresis 0.8.0 offers the opt-in C++20 mmap v1 engine for Linux. It stores
text, vectors and graph edges in one `.teresis` file, without a background
worker, model or network access. SQLite remains the default for
`teresis.MemoryStore`, normal CLI commands, Studio, MCP and Hermes. A
`.teresis` file is not a SQLite database or a migration format.

## Install and select v1

For the 0.8.0 release, pip selects a native wheel when one matches the
environment. The native wheels target `manylinux_2_28` for CPython 3.10–3.14
(not free-threaded) on Linux x86-64 and AArch64. Other environments have a
pure-Python wheel.
Installing a native wheel does not switch any existing stores to mmap.

Source installs are pure Python by default. To build the optional extension
from a checkout, use CPython on Linux with a C++20 compiler:

```sh
TERESIS_BUILD_MMAP=1 python -m pip install .
```

To opt in on the CLI, use the `mmap` command with its own file:

```sh
teresis mmap remember "Atlas uses port 6600" --key atlas.port --db ./atlas.teresis
TERESIS_MMAP_DB=./atlas.teresis teresis mmap recall "Atlas port" --json
teresis mmap checkpoint --db ./atlas.teresis
```

`--db` overrides `TERESIS_MMAP_DB`. The mmap command does not read
`TERESIS_DB`. Use `teresis mmap stats` to see the record count and any
quarantined bytes. CLI recall is lexical; use the [Python API](#mmap-v1-python-api)
to supply vectors or graph evidence. If the extension is unavailable,
`teresis mmap` fails with installation guidance rather than opening SQLite.
Open the file from only one process at a time, including for recall.

## Experimental episodic v2

`EpisodicStore` is experimental and available only through Python. It opts
into a separate file format. Start with a new file;
`MmapStore` still reads and writes the existing format and neither API opens
the other's files. `MemoryStore`, CLI, MCP and Hermes still use SQLite.

```python
from teresis.mmap_store import EpisodicStore, Evidence, Relation

with EpisodicStore("episodes.teresis") as store:
    old = store.add("Mira moved the audit to Monday.", key="audit/date",
                    session="planning", entities=["Mira"])
    plan = store.add("Notify the finance team.", session="planning",
                     evidence=[Evidence(old, Relation.DERIVES)])
    new = store.add("Mira moved the audit to Thursday.", key="audit/date")
    assert store.get(plan).stale_hops == 1
    assert store.search("Mira audit Thursday")[0].id == new
```

- V2 builds one signed-int8 subword vector per distinct normalized token.
  It takes each query token's best match within each episode, favors exact
  token identity, and weights rare exact matches using active-episode counts
  gathered during the scan. Stop words are stored as exact-match tokens,
  so a query like `WHO` can match an episode about the organization.
  There is no inverted index, external encoder, network
  call, or LLM on write or recall. The subword vectors can capture spelling
  and some inflection, not learned semantic similarity.
- Each episode can connect to entity, temporal, session and evidence hubs.
  Pass explicit `entities` and `temporal` labels to supplement deterministic
  recognition of capitalized names, calendar dates and times. Recall
  spreads activation from the strongest token matches through the graph,
  including nearby episodes in the same session. Use `anchors(id)` to
  inspect hub membership or `search(text, graph=False)` for token-only
  recall. Contradictions do not carry positive activation.
- Reuse a key or pass `replaces=id` to revise a belief. `DERIVES` marks
  dependent episodes stale transitively; `SUPPORTS` does not. Recall omits
  both stale and superseded episodes unless `include_stale=True`, which
  returns matching history at a lower score. V2 does not infer that two
  arbitrary statements contradict each other.
- The `TREPI02!` file contains the vectors, typed graph attachments and
  revision inputs alongside the contents. Open replays committed records to
  rebuild graph adjacency and reads token vectors directly from the mmap.
  An interrupted tail is truncated; bad committed data is rejected.
  V2 has no checkpoint, compaction, multi-writer or automatic migration.

See the [offline v2 comparison](../bench/mmap_episodic.md).

## Mmap v1 Python API

```python
from teresis.mmap_store import Evidence, MmapStore, Relation

with MmapStore("memory.teresis") as store:
    old = store.add("The cache is Redis", [[1., 0.]], key="cache")
    runbook = store.add("Restart Redis before the server", [[1., 1.]],
                        evidence=[Evidence(old, Relation.DERIVES)])
    new = store.add("The cache is Valkey", [[0., 1.], [1., 0.]], key="cache")
    assert store.get(old).superseded_by == new
    assert store.get(runbook).stale_hops == 1
    assert store.search([[0., 1.], [1., 0.]])[0].id == new
    ancestry = store.walk(runbook, depth=2, incoming=True)
```

- Supply embeddings from the same encoder and dimension (or omit vectors for
  graph-only records). Each vector is quantized to signed int8 with symmetric
  per-vector scaling. Search scans mapped vectors and ranks by the sum of the
  best document-vector cosine for each query vector (MaxSim). Equal scores
  favor newer IDs. There is no ANN index.
- `hybrid(text, vectors)` fuses native Porter/BM25, phrase proximity and
  corpus-local feedback with int8 MaxSim. Omit vectors for lexical recall.
  Matching session questions can also surface their next turn.
  For episodes, use `context(content, session)`
  before encoding and pass the same session to `add` to enable neighbor
  expansion. The caller still provides the encoder.
- Supply typed evidence from existing records toward the new record:
  `SUPPORTS`, `CONTRADICTS` or `DERIVES`. Reusing a nonempty key or specifying
  `replaces=id` adds a `SUPERSEDES` edge atomically. Staleness propagates only
  through derivation edges; `stale_hops` is the shortest distance to a
  superseded basis. Search excludes superseded and stale nodes by default;
  `include_stale=True` makes stale (not superseded) nodes searchable with
  a hop-dependent score penalty. A direct dependent can surface the current
  replacement of its retired basis even if that replacement does not match.
  `get` and `walk` retain historical nodes and edges.
  Opt in with `add(..., infer=True)` for non-session facts: the engine checks
  lexical candidates for unambiguous slot/claim corrections and implicit
  dependencies. It commits inferred edges in the same record as explicit
  edges, without running a model. This is a subset of SQLite's write rules.
- A single exclusive opener appends each checksummed record, flushes it with
  `fdatasync`, then appends and flushes its commit marker. The mmap is read-only.
  New files use the `TERESIS2` signature and checksum the frame length and
  payload checksum separately. Existing `TERESIS1` files retain their format.
  An open handle belongs to its opening process and cannot be used after fork.
  Call `store.checkpoint()` after a bulk load or before a planned restart
  to append a recovery index. It is optional and does not change the
  durability of individual writes. Checkpoints retain the source log and
  add disk space; an older engine cannot open a checkpointed file for writes.
  On open, the engine validates the checkpoint and the covered log with
  CRC32C. Count, point reads and recall can use the mapped index directly.
  Writes, graph walks, context lookups and replay of newer records load the
  in-memory index; older checkpoints also load it on first recall.
  Without a usable index it rebuilds from the log. A damaged index payload with intact
  framing is skipped; ambiguous framing follows normal quarantine rules.
  A recognized incomplete tail is truncated without copying it.
  A bad committed payload checksum
  or framing damage followed by a verified committed successor is rejected on
  open. If the damaged suffix cannot be classified, recovery saves a copy
  in a private `.teresis.recovery` sidecar and exposes only the verified prefix
  as read-only (`quarantined_bytes > 0`). The original file stays intact so
  acknowledged IDs cannot be reused.
  An interrupted write without an acknowledgement
  can have committed if its marker survived. Directory sync makes file creation
  durable on filesystems that honor these sync operations.
- The file is append-only, with no compaction, deletion, secret scrubbing or
  multi-tenant isolation. The caller must handle those policies before writing.
  Do not modify, rename or truncate the file while it is open. The engine was
  tested with process crashes, not physical power-loss or storage faults.

In the [offline native hybrid benchmarks](../bench/mmap_engine.md), median recall was
24.5 ms at 50,000 synthetic records and the file occupied 23.9 MiB after a clean close.
Native hybrid retrieved an exact gold turn in the top five for 1,120/1,536 LoCoMo10
questions (72.9%) and a top-five answer alias for 99/100 RULER QA1 and 66/100 RULER QA2 questions.
It had lower LoCoMo10 recall than the paired SQLite baseline and reopened more slowly
after a process crash, because open rebuilds metadata and postings.

Run the native and Python tests from the checkout:

```sh
mkdir -p build
g++ -std=c++20 -O3 -Wall -Wextra -Werror -o build/test_engine native/engine.cpp native/test_engine.cpp
unshare -Urn build/test_engine
TERESIS_BUILD_MMAP=1 python -m pip install -e .
unshare -Urn python -m unittest discover -s tests -p 'test_mmap*.py' -v
```
