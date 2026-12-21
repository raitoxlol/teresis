# Try Teresis 0.8.0

Try a change of plan before connecting Hermes Agent. Both demos use temporary
data and work locally without a model.

## 1. Clean-room install

Requires Python 3.10 or later. Use an empty directory for these checks.

```sh
python3 -m venv .venv-teresis
source .venv-teresis/bin/activate
python -m pip install teresis==0.8.0
teresis --version
```

The commands below assume this virtual environment is active. In a new shell, run `source .venv-teresis/bin/activate` in the same directory first.

### Find a decision and its source

Run `teresis ui --demo`. Studio opens a temporary project with fictional notes
and chats. Leave the project set to `project/atlas`.

1. Open **Ask** and choose **Where do we meet?** You should see Saturday at
   10 am at North Pier. The Friday plan should be absent.
2. Open **Sessions** and search for `Friday`. Open the result.
   The harbour survey conflicted with the Friday meeting. The following messages
   show the group choosing Saturday.
3. Return to **Resume**. Check that `project/atlas` is still selected. Compare
   `before-fieldwork`. One meeting changed and two records were added.

### Try editing the practice project

Open the North Pier meeting, use **Preview restore** and save Friday as a new
version. Check that Saturday remains in the history. In **Ask**, try the ferry
and ticket booth questions. The ferry has a cited departure time. The booth has
two competing colours. Check that **Copy citations** keeps both records and the warning.

In **Blocks**, create a note called `route` with a limit of 64 characters. Try one extra
character and check that the form keeps the text and disables **Save block**. Save a short
note. Open it for editing in two tabs. Use **Add a line** in one tab, then try to save
the older draft in the other. The older form should retain your text and report the change.
Refresh and confirm that only the appended version was saved.

Stop the server with Ctrl+C to discard the project.

### Catch an outdated reminder

