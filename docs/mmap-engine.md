# C++ mmap engines

For the separate opt-in C++ engine with durable agent sessions, branches,
acknowledged corrections and guarded publication, see [Agent memory](agent-engine.md).

The opt-in C++20 mmap v1 engine runs on Linux and Apple Silicon. It stores
text, vectors and graph edges in one `.teresis` file, without a background
worker, model or network access. SQLite remains the default for
`teresis.MemoryStore`, normal CLI commands and the general MCP server. Native
installs can accelerate ASCII typo matching on scoped SQLite reads. The
same visibility rules, ranking and database format apply.

## Run without SQLite

Install the native wheel on Linux or Apple Silicon. Put `mmap` first and give
it a fresh file for each trust boundary. The following commands run without
the Python SQLite modules or an SQLite database.

```sh
teresis mmap remember "Atlas meets on Friday" --key day --db demo.teresis
teresis mmap remember "Atlas meets on Tuesday" --key day --db demo.teresis
teresis mmap recall "Atlas" --db demo.teresis
teresis mmap serve --db demo.teresis
```

The last command starts the native MCP server on standard input and output.
This trial uses Python for the CLI and MCP transport and C++ for storage.
Importing from SQLite requires SQLite on the source machine. The native
file can then be used independently. Hermes and Studio support a separate
[native agent journal](agent-engine.md#use-one-journal-in-hermes-and-studio).
Keep using SQLite for client grants, expiration,
hard deletion and sync. For unkeyed facts, `mmap remember --infer` can
recognize some corrections from text. Use a stable key when possible.
Inferred corrections can miss a change or retire the wrong fact.

## Try one scope in a separate native file

As the database owner, check the scope first. Use a private directory and
a new filename. The first command checks eligibility and works with a
read-only source. The second creates a snapshot, reopens it and verifies
every fact and key.

```sh
teresis mmap migrate --from-sqlite memory.db --scope project/atlas --db atlas.teresis --dry-run
teresis mmap migrate --from-sqlite memory.db --scope project/atlas --db atlas.teresis
teresis mmap recall "ticket abc12345" --db atlas.teresis --typos
```

The copy needs write permission on the source so SQLite can lock out
other writers while Teresis rechecks the selected facts and the staged
file's identity and checksum. This final check reads the snapshot once,
so larger files can hold the lock longer. Keep the directory private and
leave the files untouched until the command finishes. The source data
stays unchanged. If the database was replaced or the selected facts
changed during the copy, check the scope again before retrying.

The migration streams facts into a new owner-only file and flushes the
log once before building its search index. Ordinary writes still flush
each record. After verification, a single rename publishes the file
without overwriting an existing destination. The copy fails if the
filesystem cannot guarantee that operation. An interruption before the
rename can leave a private temporary directory beside the destination.

Only current fact text and keys in the exact scope go into the snapshot.
Both commands refuse `hermes` and all `hermes/…` scopes because the
native file cannot enforce profile isolation.
Native IDs start at 1. Parent and child scopes, history, tags, other metadata,
embeddings, episodes, relations and client grants stay in SQLite. An active
fact with a future expiry blocks the copy because the file cannot enforce
that deadline. Duplicate live keys, profile references, detected secrets and
unsafe instructions also stop the copy.

**Anyone with access to the new file can read every copied fact.** Keep it
within one trust boundary. Changes and deletions on either side stay there.
Keep the original database for Hermes and recovery. To abandon the trial,
stop using the new file and remove it once any new writes are accounted for.

`--typos` can reorder partial matches for short multiword ASCII queries.
It checks negation, numbers paired with labels such as “team 2”, and a
single mistyped word when the other words match. It can scan the whole
file for shared three-character fragments after a miss or when partial
matches crowd out a long mistyped word. Dotted versions such as `v1.2.31`
must match a whole token in the text or key. On a non-ASCII lexical miss,
the engine can scan current text and keys for the literal phrase, so
`データベース` finds `データベース更新`. This fallback requires two or more
letters or digits, accepts up to 256 characters, and returns at most 50
matches. Check approximate results before relying on them. Python callers
can use `MmapStore.recall(text, k=5)`.
The default native `hybrid` method keeps its existing behavior.
Use [the comparison script](../bench/native_migration.py) to measure both
paths on generated data and check the order of scoped results.

## Briefings: memory that takes things back

An agent's context keeps every fact it was ever given, including the ones that
have changed since. A **briefing** is one agent's account of what this store
has told it. It sends each record once, and when something already delivered
stops holding, the next call says so and gives the current text.

```python
from teresis.briefing import render
from teresis.mmap_store import MmapStore

with MmapStore("team.teresis") as store:
    region = store.add("Region is Oslo", key="region")
    plan = store.derive("Use the Oslo bundle", [region], key="plan")

    agent = store.briefing()                  # one per agent context
    render(agent.ask("which bundle"))         # NEW: the plan
    store.add("Region is Bergen", key="region")  # usually another process
    print(render(agent.sync()))               # the plan no longer holds, and why
    update = agent.add("Shipped with the Oslo bundle")
    assert update.written                     # allowed: the agent has read the correction
```

| Correction | Meaning |
| --- | --- |
| `REPLACED` | The record was superseded. `now` is its latest revision. |
| `UNDERCUT` | A conclusion rests, at any depth, on a record that was superseded. `cause` is the nearest one and `now` its latest revision. |
| `DISPUTED` | A live record contradicts it. Neither is declared right. |

- **`ask`** returns corrections, then matches the agent has not seen. Matches it
  already holds come back as IDs only. With `watch=True`, later calls also
  report newly saved matches for that question.
- **`look(key)`** reads one keyed record. An absent key is remembered too, and
  reported if it appears.
- **`add` and `derive`** commit only if everything the agent was told still
  stands, every absent key is still absent, and it has seen the record it would
  replace. Otherwise `written` is 0, nothing is saved and the update explains why.
  The check and the commit hold one writer lease, so this works across processes.
  Plain `store.add` is unchanged and unguarded.
- **`wait(timeout)`** returns as soon as a commit from any process matters to
  this agent. `save()` and `store.briefing(saved)` continue the same account in
  another process. A state saved from a different file is refused.
- Call **`reset()`** when the agent's context is cleared or compacted, or
  `forget(ids)` for records you removed. Otherwise it will not be told again.

Each update is reported once. If you drop one, the agent never hears it. The
engine knows only recorded revisions, derivations and disputes: it cannot spot
a contradiction nobody recorded, or a conclusion saved without its inputs. A
new, relevant, unkeyed record shows up in `sync` for watched questions but does
not block a write.

### Rewind

`store.rewind(commit)` opens a frozen, read-only copy of memory as it was right
after that record was saved. Searches return the same IDs and scores they did
then, so you can check what an agent could have known when it decided. It
rebuilds an index in memory unless a checkpoint from before that commit is
still in the file, so reuse the handle. Commits are record IDs, not dates.

### Give it to your agents

```sh
claude mcp add team-memory -- teresis mmap serve --db ~/team.teresis
```

`teresis mmap serve` is an MCP server on stdio. Start one per agent against the
same file. Subagents usually share their parent's connection, so each should
pass its own `agent` name to get a separate account. Every reply carries that agent's corrections, whichever tool it
called. Tools: `memory_ask`, `memory_look`, `memory_remember`, `memory_sync` and
`memory_rewind`. Secrets are redacted and prompt-injection shapes refused before
a save. Search is by words unless `TERESIS_EMBED` is set; use the same embedder for
every agent on a file. There are no scopes or client grants here: anyone who can
open the file reads all of it. `teresis serve` still uses SQLite.

[Frozen test plan and results](../bench/briefing_protocol.md).

## Experimental single-fact reader

For paraphrases, store passage vectors and pass a matching query vector to
`hybrid`. This is the existing ranked search, not a test of answerability. If
you prefer an empty response to a weak citation, `FactReader` optionally checks
just the first hybrid result with a local extractive question-answering model.
It returns a candidate ID or no ID, never a generated answer. It is **not**
used automatically by the CLI, MCP, Hermes, SQLite or existing native APIs.

```python
from pathlib import Path
from teresis.embed import FastEmbedEmbedder
from teresis.fact_reader import FactReader, LocalAnswerability
from teresis.mmap_store import MmapStore

encoder = FastEmbedEmbedder(
    specific_model_path="./models/bge-small",
    query_prefix="Represent this sentence for searching relevant passages: ",
)
verifier = LocalAnswerability(Path("./models/qa"))
with MmapStore("notes.teresis") as store:
    text = "The evening class now meets at the library."
    store.add(text, encoder.embed([text]), key="class.location")
    reader = FactReader(store, encoder=encoder, verifier=verifier)
    result = reader.recall("Where does the evening course take place?")
    print(result.reason, result.id)
```

Requires a native install with the `all` extra. Stage trusted model files
locally; [model versions and evaluation](../bench/evidence_protocol.md).
Only use a collection the caller can read in full. The verifier receives the
raw passage, not just a vector. Sessions are not access controls. An append
during lookup or verification invalidates the result (`collection_changed`);
recheck freshness and authorization before acting on any ID. Model errors
propagate, never fall back to an unchecked hit. Long question/passage pairs
(over 512 model tokens) abstain. This is unsuitable for multi-source answers,
proving a negative, resolving contradictions, or deciding whether to run tools.
It can both miss supported answers and accept unsupported ones.

### Keep search leads separate from citations

`reader.review(question)` returns the original hybrid top ten in `ranked_ids`
for authorized inspection. **Do not inject those IDs as verified evidence.**
Use `citation_id` for a proposed single-fact citation. Unlike `recall`, review
checks up to three passages, so it can take up to three verifier calls.

| Decision | Citation | Meaning |
| --- | --- | --- |
| `supported` | Winner | The first passage yielded a span and no other checked span differed. |
| `uncertain` | None | Spans differed, only a lower passage matched, or a pair exceeded the model limit. |
| `unsupported` | None | No checked passage yielded a span. This is not proof the fact is absent. |
| `collection_changed` | None | Discard the read; even the ranked IDs are withheld. |

Review compares literal spans, folding whitespace only. Different names for the
same answer may disagree. A second document can also be about another entity,
or the model can overlook a contradiction. A single supported passage is not
independent corroboration. This API never promotes a lower-ranked hit. See
[the evaluation policy and trade-offs](../bench/review_protocol.md).

## Install and select v1

Pip selects a native wheel when one matches the environment. Native wheels
are built for CPython 3.10–3.14 (not free-threaded): `manylinux_2_28` for
Linux x86-64 and AArch64, and `macosx_11_0_arm64` for Apple Silicon. Other
environments have a pure-Python wheel.
Installing a native wheel does not switch any existing stores to mmap.

Source installs are pure Python by default. To build the optional extension
from a checkout, use CPython on Linux or Apple Silicon with a C++20 compiler:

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
Several processes can read the same file concurrently; mutations are
serialized through a writer lease. See [limits and concurrency](#mmap-v1-python-api).

## Resume a goal after its inputs change

The v1 engine can keep a graph of tool results across agent sessions. If
one input changes, a new session can pick up the original goal ID, inspect
what changed and recompute just the affected branch. No job daemon, model,
serialized code or new file format. SQLite and the experimental episodic
store do not use this API.

```python
from teresis.mmap_store import MmapStore, StepState

def route(rows):
    return "via " + rows[0].content

def brief(rows):
    return f"{rows[0].content}, {rows[1].content}"

# Start with a new file. Keys name tasks, including their implementation version.
with MmapStore("travel.teresis") as store:
    city = store.add("Oslo", key="city")
    seat = store.add("aisle", key="seat")
    leg = store.compute("route/v1", [city], route)
    goal = store.compute("brief/v1", [leg, seat], brief)
    store.add("Bergen", key="city")

with MmapStore("travel.teresis") as store:
    plan = store.resume([goal])
    assert [s.id for s in plan.steps if s.state == StepState.READY] == [leg]
    tools = {"route/v1": route, "brief/v1": brief}
    plan = store.refresh([goal], tools, budget=2)
    assert all(s.state == StepState.CURRENT for s in plan.steps)
    assert store.get(plan.goals[0][1]).content == "via Bergen, aisle"
```

**Reading a result set.** `store.get_many([hit.id for hit in hits])` returns
nodes in input order, including duplicates. The batch holds one read lock and
releases the Python GIL once. An unknown ID raises `IndexError` instead of
returning a partial list. Use bounded batches: writers wait for the batch to
finish. A preceding search is a separate operation, not part of the snapshot.

**Finding work.** `lookup(key)` returns the unsuperseded ID for that exact
key (possibly stale), or 0 if absent. `resume([id, ...])` follows each
replacement chain. `focus(text, k=1)` uses native lexical matching over
all revisions to find distinct goal lineages, so even an old name can
locate a changed goal. Treat a text match as a candidate, not authorization
to run a tool. `pending()` starts from all stale, unsuperseded results.
These operations load the graph from a checkpoint if necessary. They fail
rather than truncate above `limit` distinct steps (default 10,000). This
bounds the returned node count, not the cost of text search or edge count.
`refresh` accepts the same limit and checks it before invoking any tool.
Internal input validation and cache lookups check the whole dependency graph.

**Reading the plan.** Goals and each step's ordered inputs are pairs of
(recorded ID, latest ID). Only DERIVES supplies required inputs. The engine
follows the new revision's own dependencies, not the retired one's. It
emits shared steps once, prerequisites first. After repair, resume from
the original goal ID to see the new results.

| State | Meaning |
| --- | --- |
| CURRENT | No recorded input change or active dispute in this chain. |
| READY | The old result is stale; all replacement inputs are usable. |
| WAITING | A prerequisite needs recomputation first. |
| BLOCKED | This step or its ancestry has a CONTRADICTS edge to a live, non-stale record. Inspect `conflicts` at the source. |
| UNRESOLVED | Rebinding introduced a cycle, or this step depends on one. Resolve manually. |

**Saving work.** `derive(text, inputs, key=...)` records an agent-produced
result from distinct, current IDs. A new key must be unused. For a READY
step, pass `repair=step.id` instead and supply its exact latest input IDs
in order. The engine rechecks the graph while it holds the writer lease. If another session changed those IDs, resume and reconsider the
result. Plain `add` stays available for source facts and deliberate manual
revisions. The checks cover recorded dependencies, not missing evidence,
new unrelated facts, or whether a conclusion is true. IDs belong to one
file; don't reuse them across databases.

**Running tools.** `compute` calls a supplied local function with ordered
input nodes and records the returned nonempty string. A current result
with the same key and ordered input IDs is reused without calling the
function. Use a new key for changed code or a different dependency list.
`refresh` runs only the supplied functions for reachable stale task keys,
up to the specified call budget. Missing functions, conflicts and cycles
leave work outstanding; check the returned plan. Each result commits
separately. A callback error stops the run; completed results survive.
An interrupted callback can run again. Automated replay writes text and
derivation edges, not vectors, session membership or other evidence;
use explicit writes when those are required.

Only pass trusted, **pure, offline and idempotent** callbacks and a trusted
file. Nothing in the file is executed. Callbacks run in your process, not
a sandbox; never use them for irreversible actions or treat memory as
instructions. They cannot write back through the same handle. The native
engine never calls a model or opens a network connection.

### CLI handoff without callbacks

```sh
export TERESIS_MMAP_DB=./new-trip.teresis  # new file
teresis mmap remember Oslo --key city
teresis mmap derive "via Oslo" --input 1 --key route
teresis mmap remember Bergen --key city
teresis mmap resume --goal 2 --json
teresis mmap derive "via Bergen" --input 3 --repair 2
teresis mmap resume --query Oslo --json
teresis mmap resume --pending --json
```

Repeat `--input` in order for multiple inputs. `remember --contradicts ID`
flags a dispute without replacing the other record. CLI plans only include
content for CURRENT steps. Ordinary `recall` is unchanged and does not
apply the plan's conflict checks.

See the [coding-agent example](../examples/native_resume.py) and
[offline replay measurements](../bench/mmap_replay.md).

## Experimental episodic v2

`EpisodicStore` is experimental and available only through Python. It opts
into a separate file format. Start with a new file;
`MmapStore` still reads and writes the existing format and neither API opens
the other's files. `MemoryStore`, the regular CLI and the general MCP server still use SQLite.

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
  graph-only records). Contiguous 2D `float32` buffer-protocol inputs (such as
  NumPy arrays or `memoryview`) are read without copying across the Python
  boundary; `float64` buffers and nested Python sequences remain supported. Each
  vector is quantized to signed int8 with symmetric per-vector scaling. Search
  scans mapped vectors and ranks by the sum of the best document-vector cosine
  for each query vector (MaxSim). Equal scores favor newer IDs. There is no ANN
  index.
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
- **Concurrent opens.** Open an existing store with `MmapStore(path, read_only=True)`
  to read without creating or repairing files. All v1 handles hold a shared lock
  on the data inode. Mutations acquire an exclusive lease on `<path>.lock` before
  validating their inputs. A competing mutation raises `RuntimeError` with
  `writer busy`; retry the operation if appropriate. Do not remove the lock file
  while any store handle is open. Handles cannot be inherited across `fork()`.
- **Visibility and durability.** Each call reads one committed prefix. Separate
  calls may see new records or a new generation. Readers sample the file size
  and accept only complete, checksummed frames with a commit marker. Writers
  flush the payload with `fdatasync` on Linux or `F_FULLFSYNC` on macOS before
  writing the marker and flush the marker before returning success. A complete
  marker can become visible before the writer returns; a write that never
  returned can survive a process crash. Readers remap when the checkpoint inode
  changes. The Python binding releases the GIL; read calls on the same handle
  run concurrently under a cache-line-striped reader-writer lock, while writes
  serialize under the writer lease. Tool callbacks may read
  their own handle on the calling thread. They must not wait for another thread
  to use that handle.
- **Checkpoints.** Call `store.checkpoint()` after a bulk load. The index stores
  point reads, postings, graph edges, session neighbors and document statistics.
  Live changes and tail replay update an in-memory delta while reads keep using
  the mapped index. The next write folds the delta after 4,096 tail records or
  base revision overrides, or 32 MiB of tail bytes. A checkpoint copies the log
  into `<path>.pending`, drops superseded indexes, writes the new index, flushes
  the staging file, and publishes it by atomic rename followed by a directory
  sync. Budget temporary disk space for another copy; old readers can keep the
  prior inode alive until their next call or close. Clean opens validate the
  checkpoint and its log with CRC32C without syncing either file or directory.
  Large indexes can use one extra thread to overlap the two checksums. Both
  must pass before the mapped index is used. On Linux the writer also releases
  its old page mappings after copying the log, before scanning the new copy.
  This lowers process RSS, not necessarily the system's file cache usage.
- **Recovery and compatibility.** `TERESIS1` and `TERESIS2` logs still open.
  Older indexes are rebuilt from the log; checkpoint once to get the new fast
  open path. Older builds cannot use the new mapped index format. Damaged index
  payloads with intact framing are skipped. A bad committed checksum or damaged
  framing followed by a verified committed successor is rejected. A writable
  opener copies the verified prefix to a new inode when the tail is incomplete.
  If staging runs out of space, the original stays intact and a read-only handle
  can still serve the prefix. For ambiguous damage the writer saves
  `<path>.recovery` and serves only the verified prefix (`quarantined_bytes > 0`).
  It keeps the original data file so acknowledged record IDs cannot be reused.
- **Limits.** Use a local filesystem with `flock`, coherent mmap reads, atomic
  rename and directory sync. Keep reserved `.lock`, `.pending` and `.recovery`
  names beside the data file. Hard links and external edits, renames or truncation
  while open are unsupported. Compaction drops old indexes; it preserves every
  history record. Deletion, secret scrubbing and tenant isolation are caller
  responsibilities. Recovery was tested with process kills on Linux; physical
  power loss and storage faults were not tested.

In the [offline native hybrid benchmarks](../bench/mmap_engine.md), median recall was
24.5 ms at 50,000 synthetic records and the file occupied 23.9 MiB after a clean close.
Native hybrid retrieved an exact gold turn in the top five for 1,169/1,536 LoCoMo10
questions (76.1%) and a top-five answer alias for 99/100 RULER QA1 and 67/100 RULER QA2 questions.
Checkpointed files now validate their index without rebuilding it on open; crash
recovery copies the verified prefix to a new inode so concurrent readers keep a
stable mapping.

Dense and fuzzy-token dot products use AVX2, NEON (dot-product instructions
when available), or the scalar kernel. They produce identical integer results;
normalization and ranking are unchanged. CRC32C uses SSE4.2 or ARM CRC when
available, with the same output as the portable table. See the
[scale benchmark](../bench/native_scale.md) for timings up to one million
records and the [large-scale agentic benchmark](../bench/agentic_suite.md) for
50k–250k Btrfs comparisons against SQLite FTS5, pure-Python Teresis, and
earlier native revisions.

Run the native and Python tests from the checkout:

```sh
mkdir -p build
c++ -std=c++20 -O3 -Wall -Wextra -Werror -pthread -o build/test_engine native/engine.cpp native/test_engine.cpp
build/test_engine
TERESIS_BUILD_MMAP=1 python -m pip install -e .
python -m unittest discover -s tests -p 'test_mmap*.py' -v
```
