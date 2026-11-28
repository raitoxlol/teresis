# Minimal Hermes memory candidate (local evaluation only)

This is an explicit-tool workflow on top of the native Teresis memory provider, not a replacement for Hermes' built-in memory or a claim of production readiness. The candidate keeps PR #28's integrations and uses its existing SQLite/FTS implementation. It fixes explicit corrections that previously left the original active if the replacement was already present, and scopes an otherwise database-wide conflict query. It does not implement Holographic's complete history model.

## Workflow

In a disposable Hermes home, configure an absolute `plugins.teresis.db_path` inside that home, `scope: hermes/<unique-name>`, `extra_scopes: ''`, the defaults `capture_turns: false` and `auto_extract: false`. Load the candidate as a native provider; no embedding service is required. Save one statement using `memory_remember`, optionally with a stable `key`. Search with `memory_recall`. Use `memory_update` on the returned current ID to correct it, then `memory_history` on the returned ID to inspect the versions. `memory_forget` on the **current** ID defaults to hard deletion of its predecessor chain; confirm the returned count and search/history afterward. Forgetting an older ID does not mean its newer successor was erased. Keys identify slots, not authorization. Numbered in-chat review is disabled, including previously pending offers; existing candidate rows and offer files are not deleted. The separate operator CLI review remains available.

## Reproduce

From this checkout, with an existing Hermes source environment and no live profile access:

```sh
mkdir -p .test-tmp
export TMPDIR="$PWD/.test-tmp"
export HERMES_NATIVE_SOURCE=/absolute/path/to/hermes/source
PYTHONPATH=src python3 -m unittest discover -s tests -q
```

`tests/test_minimal_native.py` creates disposable homes and a single disposable DB, loads the actual provider via Hermes' `plugins.memory.load_memory_provider` and `MemoryManager`, and starts separate Python processes. It checks default-disabled turn capture/extraction and inactive stale numbered offers, plus profile, configured extra, global, and excluded foreign-scope conflicts. It checks the resolved DB path before any test write, save, restart/recall, correction to already-existing text, history, cross-profile read/update/forget denial, scoped conflicts, hard delete, and a further restart. Other native tests also run when `HERMES_NATIVE_SOURCE` is set. This is provider/manager integration, not an LLM conversation or gateway test.

## Boundaries and limitations

- Scope filtering is application logic, not an OS security boundary. Shared scopes (`global`, `user`, `project/...`) are intentionally accessible, and `global` is inherited. Use separate database files and OS permissions for real isolation. The broader provider exposes aggregate `memory_stats` from the entire shared DB even when its scope breakdown is filtered; counts are not isolated. The disposable test exercises only the listed operations, not every endpoint or concurrent attacker.
- Hard delete removes database rows, predecessor versions, search entries and tries to scrub SQLite/WAL. It is not a guarantee of physical erasure from backups, snapshots, logs, filesystem copies or storage media. Independent duplicate facts and other copies are not removed. Secure handling of those is the operator's responsibility.
- Turn capture and extraction remain supported by explicit opt-in; previously configured true values remain effective. Compaction checkpoint episodes and delegation episodes remain enabled separately by default, so this is not a complete no-automatic-write mode. Embeddings, the operator CLI review, and other pre-existing paths remain; none is newly certified safe. No semantic recall, crash/power-loss, concurrent multiwriter, model-driven behavior, production performance or deployed runtime has been proven here.
- Base is PR #28 commit `06e074bedafcc1c1e636a32270afa64d582e2376`. The requested privacy commit `3d29a3608a724784587cf3767137b5ee431aef92` is in a separate repository and has not been reconciled into this candidate. Do not deploy or merge this candidate until that commit is recovered and reconciled.

## Design reference

Inspected Holographic's MIT-licensed [`history.py` at c810ff064b0c28a47ab5131a06feca027686a931](https://github.com/itpartypattaya/hermes-plugin-holographic/blob/c810ff064b0c28a47ab5131a06feca027686a931/history.py): it separates current facts and fact versions, uses SQLite/FTS5, records correction versus actual change, and erases version chains on forget. This candidate reuses Teresis' existing version chains instead of copying Holographic code; Teresis does not model Holographic's valid-time semantics or claim equivalent behavior. Basic Memory was not demonstrated to be a native Hermes memory provider and is not used here.