This optional command is in the source checkout. The 0.8.0 package only
includes the Studio demo. In a separate terminal at the root of the checkout,
use [uv](https://docs.astral.sh/uv/) to run the new command in isolation.

```sh
uv run --no-project --with . teresis demo
```

For the native check, run the command with `TERESIS_BUILD_MMAP=1` and a C++
compiler. Add `--no-cache` after `uv run` if you already built without it.

A planner reads a Friday meeting time. The organizer moves
the meeting to Saturday. Teresis checks the original notes in SQLite and should
flag only the time. The place is still North Pier.

If the C++ extension is installed, the demo also reopens a temporary `.agent`
file, tries to save the Friday reminder and checks that the engine refuses.
The planner reviews the change and saves Saturday at 10 am. A Python-only
installation says it skipped this last check. Any failed check exits with
an error. Append `--json` to the command above for the result in a script.

From a source checkout you can also run `python examples/project_resume.py`.

Optional local semantic search (if Ollama is running locally):

```sh
ollama pull all-minilm
export TERESIS_EMBED=ollama
export TERESIS_EMBED_MODEL=all-minilm
```

## 2. Clean-room Hermes onboarding (isolated home)

Never test against a live Hermes profile first. Both options below work inside a disposable `HERMES_HOME`. `mktemp` makes a new directory each time, so a re-run never reuses or overwrites an earlier test config. Run one of the two.

Option A: write the config of a disposable Hermes home yourself.

```sh
unset HERMES_HOME
HERMES_HOME="$(mktemp -d -t teresis-hermes-XXXXXX)" && export HERMES_HOME
[ -n "${HERMES_HOME:-}" ] && teresis hermes install --home "$HERMES_HOME"
[ -n "${HERMES_HOME:-}" ] && cat > "$HERMES_HOME/config.yaml" <<'EOF'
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
```

The quoted heredoc writes `$HERMES_HOME` literally; the Teresis provider expands it.

Option B: activate on a named profile (needs the `hermes` CLI on `PATH`). The database is validated before any config is written. The profile is created inside a disposable home, with no shell alias. Some Hermes installs prepare dependencies (a download) the first time they see a new home.

```sh
unset HERMES_HOME
HERMES_HOME="$(mktemp -d -t teresis-hermes-XXXXXX)" && export HERMES_HOME
[ -n "${HERMES_HOME:-}" ] &&
  hermes profile create teresis-test --no-alias &&
  teresis hermes install --activate --profile teresis-test --db "$HERMES_HOME/test.db" --dry-run &&
  teresis hermes install --activate --profile teresis-test --db "$HERMES_HOME/test.db"
```

Keep `HERMES_HOME` set for any later `hermes` command against this test profile, and `unset HERMES_HOME` when you are done. Without it, `hermes profile create` writes to your real Hermes home and can copy API keys and logins from your current profile into the new one.

Option A leaves turn capture and automatic extraction off. Option B enables turn capture
on first activation and imports existing `MEMORY.md` and `USER.md` files. Add
`--no-capture-turns --no-import-existing` to both activation commands to opt out.
Automatic extraction stays off by default.

## 3. Five-minute walkthrough (save, recall, correct, forget)

Everything here lives in a new disposable directory. Run the blocks in order, in the same shell; the ids are captured into variables.

```sh
export TEST_DIR="$(mktemp -d -t teresis-walkthrough-XXXXXX)"
export TEST_DB="$TEST_DIR/walkthrough.db"

# Save
teresis --db "$TEST_DB" remember "Staging database runs on pg-staging-01" --scope project/demo --key staging.db

# Recall (returns id and revision)
teresis --db "$TEST_DB" recall "staging database" --scope project/demo --json
ID="$(teresis --db "$TEST_DB" recall "staging database" --scope project/demo --json |
  python3 -c 'import json, sys; print(json.load(sys.stdin)[0]["id"])')"

# Correct (creates a new version, keeps history, stamps human provenance)
NEW_ID="$(teresis --db "$TEST_DB" update "$ID" "Staging database runs on pg-staging-02" --json |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')"

# Inspect version history and provenance receipt
teresis --db "$TEST_DB" history "$NEW_ID"
teresis --db "$TEST_DB" why "$NEW_ID"

# Hard forget (deletes row, predecessor chain, FTS/trigram entries, orphan entities, and scrubs WAL)
teresis --db "$TEST_DB" forget "$NEW_ID" --hard
teresis --db "$TEST_DB" recall "pg-staging" --scope project/demo   # no memories
```

Optional Obsidian round trip and health check (same shell):

```sh
teresis --db "$TEST_DB" remember "Staging deploys happen on Tuesdays" --scope project/demo
teresis --db "$TEST_DB" vault export "$TEST_DIR/vault"
teresis --db "$TEST_DB" vault import "$TEST_DIR/vault" --dry-run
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
- **Multi-machine sync without vector clocks.** Causal tombstone cutoffs (`row_updated_at`) and deleted-version hashes handle clock skew and duplicate saves, and sync preserves supersession/soft-delete continuity on peer metadata updates. However, if two machines with skewed clocks both substantively edit the same memory before one deletes it, they can still disagree.
- **Mixed versions.** An older Teresis build that receives a tombstone naming deleted versions removes only those exact versions, not other stale copies. Upgrade every synced machine.
- **Pre-RC data compatibility.** Tombstones created before this RC have no `claim_hash` (for blocking re-import of untagged Obsidian notes) and no deleted-version hashes, and pre-RC entity links count as inferred until re-linked or rebuilt with `teresis entities --rebuild`.
- **Vault non-hardlink filesystems (vfat, exFAT, some network shares).** Before moving an existing note, export probes that it can be hard-linked. If not, it moves nothing: changed notes, the vault manifest and the notes of forgotten memories stay as they are, new notes are not created, and the report lists each one. Delete a forgotten memory's note yourself, or keep the vault on a filesystem with hard links.
- **Interrupted vault export.** If export is killed, or a link fails after the probe, a note can be left under a hidden `.teresis-bak` (or `.teresis-del`) name. While such a copy is in the vault, `vault import --accept-deletes` does not treat that note as deleted and says where the copy is. Rename it back to keep the note, or delete the copy too to delete the memory.
- The [Hermes catalog](https://hermesagent.com/marketplace/teresis) pins a reviewed version. Check that version when testing the marketplace install.
- Live multi-turn LLM evaluation against a Hermes gateway daemon and upstream Hermes `turn_origin` metadata still need end-to-end verification.
