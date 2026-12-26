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
- Turn capture, extraction, compaction checkpoints and delegation episodes are off by default. Enable them separately with `capture_turns`, `auto_extract`, `pre_compress_checkpoint` (counts only), `pre_compress_dialogue` (messages), and `capture_delegations`. The last option replaces formerly unconditional delegation capture; existing explicit true settings for other options remain effective. `on_memory_write` still mirrors explicit Hermes memory-tool operations; explicit Teresis tools write, recall can update access metadata, and optional embedding/indexing can write vectors. These defaults do not suppress Hermes' own session storage or other plugins. Old rows and offers are not deleted.
- A content update retains the original absolute expiry unless `expires_at` is explicitly changed using the store API. Expiry hides a current row from normal recall, but does not itself physically erase it or its history; retention cleanup and backups require separate handling. Embeddings, the operator CLI review, and other pre-existing paths remain; none is newly certified safe. No semantic recall, crash/power-loss, concurrent multiwriter, model-driven behavior, production performance or deployed runtime has been proven here.
- A duplicate save reinforces the existing row and does not apply a newly supplied TTL. Use an explicit update to change expiry; do not rely on repeated saves to enforce a retention deadline.
- PR #28 base `06e074bedafcc1c1e636a32270afa64d582e2376`; privacy commit `3d29a3608a724784587cf3767137b5ee431aef92` was inspected in the separate `/home/nuc/teresis` repository. Its default conflict scope fix is already present in candidate `2effb87`; its own/shared/global/foreign conflict tests are reconciled in `tests/test_minimal_native.py`. This change additionally filters unauthorized inherited scopes in recall, context and prefetch.

## Design reference

Inspected Holographic's MIT-licensed [`history.py` at c810ff064b0c28a47ab5131a06feca027686a931](https://github.com/itpartypattaya/hermes-plugin-holographic/blob/c810ff064b0c28a47ab5131a06feca027686a931/history.py): it separates current facts and fact versions, uses SQLite/FTS5, records correction versus actual change, and erases version chains on forget. This candidate reuses Teresis' existing version chains instead of copying Holographic code; Teresis does not model Holographic's valid-time semantics or claim equivalent behavior. Basic Memory was not demonstrated to be a native Hermes memory provider and is not used here.

Basic Memory's [source at ffac6ff](https://github.com/basicmachines-co/basic-memory/tree/ffac6ff75e023d6409c23a2ee6c9dfa6c9cad8d7) is AGPL-3.0-or-later, uses Markdown notes with a searchable index and exposes MCP note operations. Its note model and service dependency are not a demonstrated drop-in for this provider, and copying its code would raise distribution obligations. Neither external project is a dependency or has its code copied into this candidate. Existing `bench/compare.py` and `bench/results/` report retrieval benchmarks, not proof of end-to-end agent reliability; the Basic Memory benchmark used its index rather than the complete note workflow, while the historical Holographic adapter did not exercise the current explicit history API.
