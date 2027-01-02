# Memory for parallel agent work

The opt-in C++20 agent engine stores a project's facts, evidence, task
branches and read receipts in a single `.agent` journal. It runs locally on
Linux and Apple Silicon using the native wheel. For a source build set
`TERESIS_BUILD_MMAP=1`. Normal Teresis commands still use SQLite. Existing
SQLite and `.teresis` files stay separate. There is no automatic migration.

## Move a project to the standalone agent

Use the native Teresis wheel on Linux or Apple Silicon for the one-time
transfer. Afterward the standalone C++ program needs neither Python nor
SQLite. The optional [Blood program](../experiments/blood/README.md) can
use the same journal. A new project can simply start with an empty journal.

Run this as the database owner in a private directory. Pick one exact
scope whose facts can all be shared with the same people. Pause writers
before cutover. First back up the database and inspect the counts.

```sh
teresis backup --db memory.db --out before-move.db
teresis agent-migrate --from-sqlite memory.db --scope project/atlas --db atlas.agent --dry-run
```

The default copy includes current facts and their keys. Unkeyed facts get
stable keys derived from their source IDs. Add `--with-history` to both
commands to include superseded versions. Old wording becomes readable
again in the new journal. A broken chain, changed key, ambiguous merge or
out-of-order replacement stops the transfer. Journal revisions group up
to 512 different keys at a time and preserve their order of replacement.
They do not recreate SQLite timestamps, IDs or transaction boundaries.

If the preview reports other live records, the transfer stops unless you
explicitly add `--facts-only` to leave them in SQLite. There is no override
for local approvals, private Hermes scopes, detected secrets, unsafe text
or expiring facts. Deleted and expired records are excluded. The agent
does not inherit tags, vectors, grants, relations or sync settings.
Anyone who can open this file can read its full history.

```sh
teresis agent-migrate --from-sqlite memory.db --scope project/atlas --db atlas.agent
teresis-agent verify --db atlas.agent
teresis-agent --db atlas.agent --session planner
```

The transfer stages a private file, reopens it, replays every frame and
compares the imported text and keys with the source. It briefly reserves
the SQLite writer to check for concurrent changes before publishing the
new file. It will never overwrite an existing journal. A crash before
publication can leave a private staging directory beside the destination.

Before moving writers, check a few familiar keys with `memory_read` and
confirm search results. To roll back before new writes, point clients
back to the original database. After new writes, reconcile them first.
Edits, deletions and permissions do not propagate between stores. Keep
SQLite for workflows that need those features.
The separate `.teresis` format from `mmap migrate` is for the mmap engine.

## Use one journal in Hermes and Studio

Use a native wheel matching the Python version and architecture that runs
Hermes. The Teresis provider and Studio use Python for their interfaces
and C++ for the journal. Neither needs SQLite to work with that file.
Hermes manages its own chat history separately.

For a fresh default profile at `~/.hermes`, choose a private file explicitly.

```sh
file="$HOME/.hermes/teresis/memory.agent"
teresis hermes install --activate --profile default --db "$file" --dry-run
teresis hermes install --activate --profile default --db "$file"
teresis ui --db "$file"
```

Start a new Hermes session. Ask it to remember a fact, search for the
fact in Studio, change it and ask Hermes to recall it. Each save checks
the version you opened. If another writer got there first, copy your
draft before refreshing. The original Hermes memory tool owns edits to
its mirrored entries. Use the native agent API for derived records.
**Forget removes a record from current results. Its previous text can
remain in the journal.** Keep the directory private to the profile.

Use **Copy key** in Studio to look up the same fact later. Searching for
the full key in Studio or Hermes puts its current value first, even if a
different entry mentions that key in the text. Studio hides entries that
fail safety checks. Reusing a forgotten key starts a separate history.
An older compacted file can show fewer versions when the engine cannot
tell whether a merge reused a key. Retained revisions remain accessible
by revision in the native API.

The same search works from a terminal. With only a native journal in your
default workspace, these commands pick it automatically. Use `--db` for a
Hermes profile, a custom path or a directory containing both formats.

```sh
teresis recall --db "$file" "atlas/check-in" -n 5
teresis recall --db "$file" --json
teresis doctor --db "$file"
```

Omit the query to list recent entries. Client grants, scope filters and
time filters require a SQLite workspace. Doctor verifies an existing
journal read-only. Its SQLite write probe and embedder check only apply
to a SQLite workspace.

With a standalone C++ build that lists `recall` in its help, you can make
these owner lookups without Python or SQLite.

```sh
teresis-agent recall --db "$file" "atlas/check-in" -n 5
teresis-agent recall --db "$file" --json
```

Give an existing private `.agent` path. The command reads the main branch,
prefers an exact key, and otherwise ranks by words. Use `-n` or `--k` for
1 to 100 results (default 8). Put a query starting with a dash last,
after `--`. Unsafe entries are hidden, so a page can be short. Both the
journal and any index must be owner-only regular files without links.
Lookup leaves both files unchanged and can use an existing index.
Use `teresis-agent verify` to check the full history. The Python command
still handles workspace discovery and SQLite. See the
[standalone timing and compatibility checks](../bench/agent_roundtrip.md).

With a native wheel, run `teresis agent-verify --db "$file"` for a read-only
integrity check. It reports the verified revision as JSON and exits with
an error if the file is missing or damaged. It does not check whether
the contents are safe to send to a model. The direct `agent`, `agent-verify`,
`agent-compact` and `agent-models` commands work without Python's SQLite
module. Use `teresis-agent verify --db "$file"` to check without Python.

