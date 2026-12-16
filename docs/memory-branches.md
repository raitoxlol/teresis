# Memory branches (prototype)

Use one SQLite file and one exact scope, such as `project/atlas`. Give each task its own branch
name (for example `claude-code/task-42`, `codex/task-43` or `hermes/task-44`). Each branch starts
with a frozen copy of its parent's memories. Normal Teresis commands still read and write
`main`; use the branch commands explicitly for staged task writes.

```sh
teresis branch fork codex/task-43 --scope project/atlas
teresis branch remember codex/task-43 "Atlas release bundles include a checksum." --scope project/atlas
teresis branch recall codex/task-43 "release checksum" --scope project/atlas
teresis branch diff codex/task-43 --scope project/atlas
teresis branch merge codex/task-43 --scope project/atlas
```

- `fork --parent NAME` forks another open branch. `diff` compares against the fork point, not
  the moving parent. `list` shows open and merged branches. `delete NAME` discards a leaf branch
  without changing its parent; delete children first.
- `merge` always targets the fork parent. It refuses edits that diverged since the fork and
  likely contradictions with live target memories (different values for the same key or a
  correction recognized by Teresis's claim rules). It does not try to resolve conflicts or
  infer contradictions between arbitrary sentences.
- For known recall, repeat `--probe "query" EXPECTED_MEMORY_ID` on merge. Each expected ID
  must appear in the target's top `-k` (default 8) before the merge and keep its rank or improve
  afterward. If you supply no probes, there is no recall baseline to check. The gate uses
  Teresis's offline lexical retrieval at a fixed time, with no embeddings, reranker or entity
  expansion. A blocked CLI merge exits 1 and reports its reason without publishing any changes.
- Save the returned `merge_id` for `teresis branch rollback MERGE_ID --scope project/atlas`.
  Rollback is transactional and refuses if the target changed since that merge (ordinary
  recall bookkeeping does not count). It does not reopen the source branch. Later forks keep
  their staged work: if they replaced a withdrawn version, that replacement still follows
  the restored predecessor and is subject to the normal merge gates.

**MCP / Hermes:** use `memory_branch` with an `op` (`fork`, `list`, `remember`, `recall`,
`diff`, `merge`, `rollback` or `delete`), an exact `scope`, and `name` for branch operations.
For example, `{"op":"merge","scope":"project/atlas","name":"codex/task-43","probes":[{"query":"release owner","expected_id":"ID","k":5}]}`.
Rollbacks take `merge_id` instead of `name`. The launcher’s existing scope permissions apply.
For a native Hermes provider to participate in the same store, configure its `db_path` to
the shared database and allow access to the project scope.

**Python:**

```python
from teresis import MemoryStore
from teresis.branches import RecallProbe

with MemoryStore("memory.db") as store:
    branches = store.branches("project/atlas")
    branches.fork("hermes/task-44")
    branches.remember("hermes/task-44", "Atlas stores artifacts in the release directory.")
    result = branches.merge("hermes/task-44",
                            probes=[RecallProbe("release owner", expected_id="ID", k=5)])
```

Branch names are not an access boundary. The prototype snapshots one exact scope per branch
and rebuilds its lexical index in memory as needed; use it for bounded task scopes. It stages
`remember` operations (including keyed or explicit replacement), not arbitrary store mutations.
Dependency edges stay with the branch until merge and still support belief revision in its
lexical worktree. Merging into main indexes newly published live memories with the store's
configured encoder, if any; staging and recall probes never call it.
Pending review candidates, Hermes native dialogue pointers and managed block writes are not
branch workflows. Branch data is local to the SQLite file and isn't exported or synced as a
branch; main memories published by a merge follow the existing sync and export rules. Hard
forgetting a main memory also discards branches and undo records that retained a copy of it.
