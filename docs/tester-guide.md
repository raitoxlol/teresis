# Teresis External Tester Guide (Local Release Candidate)

Teresis is a local, zero-dependency SQLite memory store for AI agents (Hermes Agent, Claude Code, Codex, Cursor, HTTP API, CLI, and two-way Obsidian vault sync). No cloud service or LLM calls on write are required.

## 1. Clean-room install

Requires Python 3.10+ (standard library only). From a checkout of this branch:

```sh
python3 -m venv .venv-teresis
.venv-teresis/bin/pip install -e .
teresis --version
```

Optional local semantic search (if Ollama is running locally):

```sh
ollama pull all-minilm
export TERESIS_EMBED=ollama
export TERESIS_EMBED_MODEL=all-minilm
```

## 2. Clean-room Hermes onboarding (isolated profile)

Never test against a live Hermes profile first. Use a disposable `HERMES_HOME` or an explicit dedicated profile with its own SQLite path:

```sh
# Option A: completely isolated disposable Hermes home
export HERMES_HOME="/tmp/teresis-hermes-test"
mkdir -p "$HERMES_HOME"
teresis hermes install --home "$HERMES_HOME"
cat > "$HERMES_HOME/config.yaml" <<'EOF'
memory:
  provider: teresis
plugins:
  teresis:
    db_path: "$HERMES_HOME/teresis.db"
    scope: "hermes/test"
    extra_scopes: "user"
    capture_turns: false
    auto_extract: false
EOF

# Option B: activate on one existing named Hermes profile (validates DB before writing config)
teresis hermes install --activate --profile <your-test-profile> --db /path/to/test.db --dry-run
teresis hermes install --activate --profile <your-test-profile> --db /path/to/test.db
```

Defaults are explicit-tool-first (`capture_turns: false`, `auto_extract: false`, numbered in-chat review disabled) so Teresis does not silently capture turns unless you opt in.

## 3. Five-minute walkthrough (save, recall, correct, forget)

Using a disposable database (`TEST_DB=/tmp/teresis-walkthrough.db`):

```sh
export TEST_DB=/tmp/teresis-walkthrough.db

# Save
teresis --db "$TEST_DB" remember "Staging database runs on pg-staging-01" --scope project/demo --key staging.db

# Recall (returns id and revision)
teresis --db "$TEST_DB" recall "staging database" --scope project/demo --json

# Correct (creates a new version, keeps history, stamps human provenance)
teresis --db "$TEST_DB" update <ID> "Staging database runs on pg-staging-02"

# Inspect version history and provenance receipt
teresis --db "$TEST_DB" history <NEW_ID>
teresis --db "$TEST_DB" why <NEW_ID>

# Hard forget (deletes row, predecessor chain, FTS/trigram entries, orphan entities, and scrubs WAL)
teresis --db "$TEST_DB" forget <NEW_ID> --hard
teresis --db "$TEST_DB" recall "pg-staging" --scope project/demo   # empty
```

Optional Obsidian round trip and health check:

```sh
teresis --db "$TEST_DB" vault export /tmp/teresis-vault
teresis --db "$TEST_DB" vault import /tmp/teresis-vault --dry-run
teresis --db "$TEST_DB" doctor
```

## 4. What is verified vs. what is not

- **Verified locally (this branch):**
  - Core behavior, holdout, regression, and native Hermes provider tests (save, recall, optimistic-concurrency update, history, receipts, cross-profile & desktop MCP isolation, causal sync, atomic Obsidian vault import/export, activation preflight, network bind auth).
  - Clean-room disposable Hermes `MemoryManager` + `AIAgent` synthetic chat loop (save → recall → correct → forget + raw DB/WAL scrub).
  - Retrieval-only benchmarks on LoCoMo (1,536 Qs) and LongMemEval_s (n100 subset) measure **session/turn retrieval (`Recall@5`, `Recall@10`, `NDCG@10`)**, NOT end-to-end LLM answer accuracy. Do not compare retrieval numbers directly against cloud systems' LLM-judged QA accuracy.

## 5. Known limitations (candid)

- **Shared SQLite isolation is application-level, not an OS security boundary.** Private `hermes/<profile>` scopes are enforced in MCP and the Hermes provider (and desktop `teresis serve --scope global` blocks them unless `--all-profiles` is passed), but any process with filesystem read/write access to the SQLite file can read it directly. Use separate DB files and OS permissions for strict tenant isolation.
- **Physical erasure on hard forget is best-effort while readers hold snapshots.** SQLite deletes commit immediately and FTS/trigram indexes are optimized, but `PRAGMA wal_checkpoint(TRUNCATE)` cannot truncate the WAL while another connection holds a read transaction (it logs a warning and retries on the next commit and on `close()`). Hard forget cannot erase OS backups, snapshots, or copies outside Teresis.
- **Multi-machine sync without vector clocks.** Causal tombstone cutoffs (`row_updated_at`) handle clock skew and duplicate saves, and sync preserves supersession/soft-delete continuity on peer metadata updates. However, if two machines with skewed clocks both substantively edit the same memory before one deletes it, they can still disagree.
- **Pre-RC data compatibility.** Tombstones created before this RC have no `claim_hash` (for blocking re-import of untagged Obsidian notes), and pre-RC entity links count as inferred until re-linked or rebuilt with `teresis entities --rebuild`.
- **Vault non-hardlink filesystems.** Vault replacement uses `dir_fd`-anchored move-aside + atomic `os.link` (no-replace) + `fsync`. On filesystems that forbid hard links, replacements refuse cleanly and restore the original file, while a mid-race changed file may remain under a hidden `.teresis-bak`/`.teresis-del` name rather than being lost.
- **Not yet proven end-to-end:** live multi-turn LLM evaluation against a real Hermes gateway daemon, Hermes plugin catalog admission (`NousResearch/hermes-agent #159692`), and upstream Hermes `turn_origin` metadata.