On a native wheel, Studio uses `memory.agent` in the Teresis data directory
when no workspace exists. An existing `memory.db` stays in use. If both
files exist, choose one with `--db` or `TERESIS_DB`. Studio does not scan
Hermes profiles. Always specify the profile journal to open it.

An unconfigured Hermes plugin with native support can start a new private
journal when there is no prior store. The standard CLI installation without
a path still sets up SQLite with conversation capture. Native profiles
support explicit facts, recall and corrections. Keep SQLite for automatic
capture, client grants, shared scopes, expiration, review and the full
Studio workspace, including projects and timelines.

### Copy an existing private profile

Back up the profile and pause its writers for the cutover. Run the copy
from the native Python environment with SQLite and PyYAML available.
Use the real profile directory. Its `teresis` folder and database files
must be private to the owner. Here the named profile is `work`.

```sh
home="$HOME/.hermes/profiles/work"
teresis agent-migrate --hermes-home "$home" --dry-run --with-history
teresis agent-migrate --hermes-home "$home" --with-history
teresis agent-verify --db "$home/teresis/migrated.agent"
teresis ui --db "$home/teresis/migrated.agent"
```

Inspect the counts before copying. This only transfers eligible fact
text and keys from `hermes/work` in the profile's own `teresis/memory.db`.
Add `--facts-only` only if you accept leaving the reported preferences,
episodes and other kinds behind. Other scopes remain separate. A shared
database, grants, incompatible settings or unsafe facts stop the copy.
The private profile copy excludes earlier versions of forgotten or expired
facts. It rechecks the profile settings, permissions and destination before
publishing the journal. The command leaves Hermes settings and the source
records intact. SQLite can create temporary sidecar files during a preview.

After an interruption, check for `teresis/migrated.agent` in the profile.
If it is absent, rerun the copy. Never use a temporary `snapshot.agent`.
An interrupted copy can contain valid records and still be incomplete.
If the destination exists, verify it and inspect the facts before switching.
The importer refuses to overwrite an existing destination.

Check familiar facts and revisions in Studio. To switch, set
`plugins.teresis.db_path` in that profile to the absolute path of
`migrated.agent`, then start a new session. Keep the old path for
rollback. Only one file should receive new writes. Reconcile any
later changes before switching back.

## Use it from an agent

Start an MCP stdio server for one context. Give other agents different
session names. Keep the name through a restart of the same context. Use a
fresh name after clearing or summarizing the context.

```sh
teresis agent --db team.agent --session release-planner
```

Use a separate file per trust boundary. A session name identifies a context,
not a user. The launcher pins the branch and session. Anyone with file access
can read all the project's branches and history. The MCP server rejects
detected secrets and instruction-shaped input. The low-level Python and C++
interfaces trust the caller. Treat retrieved text as data.

1. Call `memory_sync` for the current version and outstanding corrections.
   They repeat until acknowledged, including after a crash. A replacement
   carries the new record. An invalidated conclusion has ID zero and lists
   the input changes that caused it. ID zero can also mean absent or erased.
2. Read the changes, discard any invalid assumptions and call `memory_ack`
   with that version. If a newer write intervened, sync again. An
   acknowledgment records delivery. Only the agent can reconsider its plan.
3. Use `memory_find` to discover keys. Call `memory_read` with a version from
   sync and the keys you need, including the key you plan to write. An
   observed absence also counts as a dependency for the write guard.
4. Use `memory_publish` with the read receipt, key, text and input IDs. Use
   an empty list for an independent observation. If a read key changed, the
   engine refuses the write. Sync and reconsider. Unrelated edits can proceed.
   A later edit to a declared input retires dependent conclusions transitively.

Give each mutation and read a unique request string across the file. If the
reply disappears, retry with the identical request and arguments. The engine
returns the first committed result, including its original revision, even if
memory has moved on. Reusing an ID with different arguments is rejected.
Sync before relying on a replayed result. These guarantees cover journal
commits. Sending a message, running a deployment or calling another external
tool requires separate handling.

## Run it without Python

`teresis-agent` is the same MCP server as one program, with no Python. It
reads and writes the same `.agent` journals, and both kinds of server can use
one file at the same time.

Download the archive for your system and its `.sha256` file from the
[latest release](https://github.com/raitoxlol/teresis/releases/latest). There
is one for Linux x86_64, Linux arm64 and Apple Silicon. Linux needs glibc 2.28
or newer, and a Mac needs macOS 11 or newer:

```sh
shasum -a 256 -c teresis-agent-*.tar.gz.sha256
tar xzf teresis-agent-*.tar.gz --strip-components 1
./teresis-agent --db team.agent --session release-planner
```

Or build it from a source checkout with a C++20 compiler:

```sh
c++ -std=c++20 -O3 -pthread native/agent/main.cpp native/agent/store.cpp \
  native/agent/model.cpp native/engine.cpp -o teresis-agent
./teresis-agent --db team.agent --session release-planner
```

`--branch`, `--models` and `--fast` work as in `teresis agent`.
`teresis-agent compact --db team.agent --keep-revisions 100` replaces
`teresis agent-compact`. It cannot download the built-in models yet, so fetch
them once with `teresis agent-models`. It has no `--embed-model` for Ollama.

To check a copied journal with the 0.9.0 program, run
`teresis-agent verify --db team.agent`. It opens an existing regular file
read-only and replays the journal under a shared lock. It ignores the
derived index and leaves both files untouched. A complete replay prints
`{"verified":true,"revision":42}` with the last journal revision. Missing
files, symlinks, damaged records and incomplete final writes return a
nonzero exit status. A successful check establishes internal consistency.
Compare against the source separately to confirm the copy includes
everything you intended to move.

Every tool gives the same reply as the Python server, byte for byte, and the
same text is refused. The rules come from the Python source through
`scripts/build_agent_guard.py`. The tests send both servers the same messages,
including thousands of randomly altered secrets and instructions. The program
is stricter about broken input: it answers invalid UTF-8, lines over 8 MiB and
nesting deeper than 64 levels with a parse error.

## Work on a branch

Run this example on a new file. Import records in one transaction from a
trusted application, fork a workspace, then publish a conclusion there.

```python
from teresis.agent_store import AgentStore, Entry

with AgentStore("team.agent") as project:
    project.write("seed", [Entry("region", "Oslo"), Entry("channel", "canary")])
    project.fork("start", "release")

    with AgentStore("team.agent", branch="release") as task:
        state = task.sync("reviewer")
        r = task.observe("read", "reviewer", ["region", "bundle"],
                         version=max(state.head, state.receipt))
        region = task.get("region", at=r.revision)
        saved = task.publish("plan", "reviewer", [
            Entry("bundle", f"Build for {region.text}", inputs=[region.id])
        ], receipt=r.revision)
        assert task.get("bundle").id == saved.ids[0]

    assert project.get("bundle").id == 0
    merged = project.merge("finish", "release")
    project.write("move", [Entry("region", "Bergen")])
    assert project.get("bundle").id == 0
    assert project.get("bundle", at=merged.revision).text == "Build for Oslo"
    print(project.search("Bergen", expanded=True))
    project.checkpoint()
```

A branch inherits a frozen parent view. A merge publishes all edits to its
direct parent together and seals the child. It rejects divergent edits to
the same key, invalidated results and dependencies missing on the parent.
A merge never reruns tools. The sealed branch keeps its own historical view.
Only explicit positive input IDs persist as evidence after publication.
Unrecorded assumptions, undeclared absences and newly relevant search
results are outside that guarantee. A caller needing completeness must
recheck its search. A read receipt is scoped by the open file, branch and
session. Keep those together with the revision.

## Follow a chain of facts

Set `TERESIS_AGENT_REASONING=1` on the Python or C++ MCP server to enable
`memory_resolve` and `memory_cite`. Citation writes require a read receipt.
The library methods work without this setting.

Which person should an agent contact about search? In this project the
catalog and the handoff must agree on the team. The team's rotation then
names the person. Declare those relationships once in a trusted import.
Here each source key holds one value. A lookup checks **every** declared
source at one journal revision. It stops on a missing record or a
disagreement, even if most reports agree.

```python
from teresis.agent_store import AgentStore, Entry

with AgentStore("routing.agent") as db:
    db.write("setup", [
        Entry("catalog/search", "design"),
        Entry("handoff/search", "design"),
        Entry("rotation/design", "Ari"),
        Entry.relation("ops", "search", "owner", ["catalog/search", "handoff/search"]),
        Entry.relation("ops", "design", "contact", ["rotation/design"]),
    ])
    query = ("ops", "search", ["owner", "contact"])
    state = db.sync("planner")
    proof = db.resolve(*query)
    assert (proof.status, proof.value) == ("resolved", "Ari")

    # Observe the sources, declarations and destination before saving.
    seen = db.observe("read-route", "planner", proof.keys + ["route"],
                      version=max(state.head, state.receipt))
    assert seen.ids[:-1] == proof.inputs
    db.publish("save-route", "planner", [Entry("route", proof.value, proof.inputs)],
               receipt=seen.revision)

    # A new authority disagrees. No old report needed to change.
    db.write("add-audit", [
        Entry("audit/search", "runtime"),
        Entry.relation("ops", "search", "owner",
                       ["catalog/search", "handoff/search", "audit/search"]),
    ])
    current = db.resolve(*query)
    assert (current.status, current.value, current.inputs) == ("conflict", None, None)
    assert db.get("route").id == 0
    assert db.resolve(*query, at=proof.revision).value == "Ari"
```

Use a fresh journal for the example. In a running session, handle pending
corrections before observing. If the version or any ID changed, sync again
and reconsider the answer. Never save a conclusion with only the last
record as its input. The returned `inputs` cover both values and source
lists. A later edit to either retires the conclusion. That protection
depends on publishing with those IDs. A lookup by itself creates no
receipt and does not prevent a future change.

In Hermes, call `memory_resolve` with `scope`, `subject` and an ordered
array of `relations`. The response includes the revision and each step's
declaration key, ID and reports. On `missing`, ID zero identifies what's
absent. On `conflict`, inspect all reports in the last step. Neither
status supplies an answer or input list. For `resolved`, use
`memory_read` on the returned `keys` and the destination. Read in batches
of up to 20, syncing between batches. Compare each ID with `inputs` in
the same order. Publish with the latest receipt only if they all match.

The scope selects a set of declarations. The application chooses which
keys to trust. Unlisted records have no effect, and agreement cannot
prove that the sources are correct. Values compare byte for byte. Keep
them and the key components to one nonblank line each, at most 4,096
UTF-8 bytes. The encoded declaration key must fit the same limit. Reserve
the `@relation/1/` prefix for declarations. The engine follows an explicit
path of 1–50 steps. It allows up to 100 records visited in total including
each declaration and repeated visits. Oversized or malformed declarations
fail the call. MCP also applies its normal text checks.

Declarations are ordinary journal records. Their keys and text can show up
in search. If you configured an optional encoder, it also receives their
text on write. A lookup uses only the declared records and their IDs.
No encoder is needed for these examples.

### Cite words in a longer note

An importer can point to an exact phrase in the original message.
In this example the importer knows which sentence assigns the work.
Teresis checks the words and keeps the source, its ID and the position.

```python
from teresis.agent_store import AgentStore, Entry

with AgentStore("notes.agent") as db:
    db.write("import", [Entry("chat/1", "The design team owns search.\nAsk them first.")])
    note = db.get("chat/1")
    owner = Entry.quoted_relation("ops", "search", "owner", [note.quote("design")])
    db.write("assign", [owner])
    proof = db.resolve("ops", "search", ["owner"])
    assert proof.value == "design"
    assert proof.steps[0].reports[0].offset == 4

    # This edit also invalidates any conclusion published with proof.inputs.
    db.write("edit", [Entry("chat/1", "The runtime team owns search.")])
    assert db.resolve("ops", "search", ["owner"]).status == "missing"
    assert db.resolve("ops", "search", ["owner"], at=proof.revision).value == "design"
```

Use a fresh journal. A record or a search excerpt can supply a quote.
If the phrase occurs more than once in the visible text, specify
`note.quote("design", offset=4)`. Positions count UTF-8 bytes from the
start of the **original record**, even for a clipped excerpt. Hidden
bytes cannot be quoted. The importer chooses the phrase and its meaning.
A verbatim quote can be misleading or irrelevant.

Use one quote per distinct record key. Each quote must meet the
single-line value limit. Multiple sources must still agree. A quote
pins its exact source version. Editing even an unrelated sentence
retires the declaration until the importer checks the new record
and writes a new declaration. For a regular agent session, observe
the source keys and declaration key and use `publish` with a current
receipt. The declaration's `inputs` already name the sources. Hermes
receives the quoted text and byte offset in `memory_resolve`. An
offset of `null` means the report covers the entire source.

To save a quote from Hermes, use the native agent server.

1. Call `memory_resolve` with one relation. Its first step gives the
   declaration key even when it is missing. Replacing a declaration
   replaces its **entire** list of sources.
2. Sync and read that key and every source with `memory_read`. Check
   the latest records. Keep every required source, including dissent.
3. Call `memory_cite` with a new `request`, the latest `receipt`,
   `scope`, `subject`, a single `relation` and an array of `quotes`.
   Each quote gives the original `key` and `id`, the exact `text`
   and the absolute byte `offset`. The encoded declaration, including
   keys and offsets, must fit the server's 4,000 character limit.
4. Resolve again to see whether the sources agree. The engine checks
   each quote before committing the group. A stale input or an invented
   quote makes the whole write fail. A disagreement can be recorded and
   returns `conflict`.

### Check many decisions after an update

For a long-running Python agent, keep a batch of questions on the same
open store and branch. Each question follows the same path from a
different subject. This example starts with a missing source.

```python
from teresis.agent_store import AgentStore, Entry

with AgentStore("builds.agent") as db:
    db.write("setup", [
        Entry.relation("release", "api", "version", ["linux", "mac"]),
        Entry("linux", "2"),
    ])
    first = db.resolve_many("release", ["api", "cli"], ["version"])
    assert first.answers["api"] == ("missing", None)

    db.write("confirm", [Entry("mac", "2")])
    current = db.refresh(first)
    assert current.changes == {"api": ("resolved", "2")}
    assert current.answers["cli"] == ("missing", None)
    proof = db.resolve("release", "api", ["version"], at=current.revision)
    assert proof.value == "2"
```

Use a fresh file for this example. Each batch is an immutable preview.
The initial `changes` includes every subject. Refresh returns a new batch
with `since` set to the earlier revision. It checks the IDs that were live
and looks up the keys that were missing. Only questions with different
evidence run again. A replacement with identical words still appears
in `changes`, since any conclusion citing the old ID needs review. This
compares two revisions. A key that appeared and disappeared between them
can still be missing at both ends.

Use `changes` to copy only affected decisions into Python. Use `answers`
to copy the whole list. A batch creates no read receipt or session.
Get a full proof for each decision you act on and follow the publication
steps above. Revision zero means latest, including when the original
batch was taken on an empty store. Rebuild the batch after reopening,
compaction, switching stores or changing which subjects to track.

Both calls hold a read lock for the batch. Split large batches to bound
writer delay. Pass the same nonzero revision to all parts for a consistent
view. Each subject must be unique. A batch fails if the estimated storage
for subjects, rows, values, record IDs and missing keys exceeds 64 MiB.
That limit excludes temporary allocations and the Python dictionaries.

[How both lookups performed on package histories](../bench/relations/README.md)

## Count events and check dates

Set `TERESIS_AGENT_REASONING=1` when starting the Python or C++ MCP server
to enable event, conversation and passage tools. The libraries need no flag.
The default server tool list stays compatible with Blood.

Give each event a stable key under a collection such as `deploy/api`. Put
the calendar date on the first line in `YYYY-MM-DD` form. Use a newline
before an optional description. Choose the calendar day at write time.
The engine never consults the system clock.

```python
from teresis.agent_store import AgentStore, Entry

with AgentStore("changes.agent") as db:
    old = db.write("import", [Entry("deploy/api/a", "2024-02-28\nCanary"),
                              Entry("deploy/api/b", "2024-03-01\nGeneral release")])
    assert db.interval("deploy/api/a", "deploy/api/b").days == 2

    db.write("correct", [Entry("deploy/api/b", "2024-02-29\nGeneral release")])
    now = db.timeline("deploy/api", since=old.revision)
    assert (now.count, now.days, now.delta.corrected) == (2, 1, 1)
    feb = db.timeline("deploy/api", start="2024-02-01", end="2024-03-01",
                      since=old.revision)
    assert (feb.count, feb.delta.added) == (2, 1)
    assert db.get(now.last.key, at=now.revision).id == now.last.id
```

* `memory_interval` takes `start_key` and `end_key`. It reads both events in
  one snapshot and returns the signed day difference and both sources.
  A negative value means the end came earlier. Either missing key fails
  the call.
* `memory_timeline` takes `scope`, with optional `start` (inclusive) and
  `end` (exclusive). It counts every live key under `scope/`, including
  subfolders. A malformed date anywhere in the collection fails the call.
  Keep unrelated notes elsewhere. Erased, superseded and invalidated
  records are excluded. `first` and `last` are ordered by date then key.
  `days` measures the gap between those two events. It is zero for a single
  event. All three fields are null when there are no events.
* Pass a retained revision as `since` to compare the same window at two
  snapshots. A new version of a key inside both windows is a correction.
  Moving across the boundary counts as entering or leaving the window.
  The result describes the net change between snapshots. Python also
  accepts `at` to select a historical endpoint.

Each source has a key, record ID and date. The `events` and `delta.changes`
lists independently become null above 20 items. Narrow the date range
to inspect a smaller set. Counts remain exact. The handle caches the
date order of the two most recently queried collections and updates each
from visible record changes.

These reads create no receipt. Verify keys with `memory_read` before
publishing a conclusion. A receipt on existing keys cannot detect a new
key added later. For a decision that depends on a whole collection,
a trusted application can update a separate version key in the same
batch as each change. This must cover every way membership can change,
including edits to a dependency that invalidate an event. In Python,
observe the version key, read the timeline at the observed revision
and include the version key's record ID among the decision's inputs.
The single-key MCP publish tool cannot maintain this convention by
itself. Without that guarantee, recheck the collection before acting.

## Resume from one key

When you know one item in a task, call `memory_suggest` with that key.
It returns up to five keys from earlier work. For instance, a release
checklist can bring back the rollback policy and the build that went with
it, even if the three texts share no words. The engine uses the working
sets agents deliberately recorded. A new journal has none.

Use `memory_work` like `memory_read` when you know a set of live items
belongs to the same task. It reads 1–20 distinct live keys, issues a normal
read receipt and records the group in one commit. Pass the current version
from sync. Use ordinary reads for exploratory results, absent destinations
or unrelated items. Neither ordinary reads nor suggestions teach the
predictor. Do not record a group solely because the predictor proposed it.

```python
from teresis.agent_store import AgentStore, Entry

with AgentStore("release.agent") as db:
    db.write("init", [Entry("release/checklist", "Run smoke tests"),
                      Entry("ops/rollback", "Restore previous image")])
    state = db.sync("planner")
    db.work("review", "planner", ["release/checklist", "ops/rollback"],
            version=max(state.head, state.receipt))

    # A later context can discover the companion without seeing its text.
    state = db.sync("next-shift")
    hints = db.suggest("release/checklist", at=state.head)
    assert hints[0].key == "ops/rollback" and hints[0].exact
    read = db.observe("verify", "next-shift", [hints[0].key, "decision"],
                      version=max(state.head, state.receipt))
    print(db.get(hints[0].key, at=read.revision).text)
```

A suggestion grants no read receipt and establishes no dependency. Read
and verify the source before relying on it. Declare evidence with input IDs
when publishing. Work advances the branch head, so another reader may have
to sync again. A fork inherits the working sets visible at its base. Merging
publishes edits and leaves the child's activity on its own branch.

The native predictor uses exact key identity, then the enclosing slash
prefixes from deepest to shallowest, finally project-wide activity.
For a new key it can start at an enclosing scope. `exact` distinguishes
direct co-use from a broader suggestion. `depth` counts matched enclosing
components. Zero with `exact=false` means only the project was shared.
`latest` and `support` describe the last revision and number of supporting
events at that level. The Python API also exposes the visible record ID
and within-level weight. A weight is not a probability.

Edits to a live item preserve its identity. Erasure or dependency
invalidation ends it. A replacement can still appear through its own new
activity. The original group retains its size and the other members keep
their associations. Compaction explicitly forgets working sets below the
retention floor, even for a fork. This can change suggestions for retained
revisions. It does not change their underlying facts or read guards.
Upgrade all readers before the first work receipt. See the
[comparison and limitations](../bench/continuation/README.md).

## Read bounded evidence without a model

Set `TERESIS_AGENT_PASSAGES=1` when starting the Python or standalone C++
server to enable `memory_passages`. The default tool list stays compatible
with the experimental Blood server. The Python and C++ libraries need no flag.

Use `memory_passages` with a query to preview matching excerpts. It defaults
to five excerpts within 4,096 bytes of source text. Hermes can set `k`
from 1 to 20 and `budget` from 1 to 4,096. The native code runs locally and skips
the encoder even if one is configured. It writes no history. The returned
text is untrusted data and may omit a qualification. Call `memory_read`
on relevant keys and check the resulting record IDs before relying on
the preview or publishing a conclusion.

```python
from teresis.agent_store import AgentStore

with AgentStore("team.agent") as db:
    for hit in db.passages("rollback policy", k=3, budget=960):
        print(hit.key, hit.id, hit.text)
        print(hit.offset, hit.source_bytes)
```

The budget is shared by the returned UTF-8 text. Keys, metadata and JSON
escaping are extra. The byte offset is zero-based in that immutable record.
A nonzero offset indicates omitted text before the excerpt. The suffix
is clipped if `hit.offset + len(hit.text.encode()) < hit.source_bytes`.
Use `at=revision` to pin a retained historical view. Very small budgets
may omit a record if no complete code point fits.

The selector runs the journal's expanded lexical ranker once, then
shares the budget across hits. Inside each long record, a sliding window
counts distinct matching stems. Each stem contributes one plus the
integer base-two logarithm of the visible record count divided by its
document frequency. Ties prefer the tightest cluster, then the earliest.
The selector centers the excerpt around that cluster and uses punctuation
and line breaks to keep sentences intact where they fit. Oversized
sentences can be clipped. With no matching stem it falls back to a
prefix. No text is synthesized. [Evidence measurements](../bench/passages.md)
include losses and the latency tradeoff.

### When a question spans several notes

An agent comparing several changes can request more excerpts within
the same byte limit. For example, this call asks for up to ten leads.

```json
{"query":"Which dates did we move the deployment to?","k":10,"budget":4096,"prefer_complete":true}
```

The optional `prefer_complete` flag also works on Python's `db.passages`.
It keeps the top match and any records that already fit. It can replace
a clipped secondary match with a whole record that fits the same slot,
covers all its matched query stems and scores high enough to justify the
change. Each replacement is used once. Freed bytes go to remaining long
records. The default is false. Search, recall and stored data are unchanged.

Use this for short, self-contained notes. Keep it off for locating files
or reading long explanations. The same words can describe different
events, and more excerpts leave less space per record. Read the sources
before counting events or applying a correction. The
[paired evaluation](../bench/coverage.md) reports both gains and losses.

### When the answer is in a reply

Use `memory_conversation` or `db.conversation(query, k=10, budget=4096)`
for transcripts. Save each turn as a separate record. Give each session
its own prefix and number the turns consecutively without leading zeros.
Start the text with `user:` or `assistant:` and a space. A leading date
and optional time such as `2025-03-09 12:30 user:` also work.

```python
from teresis.agent_store import AgentStore, Entry

with AgentStore("handoff.agent") as db:
    db.write("handoff", [Entry("chat/0", "user: Which region is safe for the canary?"),
                         Entry("chat/1", "assistant: Oslo, after the index rebuild.")])
    hits = db.conversation("Which region did you recommend for the canary?", speaker_first=True)
    assert hits[0].key == "chat/1"
```

The engine starts with 50 text matches. A user turn and the assistant
reply at the next key each get half the other's original score. A reply
can enter the list even when it shares no words with the question. This
works in both directions, within one session and snapshot. Use ordinary
`memory_passages` for files and unlabelled notes.

The optional `speaker_first` flag prioritizes the speaker inferred from
English pronouns such as “I” or “you”. When both appear, the engine
keeps ordinary reply order. Leave it off unless that
speaker is the one you need. For example, “What was I advised to do?”
mentions the user first but asks for an assistant's advice.

The same byte limits and source checks apply. The tool returns excerpts.
It can miss an important message or clip a qualification. See the
[conversation, date and answer tests](../bench/reasoning/README.md)
for the wins, losses and the two answer readers that failed evaluation.

## Combine wording and meaning

BM25 gives more weight to distinctive query words. This helps with a
specific file name or an error code. An embedding is a list of numbers
that a model uses to represent meaning. It can connect “car repair” with
“automobile maintenance”. It can also return unrelated neighbors.

With a local Ollama model already installed, start a new journal with

```sh
teresis agent --db search.agent --session planner --embed-model all-minilm
```

This sends new published text and search queries to the Ollama service on
127.0.0.1, port 11434. Use an installed local model and a service you trust.
The client bypasses proxies and rejects redirects. Without this flag or
`--models` the server uses expanded text alone. An unavailable encoder fails
the operation.
Retried publications with retained results work even when the encoder is down.

In Python, pass a named embedder to have the store encode writes and queries.

```python
from teresis.agent_store import AgentStore, Entry
from teresis.embed import OllamaEmbedder

encoder = OllamaEmbedder("all-minilm", "http://127.0.0.1:11434", no_redirect=True)
with AgentStore("example.agent", embedder=encoder) as store:
    store.write("import", [Entry("shop", "Automobile maintenance is due")])
    print([r.key for r in store.recall("car repair")])
```

The MCP server uses `recall` for `memory_find`.

With an embedder or a reader, `recall` then moves at most one result. An
answer is often the line after the one that matches the question. Keys that
differ only in a final number after `:`, `/` or `#` form a thread. For each
of the top three results in turn, `recall` takes the next live line of its
thread by number, skipping up to seven missing numbers. The first such line
that already ranks 5th to 20th moves to 5th place and takes that place's
score. The top four results never change. Without an embedder or a reader,
`recall` is plain expanded search. On the tuning half of LoCoMo this raised the share of
questions with every needed line in the top five from 62.11% to 64.21%.
[Numbers and limits](../bench/agent_recall_multi.md).

The first vector binds a file to its dimension and model name. Keep the
model weights fixed. Model names alone cannot detect a tag changing upstream.
Hand-supplied vectors use a separate unnamed space. Do not mix them with
automatically generated vectors. Old text-only records remain searchable
by words. Enabling embeddings only encodes future writes. Existing histories
are never sent to a provider for automatic backfill.

## Give a model more to answer from

`context` returns text instead of a short list of records:

```python
for piece in store.context("Which concerts did I go to this spring?"):
    print(piece.key, piece.text)
```

The best 10 results come whole. From results 11 to 60 it keeps only the user's
words, because long assistant replies take most of the space and the facts are
usually in what the user said. Change this with `full=` and `wide=`.

Save each chat round as one record that reads `user: ...`, a line break, then
`assistant: ...`. After the first `full` results, everything from the first
assistant line on is dropped, and records that open with `assistant: ` are left
out. Text without these labels stays whole, so set a smaller `wide` for long
notes or a `limit` in bytes. There is no limit on total length by default.

Over MCP, `memory_context` does the same with a limit of 48,000 bytes. Its
records have a `key`, `id`, `text` and `whole`, which is false when the
assistant's words were left out. It gives no receipt, so use `memory_read`
before you publish.

On LongMemEval_s (500 questions, all-minilm vectors, answers and grades by
gpt-6.1-terra) this answered 464 correctly, against 438 for the best 20 results
whole, with the same number of input tokens. The settings were chosen by looking
at which messages were found on the same questions, so expect a smaller gain
elsewhere. Preference questions did not improve (24 of 30, from 25).

## Use the built-in models

The engine can also run small models itself, with no other package. Get
them once.

```sh
teresis agent-models
teresis agent --db recall.agent --session planner --models
```

`agent-models` downloads about 240 MB. Each model is pinned to one revision
and every file is checked against its checksum. The encoder is
`BAAI/bge-small-en-v1.5`. The reader is
`cross-encoder/ms-marco-MiniLM-L6-v2`. They are kept in
`~/.cache/teresis/agent-models`, or in `teresis/agent-models` under
`XDG_CACHE_HOME`. Only this command downloads them. Loading and running them
never uses the network.

There is a second, smaller reader, `cross-encoder/ms-marco-TinyBERT-L2-v2`.
It takes a few milliseconds and finds a little less. Use `--models --fast` for
it, or `load(fast=True)`.

To keep them elsewhere, use `teresis agent-models --dir DIR` and then
`--models DIR`. `--models` cannot be combined with `--embed-model`. A file
binds to its first embedding model, as described above, so start a new
journal when you change encoders. Old text-only records get no vectors.

In Python, `load` returns the encoder and one reader. Give them to the store as `embedder=` and
`reader=`.

```python
from teresis.agent_models import load
from teresis.agent_store import AgentStore, Entry

encoder, reader = load()  # or load("DIR"), load(fast=True)
with AgentStore("recall.agent", embedder=encoder, reader=reader) as store:
    store.write("import", [Entry("chat/7:12", "When is the car due for service?"),
                           Entry("chat/7:13", "Friday at nine.")])
    print([r.key for r in store.recall("automobile maintenance")])
```

## How recall ranks

`recall` works on one view of the branch.

1. It takes up to 50 candidates by words and 50 by meaning, or `k` of each if
   `k` is larger.
2. It subtracts the average similarity to the query. Every record is a little
   like any question, and this removes that part.
3. A strong match supports the live records around it in the same thread. A
   neighbor gains only as far as it matches the query itself. This step needs
   vectors.
4. The reader, if there is one, rereads the best 20. It sees each one with the
   previous live line of its thread.
5. It spreads the best 20 over threads. Each result costs the lines within 16
   numbers of it some score. Long texts pay more than short ones, because a
   short line often needs its neighbors to make sense. However many results are
   near a line, it loses at most 0.3, so an answer can follow its question.
6. If the line after a top-3 result is short and already in the best 20, it
   gets fifth place.

The reader works after the store releases its lock, so it never delays a
writer. With neither an embedder nor a reader, `recall` is the same as
`search(text, expanded=True)`. With a reader alone it ranks by words and then
rereads. `search` results are unchanged.

A thread is a run of keys that differ only in a final number after `:`, `/` or
`#`, such as `chat/7:12` and `chat/7:13`. Other keys have no thread. Neighbors
follow the numbers, so edits and other writers never separate them. Gaps of up
to seven numbers are skipped. Erased or invalidated neighbors stop counting at
once. A read with `at=` uses the neighbors as they stood then.

Chinese and Japanese have no spaces, so they are indexed as pairs of
characters. The built-in models are English and sit out a question that is
mostly in those languages. Words alone rank it.
[Measurements](../bench/agent_chinese_japanese.md).

The reader adds time to each query. It did not help on SciFact and NFCorpus,
which are sets of separate documents. To go without it, pass only
`embedder=`. See the [method and measurements](../bench/agent_recall.md).

## Retrieval and storage

* `search(text)` uses BM25. `expanded=True` applies Teresis's native query
  parsing, stemming, phrase and relevance feedback to visible text. The
  agent engine indexes text only. Use `get` for exact keys. `search` gives no
  boost to conversation neighbors. `recall` does, within a thread.
* `Entry(key, text, vector=...)` accepts one nonzero finite vector. Use the
  same encoder and dimension for the file. `search(vector=...)` scans visible
  int8 vectors with SIMD where available. Giving both text and vector fuses
  the two top-k rankings by reciprocal rank. The scores are ranking signals.
  `at=revision` selects an earlier view. Zero selects the latest.
* `write` is an unconditional administrative operation. A batch can change
  different keys atomically. Supply existing visible input IDs. Each input
  must survive the entire transaction. `Entry(key, erase=True)` retires a
  key in that branch. Historical text remains recoverable.
* One writer holds an advisory lease across validation and both flushes.
  A frame contains a length, sequence, CRC32C checks, the complete command
  and a commit marker. A short final frame is ignored and truncated on the
  next write. A damaged complete frame fails closed. The journal assumes
  local filesystem locking and working fsync. Never replace or edit a live
  journal. Open a separate handle after a process fork.
* `checkpoint()` appends incremental term frequencies and packed int8
  vectors to the journal itself. They speed up a full replay when there is no
  open index. Recovery validates checksums, reconstructs branch and session
  state and reuses the packed vectors. The reader can release read-only
  command pages after verification and replay.
  Older term-only segments still work. They require repacking their vectors.
  Tail replay takes an exclusive handle lock. Caught-up readers share the
  handle and unchanged bitmap pages, and step aside for a waiting writer.

## Recover a missed Hermes update

Hermes owns the entries in `memories/MEMORY.md` and `memories/USER.md`.
After a built-in edit, Teresis checks the affected entries under the same
file lock Hermes uses. This protects a memory you delete and add again
when an earlier correction arrives late.

After 32 conflicting attempts, Teresis logs a warning and saves a pending
update in a private `.mirror-*` directory beside the journal. The marker
holds fingerprints and a record ID. Keep this directory private too.
Open a new writable Hermes session to retry. Teresis checks the current
profile files again before changing the mirror. It leaves unrelated entries
alone. Check the result in Studio against the original Hermes entry.

Keep the original profile available. If the source or lock is unreadable,
or the source file exceeds 1 MiB, check file ownership, permissions and
size before retrying. A full disk or 128 pending markers can prevent
saving another marker. Hosts that supply callbacks without profile files
cannot recover automatically. A repeated correction can be refused when
the original record ID changed. Check the original memory before editing
it again. Never replay a saved correction based only on matching text.

## Open many sessions at once

Every agent process opens the journal for itself. To keep that cheap the
engine writes a derived index next to it, named `team.agent-index`. All
processes map the same file. Opening checks its checksums, matches it to the
journal and replays only what was added since. Teresis refreshes the index
when replay reaches a threshold of 256 to 2,048 revisions. A bulk import
can also trigger a refresh after 16,384 new records or one sixteenth of
the indexed record count, whichever is larger. That open can be slower
than a plain replay. Call `store.index()` after importing to pay that cost
before starting a session.

The journal stays the only source of truth. You can delete the index or
leave it out of a backup. One that is missing, stale, from another file or
damaged is rebuilt. If damage is found partway through a search, the call
fails, removes the index and asks you to reopen. The index holds keys, words,
packed vectors and offsets with the same permissions as the journal. Record
bodies stay in the journal. Compaction deletes the index first.

An indexed open does not reread the covered part of the journal. Each record
body and saved request is checked when it is used, and damage fails closed
at that point. Run `store.verify()` to replay and check every byte.

Threads sharing one `AgentStore` also share flushes. Commands that arrive
during a flush go into the next one together, each with its own revision,
checks and error. Readers continue on the last durable revision meanwhile.
Separate processes still flush separately. A shared flush writes a group
frame that version 0.8.0 refuses to open, so upgrade every process that uses
a file before sharing a store between threads. See the
[measurements](../bench/agent_fleet.md).

## Limit revision history

History stays available until explicit maintenance. To keep the most recent
1000 journal revisions, stop old clients, take a backup and run

```sh
teresis agent-compact --db team.agent --keep-revisions 1000
```

Python applications can call `store.compact(keep_revisions=1000)`. The return
value is the oldest readable revision, or zero for an empty store. A revision
is one committed frame, including reads, acknowledgments and checkpoint
segments. The window advances on each maintenance run. Between runs the file
continues to grow.

Compaction replaces the file atomically after flushing a complete snapshot
under the writer lease. It also flushes the directory. The calling Python
handle reopens automatically. Other handles must reopen. Use one local path
without hard links. Upgrade all processes before writing new checkpoints,
using named embeddings or compacting. Older experimental builds cannot read
the new frames safely. A failed operation after replacement can leave the new
file installed. Reopen and verify before retrying.

Compaction preserves stable IDs, live branches including sealed ones, fork
bases needed for merge decisions, observed evidence and pending corrections.
Old read revisions expire. An old request ID stays reserved even when its
result has expired. Sync and reconsider the operation before issuing a fresh
request. Within the window the original reply remains available.

This limits historical views and unreferenced record bodies. Current data,
keys, branch and session metadata, pinned evidence and reserved IDs can
still grow. Allow space for both files and memory for the replacement
snapshot. Compaction drops old posting checkpoints. Call `checkpoint()`
again for faster subsequent opens. There is no physical erasure guarantee,
branch access control or authenticated storage. See the [follow-up
measurements](../bench/agent_followup.md) and [initial evaluation](../bench/agent_engine_results.md).
