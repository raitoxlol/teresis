# Changelog

## [v0.9.1](https://github.com/raitoxlol/teresis/releases/tag/v0.9.1) (2027-01-02)

### Before deleting memories on 0.9.0

**Avoid confirming a deletion by description.** With only “Atlas production database port 6600” saved, asking MCP `memory_forget` to delete “Atlas production database port 4400” with `confirm=true` can erase the 6600 record. A matching revision alone does not catch the wrong number. The default hard delete also removes earlier versions.

Preview with `query` and no confirmation. Check the full text and scope. If the intended record is missing, stop. Otherwise call `memory_forget` with only its `id` and `expected_revision` from the preview. If the revision has changed, review the record again.

### Fixed

- A confirmed MCP deletion now leaves the record in place when a requested number contradicts the match. It also checks for conflicting directions, negation and reversed roles. The reply lists candidates for review. Upgrading cannot restore previously deleted records.
- Teresis keeps instructions such as “before deployment” and “after deployment” separate. Corrections remain reachable by key after reopening a project.
- Hermes edits and removals target the mirrored memory when a transcript repeats its text. A numeric message reference that triggers payment card redaction can still resolve against the original message.
- Edited Unicode tags match after restart. Search finds both literal and normalized spellings such as `ＡＰＩ` and `API`.

### Setup and native journals

- [Connect a coding agent](docs/guide.md#wire-every-agent-at-once-teresis-setup--teresis-doctor) with `teresis setup --list`, preview changes with `--dry-run` and check recall across two servers with `teresis doctor --proof`. Setup now supports Gemini CLI. Disconnect a default launcher with `teresis setup --remove --only gemini`. The SQLite file stays in place.
- Hermes setup and diagnostics now use the process environment without opening profile secrets. For shared stores, give the CLI the same TERESIS_DB as Hermes or configure an absolute path in Hermes.
- [Standalone C++](docs/agent-engine.md) can read a private journal directly with `teresis-agent recall --db project.agent "atlas/check-in"`. Existing SQLite workspaces need no migration.
- [Blood](experiments/blood/SESSION_BENCHMARKS.md) remains a separate experiment. It built large indexes faster in the paired tests. C++ remains the default and was faster for short indexed sessions. Blood does not support terminal recall.

## [v0.9.0](https://github.com/raitoxlol/teresis/releases/tag/v0.9.0) (2026-12-27)

Existing installations keep using SQLite. No migration is required.

### Added
- **Check a native journal.** Run `teresis agent-verify --db FILE.agent` to verify a journal without changing it. The native agent launcher and this check work without Python's SQLite module.
- **[Private journals for Hermes and Studio](docs/agent-engine.md#use-one-journal-in-hermes-and-studio).** Both can read and write one C++ journal without SQLite. Preview a private profile copy with `teresis agent-migrate --hermes-home PATH --dry-run`. Studio shows the active filename, retains drafts after a conflicting save and explains what Forget leaves on disk. Existing profiles keep their original data.
- **More context across conversations.** `AgentStore.context` and the `memory_context` MCP tool keep the best 10 results whole and prioritize the user's words in the next 50. A model answered 464 of 500 LongMemEval_s questions correctly, up from 438 at a similar token count. The same questions informed tuning. [Results and limits](docs/agent-engine.md#give-a-model-more-to-answer-from).
- **Evidence for decisions.** Agents can [trace a chain of facts](docs/agent-engine.md#follow-a-chain-of-facts), quote the original words, recheck conclusions after edits and [count dated events](docs/agent-engine.md#count-events-and-check-dates) without a model.
- **Experimental native storage.** On Linux and Apple Silicon, try [SQLite-free storage](docs/mmap-engine.md) with `teresis mmap`. Check eligibility with `teresis mmap migrate --dry-run` before writing to a new file. Keep the original database for recovery.
- **[Standalone agent migration](docs/agent-engine.md#move-a-project-to-the-standalone-agent).** `teresis agent-migrate` copies one trusted SQLite scope's facts to a new `.agent` journal. Use `--with-history` to include earlier fact versions. Permissions and later edits stay in SQLite. [`teresis-agent verify --db team.agent`](docs/agent-engine.md#run-it-without-python) checks the entire journal, including the final write, without opening a server or rebuilding the index.

### Changed
- **Busy native sessions.** Agents watching many keys can process a small correction without revisiting every key. When many branches edit the same records, Teresis can reject conflicting merges sooner.
- **Large native journals.** Teresis now builds an index after a large bulk import even when it took only a few writes. The first open can take longer and use more disk space. [Later opens replay less history](bench/native_cutover.md#opening-a-bulk-journal).
- **Working across sessions.** Agents spend less time reopening sessions and checking unrelated edits. Studio compares repetitive revision histories faster.
- **Private journal search.** Copy a key from Studio and search for it in Studio, Hermes or `teresis recall` to see the current value first. Repeated reads reuse safety checks for identical content. Hermes checks for duplicates inside the native engine.
- **Native search and checkpoints.** [Measured results](bench/native_cutover.md) for ambiguous speaker questions, small updates to large journals and partial-word searches with early matches.
- **Large histories.** Hermes can stop reading once it finds enough live messages. Opening a mixed English and Japanese history takes less work, and recent sessions can be read in activity order.
- **Studio.** Searches and edits keep keyboard focus. Switching views reuses project lists, and large lists transfer fewer bytes over slow connections.
- **Large exports.** Peak memory for a [200,000-record standalone Python export](https://github.com/raitoxlol/teresis/pull/232) fell from 483 MiB to 29 MiB. The export uses temporary disk space.
- **Experimental Blood agent.** The separate [Blood build](experiments/blood/README.md) adds model-based search and compaction. It replays checkpoints faster. C++ remains the default standalone program and still opens short sessions with an existing index faster in [the Linux comparison](experiments/blood/SESSION_BENCHMARKS.md).

### Fixed
- A delayed Hermes correction or removal could overwrite an identical entry added later. Teresis now checks the profile's current memory and [recovers missed updates](docs/agent-engine.md#recover-a-missed-hermes-update) after repeated conflicts.
- `teresis recall` and `teresis doctor` recognize an existing native workspace without creating an empty SQLite database beside it.
- Reusing a forgotten key starts a fresh history, including after a branch merge. Private profile copies skip forgotten and expired fact histories and recheck profile permissions before publishing. Studio hides unsafe records without blocking access to other memories.
- Memory writes and sync preserve changes to signs, numbers and limits. Out-of-order corrections keep both agents' edits.
- Approvals apply to the exact proposed replacement, kind and importance. Goal events that look like credentials are rejected before they enter the queue.
- Query previews leave records in place. Rebuilding an index preserves manual labels, and tag filters match literally.
- A compacted `.agent` file that was altered and given valid checksums could crash the engine on open. A key with no history, or with another key's record, is now refused as a damaged journal.

## [v0.8.5](https://github.com/raitoxlol/teresis/releases/tag/v0.8.5) (2026-12-23)

### Fixed
- **Hermes checkpoint privacy.** The original checkpoint option again saves counts and session metadata only. Saving messages requires a [separate opt-in](docs/guide.md#upgrading-hermes-checkpoints-to-085). Existing records stay in place.
- **Past sessions.** Recall follows replacement decisions across pages. A successful sync retires deleted and rewound quotes. Unavailable sources keep their last snapshot. See [past sessions](docs/past-sessions.md).

## [v0.8.4](https://github.com/raitoxlol/teresis/releases/tag/v0.8.4) (2026-12-23)

### Added
- **Agent memory without Python.** `teresis-agent` is the `teresis agent` MCP server as one small program. It gives the same replies, applies the same safety checks and shares the same files. Download it for Linux or Apple Silicon from the release, or build it from source. [Guide](docs/agent-engine.md#run-it-without-python).

## [v0.8.3](https://github.com/raitoxlol/teresis/releases/tag/v0.8.3) (2026-12-23)

### Added
- **Models for agent recall.** `teresis agent-models` downloads small, checksummed models, about 240 MB. The engine runs them itself. Use them with `teresis agent --models`, or pass `embedder=` and `reader=` to `AgentStore`. [Guide](docs/agent-engine.md#use-the-built-in-models).

### Changed
- **Agent recall ranks differently.** With an embedder or a reader, `AgentStore.recall` and `memory_find` combine words and meaning in a new way. Keys such as `chat/7:12` and `chat/7:13` form a thread, and live neighbors inform each other. A reader can reread the best 20. `search` results are unchanged. The reader did not help on SciFact and NFCorpus. [Method and measurements](bench/agent_recall.md).
- **Agent sessions open in milliseconds.** The `.agent` engine keeps a derived `-index` file that every process maps. At 250,000 memories an open drops from about 5 s to 11–18 ms, and memory per process from about 1.2 GB to 61 MB. Rankings are unchanged. The first open after enough new writes builds the file and takes slightly longer than before. [Measurements and limits](bench/agent_fleet.md).
- `AgentStore.recall` with an embedder or a reader can give fifth place to the next numbered line in a top result's thread, if it already ranks in the best 20. On the tuning half of LoCoMo, questions with every needed line in the top five rose from 62.11% to 64.21% with the reader. `search` is unchanged. [Numbers and limits](bench/agent_recall_multi.md).
- `AgentStore.recall` no longer lets several long messages from one conversation fill the top places. On LongMemEval, that had left out other conversations a question needed. [Numbers and limits](bench/agent_recall_multi.md#one-conversation-must-not-fill-every-place).
- `AgentStore.recall` no longer pushes out a long answer because its question was found too. On 100 ShareGPT questions the answer is in the first eight results for 95% instead of 79%. Other sets barely moved. [Numbers and limits](bench/agent_recall_multi.md#an-answer-next-to-its-question).
- **Agent memory finds Chinese and Japanese.** The `.agent` engine splits them into pairs of characters, and the English built-in models no longer reorder such questions. The answer is in the first eight results for 52% instead of 24.5% of 200 Chinese questions, and 58% instead of 37% of 200 Japanese ones. Existing files convert when opened. [Numbers and limits](bench/agent_chinese_japanese.md).
- The built-in models run about four times as fast on x86 with AVX-512 and about three times with AVX2, with the same results bit for bit. That makes room for a better default reader. `teresis agent --models --fast` uses the smaller one. [Measurements](bench/agent_recall.md#the-readers).
- Threads sharing one `AgentStore` share flushes. 32 concurrent writers go from about 157 to 2,400 durable writes per second. Upgrade every process using a file first: 0.8.0 refuses a journal that contains a shared flush.
- `AgentStore.index()` refreshes the open index at a time you choose. `AgentStore.verify()` replays and checks the whole journal.

### Fixed
- Agents that keep searching no longer starve one that saves through the same `AgentStore`.
- Opening an `AgentStore` while other processes compact it no longer fails with `journal replaced, reopen store`.

## [v0.8.0](https://github.com/raitoxlol/teresis/releases/tag/v0.8.0) (2026-12-20)

### Added
- **Native wheels.** CPython 3.10–3.14 wheels for Linux x86_64 and aarch64 and macOS arm64 include the C++20 extension. SQLite remains the default. Use `teresis mmap` or Python’s `MmapStore` to open a separate `.teresis` file. Source builds can opt in with `TERESIS_BUILD_MMAP=1`.
- **[Agent memory](docs/agent-engine.md).** The opt-in `teresis agent` MCP server keeps branch-local recall and durable read receipts in a separate `.agent` journal. Working-set prediction suggests facts an agent may need together. Suggestions alone do not create read receipts.
- **[Briefings and guarded writes](docs/mmap-engine.md#briefings-memory-that-takes-things-back).** A briefing tells an agent when a fact it saw changes or a conclusion loses support. Guarded writes reject retracted premises and unseen changes, even across processes. Use `rewind` to read an earlier commit with its original ranking or `teresis mmap serve` to share one file over MCP.
- **[Single-fact lookups](docs/mmap-engine.md#experimental-single-fact-reader).** Python callers can use the experimental `FactReader` with a local verifier to return a record ID or abstain when the evidence is weak.
- **[Long-horizon benchmarks](bench/memory_reliability.md).** Synthetic histories test recall and evidence over a simulated year. Separate process-crash tests check native recovery.
- **Resume from transcripts.** `teresis sessions recall --project "$PWD"` and `memory_sessions` with `op=recall` return recent requests and replies. Ask a question to include nearby turns and later mentions of the same ticket or file in another agent's session. Every quote has a message reference.
- **Past sessions.** `teresis sessions sync` indexes the Claude Code, Codex and Hermes sessions already on this machine into the same local memory file. Only what you and the assistant wrote is kept — no tool output and no hidden instructions — secrets are redacted, the transcripts and the Hermes database are never changed and nothing leaves the machine. Agents search with `memory_sessions` and open the conversation around a hit; named clients need a read grant on `sessions`. Studio's Sessions page searches and shows the conversations, and its button runs the same sync. After the first sync, the `memory_sessions` tool and Studio's Sessions page pick up new sessions by themselves, at most once a minute. When saved memory has no answer, `ask` points to matching past sessions.

### Changed
- Native mmap v1 batches vector scoring with SIMD, uses a striped reader-writer lock for concurrent reads and packs postings and visibility data into the `TRSREAD3` checkpoint layout.

## [v0.7.0](https://github.com/raitoxlol/teresis/releases/tag/v0.7.0) (2026-12-13)

### Added
- **Project resume.** `teresis resume` shows pins and recent facts in one scope. Save a private `checkpoint` and use `changes` to see additions, revisions and edits. Unavailable records contribute only to a count. Use `--markdown` on either report to share cited previews.
- **Cited answers.** `teresis ask` returns current records, dates and source IDs using local keyword search. It flags possible disagreements, keeps competing values together and leaves weak matches out. Available in Studio, Python, MCP, HTTP and Hermes.
- **Citation checks.** Recheck a saved brief, Ask answer or JSON report in Studio or with `teresis citations`. The `memory_check_citations` tool accepts IDs and revisions. Each reference is current, edited, replaced or unavailable. These checks never return the old text.
- **Teresis Studio.** Try `teresis ui --demo` for a disposable practice project. Studio adds a project overview, Ask, checkpoint comparisons, copy controls and restore previews. It checks for intervening edits before committing changes.
- **Conflict review.** Compare competing citations directly in Ask. Keep one version or keep both, then reopen a kept pair in Studio or the owner CLI. Reopening checks the current versions and the original dismissal.
- **Shared block editing.** Create a pinned note, append a line or adjust its character budget in Studio. CLI, Python and agent clients can require a free name or check the current revision before saving. Named CLI clients can list and edit their own scopes.
- **Merged histories.** Follow every direct predecessor of a kept memory with `history --parents` or `memory_history`. Studio lets you inspect each path separately and opens long histories in smaller sections.
- **Version restore.** `teresis restore` previews an eligible earlier version. Apply its token to create a fresh version while preserving history, current controls and the earliest expiry.
- **Agent handoffs.** Named clients can find open work, submit a text artifact and verify its exact digest or request a review. A requester approves or returns the exact draft they inspected.
- **Decision support.** Record alternative groups of required sources, preview the effect of a withdrawal or replacement, and list live blockers. Direct recall flags unsupported decisions and handoffs. Prompt assembly skips them until support returns.
- **Python project API.** `MemoryStore.project(scope, client=...)` applies the same grant and snapshot checks to project reads and conditional writes. See [the interruption and recovery example](examples/project_resume.py).
- Structured lessons in CLI, MCP and vault notes. Accountable lessons carry a condition, procedure, verification, source and optional exception. Evaluation releases the procedure when the observed condition matches and any exception is ruled out. A revoked lesson leaves active recall.
- Opt-in Hermes session-end learning queues human claims and recurring corrections for local review. Sync and JSONL transfer proposals. A full SQLite backup preserves local approval and vectors. The Hermes profile that captured a proposal indexes it after approval.
- **Owner control of agent clients.** `teresis clients grant|revoke|remove|list|show` keeps per-client read or write grants on scopes in the store. A launch held to them names the client in owner-written config: `teresis serve --client <id>` over MCP stdio, or `plugins.teresis.client` in a Hermes profile. Every tool call and Hermes hook is checked against grants read fresh per call, so a revoke applies to the next call. Self-reported names (`clientInfo`, `agent`) never select grants. Hermes profile privacy still applies on top. The HTTP API has no per-client identity. Direct SQLite access and owner CLI commands run with the owner's permissions. `teresis setup` keeps a launcher's `--client` and scopes when it re-pins Claude Code, Cursor or Codex, and refuses to rewrite one whose client option it cannot read exactly. `teresis doctor` reports the client and flags an unregistered one. For Claude Code it also reads project-local launchers (`projects.<path>.mcpServers`): it never adds or keeps an unnamed user-scope launcher next to a named project launcher, or next to launchers for different clients; it refuses with the `claude mcp` commands to fix it. Launches without a client id are unchanged. See the guide.
- **Recall by saved date.** Use `--since` and `--until` with `teresis recall`, or pass `since` and `until` to `memory_recall` or `MemoryStore.recall`. An empty query lists the newest versions first within the range.
- **Focused context.** Use `context --no-inherit --no-background --json` for pins and task matches in one scope, with token counts, IDs and revisions. The same controls are available through `memory_context` and Python.

### Changed
- Local reports including `resume`, `get`, `timeline` and `blocks list` open the database read-only and skip model setup. First reads leave missing or empty files untouched.
- On a WAL database, a checkpoint can scan up to 65,536 visible records before reserving the writer. If another edit wins the race, the save rechecks grants and membership in a fresh transaction.
- NumPy loads on the first vector calculation. Large searches stream matching rows in batches and smaller indexes share a 256 MiB vector allowance per store.
- Short cited lookups use the full-text index and rank by the words visible to the reader. Trigram search avoids a separate index lookup for each candidate and gram. Source changes recheck only affected support groups. Ask and the conflict list skip unrelated dismissed pairs.
- Prompt budgets cover headings, pins and citations. The recall index charges for previews. `memory_get` returns up to 4,000 characters per record and lists `remaining_ids` for the next call. Only displayed records receive access credit.
- Timeline, context, review, conflict detection and digest generation do less work on large stores. Existing databases gain optional read indexes on the next writable open. The schema version stays at 4.
- Indexed search skips the rest of a note's typo checks once it cannot qualify and avoids sorting every match for short result lists.
- JSONL and scoped sync exports read records and deletions from a single snapshot. Embedding backfill resumes after each batch.

### Fixed
- A block name always selects its exact scope. Appends respect the existing limit, check the combined text and refuse a changed block or a revoked grant after embedding.
- Vector search keeps equal scores in input order across batches and skips stored vectors with a different dimension.
- Timelines skip unavailable Hermes messages. Receipts omit search-only lesson text. Compact replies hide internal review and embedding state.
- Large Unicode statements fit in `memory_get` alongside missing IDs when the combined reply fits. JSONL restores keep capture aliases in the accepted scope and report the actual insert count.
- Hard deletion removes extracted relations. `maintain` clears orphaned relations left by earlier versions. Sync edits invalidate stale search data, and a late embedding cannot replace a newer version's data.
- `doctor` rolls back its probe. Opening an unrelated SQLite file fails before migrations. Sync previews leave destination databases untouched, and a plain merge reads the source without upgrading it.
- Backup and sync reject output paths that would overwrite the active database or its journal files. `sync pull` checks the bundle before replacing a saved copy.

## v0.6.5

### Changed
- **Hermes: sharing across profiles is now opt-in** (Hermes catalog review, NousResearch/hermes-agent#164420). An empty `db_path` now means `$HERMES_HOME/teresis/memory.db`, private to the profile; before it meant the shared `~/.local/share/teresis/memory.db`. Set `db_path: shared` (or a common absolute path) to share with other profiles and MCP agents. `extra_scopes` defaults to empty, and USER facts (the built-in memory tool's USER writes, extracted preferences, `teresis hermes import` of `USER.md`) go to `hermes/<profile>/user` instead of the shared `user` scope; the new `share_user_scope: true` puts them back in `user`. `teresis hermes install --activate` pins the profile database when no `--db` is given. The provider logs one warning when it creates the profile database while the old shared file still exists; nothing is copied. The standalone CLI and MCP server keep the shared default.
- Compatibility with 0.6.1: nothing is moved; profiles activated with 0.6.1 keep their database and scope, and shared `user` facts stay readable where the profile already reads `user` (its `scope` or `extra_scopes`), otherwise after you add `user` to `extra_scopes` (the provider warns; activation prints the command on some upgrade paths, not all); an empty-`db_path` profile uses `$HERMES_HOME/teresis/memory.db`, and activation without `--db` asks you to choose while that file does not exist and pins it once it does, unless set back to `shared`; same-name, same-scope profiles on one shared database still share memories. See the plugin README.
- Hermes isolation fixes from review: a profile write only checks its own destination scope for duplicates, so a readable shared `user` scope is never revised; `teresis setup --only hermes` without `--db` keeps the profile's private default; USER facts go to `hermes/<profile>/user` with the default scope and `hermes/<profile>/user/<scope>` otherwise, so a shared write scope (`project/alpha`, `hermes/team`) or a same-named profile in another Hermes home never shares them; this applies to the provider, prefetch precedence, `teresis packet` and `teresis hermes import`, and a profile USER scope is readable only through an explicit USER read scope; promotion only supersedes within one scope; after an upgrade, unread shared `user` facts are announced (provider warning; install note on some upgrade paths), never moved; `shared` honours `TERESIS_DB` from the profile `.env`; `teresis hermes install --activate` without `--db` on a profile that already uses Teresis with an empty `db_path` and no profile database stops and explains how to keep or leave the shared database, changing nothing (it cannot see the `TERESIS_DB` Hermes runs with, so it always asks). `db_path: shared` resolves like the standalone CLI: `$TERESIS_DB`, else `$XDG_DATA_HOME/teresis/memory.db`, else `~/.local/share/teresis/memory.db`.
- The Hermes provider resolves the profile home with `hermes_constants.get_hermes_home()` everywhere, including `backup_paths()`, and falls back to `$HERMES_HOME` then `~/.hermes` only without Hermes core.

### Added
- Add outcome-weighted memory strength from distinct helped agents and sessions (trusted host identity only; MCP agent/session arguments never count as identity), with stale confirmation notes in Hermes packets.
- Outcome feedback tracks which memories helped or were stale, and fresh confirmation clears the Hermes confirmation prompt.
- Vault notes and memory receipts show source citations with the date each version was added.
- `teresis history` and the Memory Studio Versions panel show word changes between versions. Use `teresis history --no-diff` to hide them.
- **`teresis dream` and `memory_dream`** report pending candidates, likely duplicates, contradictions, and recently superseded keyed facts without writing to the store.
- **`teresis conflicts`**: the `memory_conflicts` tool's contradiction list on the command line (`--scope`, `--limit`, `--json`).

### Fixed
- The CLI no longer shows a Python traceback for a database it cannot open, a database written by a newer Teresis, or a bad `TERESIS_EMBED` value: it prints `teresis: <what went wrong>` and exits 1. A newer-schema database now says so in words ("was written by a newer Teresis … Upgrade teresis.").
- `teresis get`, `forget` and `history` exit 1 when nothing matched, like `why` already did.
- `teresis recall --as-of` accepts an ISO 8601 date or datetime (naive = UTC), not only a unix timestamp.
- `teresis entities --json` emits JSON, and `--rebuild` prints a one-line summary before the table.
- MCP: an unknown tool is a proper `-32602` error instead of an internal one, a scope the server may not read is a normal tool error (`isError`), a missing tool `name` is refused cleanly, and error text no longer carries Python repr quotes (`error: 'content'` → `error: missing required argument: content`).
- The UI's forget API returns 404 for an id that matches nothing.
- `teresis export | head` and other early-closed pipes exit quietly.
- `recall(as_of=T)` no longer returns memories whose TTL had already expired at T; a memory still appears for an `as_of` before its expiry.
- `remember(ttl_days=nan|inf)` and `update(expires_at=nan|inf)` raise `ValueError` instead of storing a non-finite expiry. Non-finite `candidate_ttl_days`/`episode_ttl_days` in the Hermes config fall back to their defaults with a warning instead of crashing capture.
- The MCP stdio server answers malformed JSON-RPC correctly: non-object messages (including batch arrays) get a `-32600` reply, a request whose `jsonrpc` is not `"2.0"` or whose `method` is not a string gets `-32600` with its id, and a bad notification gets no reply.
- A cue'd statement about a different subject no longer supersedes an existing fact ("the analytics service uses Redis" no longer replaces "the billing service uses Postgres"), and a compound statement carrying several values for one slot is not treated as a single-value correction.
- A "not X" correction that names a different subject ("Bob uses Helix, not Vim") no longer marks an unrelated memory as corrected or conflicting.
- `memory_conflicts` replies now respect the tool-output cap like other tools: large conflict lists are clipped with a "more pairs not shown" note instead of returning hundreds of kilobytes.
- A new memory that reorders the words of an existing one ("Alice owes Bob" vs "Bob owes Alice") is no longer dropped as a near-duplicate; near-duplicate and refinement checks now require the shared terms to keep their order. The same guard applies to Hermes's write-time dedupe and candidate matching.

### Security
- `import_` validates every record before writing (a bad bundle writes nothing): field types are checked, `importance` is clamped to [0,1] and `access_count` must be an integer >= 0. This closes a stored-XSS path where a crafted bundle put markup in a numeric column the web UI printed unescaped.
- The web UI now escapes every server value it interpolates (`importance`, `access_count`, entity counts, block sizes, scope counts, stats values).
- New databases are created mode 0600 (owner-only) instead of inheriting the umask, and so are their `-wal`/`-shm` files. `teresis doctor` warns — without failing — when an existing database is group/other readable, with a `chmod 600` hint. Existing files' modes are never changed.
- Secret redaction now covers `key`, `tags`, `meta` (nested strings and dict keys) and `source`, not just `content` — on `remember`, `update`, `import_` and sync merge. Rows stored before this change keep what they contain.
- Prompt injection through the `<memory>` wrapper is closed: stored text can no longer close or open the wrapper, scope/kind/key/id labels are flattened to one line with quotes and angle brackets removed, and `remember`/`import_` reject scopes containing control characters, quotes or angle brackets (pre-existing rows still recall).

## v0.6.1

Search got stronger without a neural model, the memory UI and MCP tools show more of what they are doing, and Homebrew is the default install.

### Added
- **Classical search with no neural model.** Recall now uses a scope-local index with TF-IDF, phrase proximity, and related-term expansion. No schema change. Hard-forget and close clear the text caches.
- **Named core blocks** with token and character counts: `memory_blocks` and `teresis blocks`.
- **Standing profile vs task-relevant context.** `memory_context` splits them, says when nothing matched, and shows where a fact came from.
- **`memory://scope/key` URIs**, a three-step recall path (`index` → `memory_timeline` → `memory_get`), `memory_graph` plus `owns` relations, and metadata for conflict resolution and verified feedback.
- **`teresis doctor --proof`**, and Memory Studio tabs for **Blocks**, **Timeline**, and **Graph**.
- **Objective multi-provider benchmarks** on public BEIR sets (SciFact, NFCorpus, ArguAna), a zero-overlap paraphrase set, LoCoMo, and a LongMemEval_s holdout. Scripts: `bench/objective_bench.py` and `bench/fair_eval.py`.

### Changed
- **Homebrew is the default install:** `brew install raitoxlol/tap/teresis`. Without Homebrew, use `uvx --from git+https://github.com/raitoxlol/teresis teresis`. Docs no longer lead with pip.

### Benchmarks
- BEIR mean nDCG@10 in [bench/results/beir-objective.json](bench/results/beir-objective.json) is 52.62 with no model and 55.10 with local `all-minilm` (BM25 48.72, ChromaDB 48.73).
- The standalone no-model LoCoMo rerun (1,536 questions) scored 0.703 top-5 recall at 15.8 ms p50 in [bench/results/locomo-teresis.json](bench/results/locomo-teresis.json).
- LongMemEval_s (80-question holdout, no model): 2.7487 → 2.7990 (80/80 recall@10, 0.975 recall@5).

## v0.6.0


Teresis now proves it keeps facts straight. A new integrity benchmark runs it next to other memory systems, and on it Teresis now passes every check.

### Added
- **Memory integrity benchmark.** `python bench/integrity.py --system teresis|holographic|mem0|all` scores 8 checks with exact string matching and no model judge: stale values, forget honored, scope leaks, injected instructions, abstention, model calls per write, tokens per correct answer and stale conversation excerpts. Two runs give identical output. Results are in `bench/results/` and the README.
- The Conflicts lane in `teresis ui` can now fix a pair: **Keep newer**, **Keep older** (the other is superseded, history kept), or **Not a conflict** (the pair stays hidden after restart; both memories still recall).
- **Index-first recall with visible token cost.** `memory_recall` takes `detail="index"`: one short line per hit with its token count (characters ÷ 4, the same count `budget_tokens` uses). The new `memory_get(ids)` tool returns the full memories you pick. Every recall reply has a `cost` field (tokens shown, matches not shown and what they would cost); index replies end with a one-line summary of it. Default recall text is unchanged. CLI: `recall --index` and `get`.

### Fixed
- A correction with no cue word ("runs Postgres 15", later "runs Postgres 17 now") now replaces the old value.
- A question about something never stored no longer gets a look-alike fact about a different named thing (the Kestrel port for a question about Falcon).
- Hermes shutdown waits for the capture indexer, and a closed store never reopens its file. This removes an "unclosed database" warning on Python 3.14. CI now tests Python 3.14.
- Hermes no longer shows an old conversation turn as current when a keyed fact has replaced its value (for example "port 4400" after `kestrel.port` became 6600). The turn, or just that sentence, is left out of the packet; `teresis packet --explain` and `teresis why` say which fact replaced it. Nothing is deleted.
- That check now also catches the assistant's echo of the old value in the same turn ("Noted, port 4400.") and values that are not numbers, when the newer keyed fact repeats the sentence with one value swapped ("Our primary cloud region is us-east-1." → "... is eu-west-1 now."). Plain word changes ("tea" → "coffee") are never treated as a replaced value.

### Changed
- `store.py` is split into `schema.py`, `scopes.py`, `memory.py` and `ranking.py`. Everything still imports from `teresis.store`.

## v0.5.1

### Fixed
- Many saved facts no longer crowd past conversation out of Hermes's memory. Past conversation keeps a share of the slots, and `prefetch_k` is now 16 instead of 10.

## v0.5.0

### Changed
- **New Hermes installs save your conversations**, so Hermes can recall them in later chats. They stay in the local database on your computer. `teresis hermes install --activate` says so, and `--no-capture-turns` leaves it off. Existing installs keep their setting.
- **Saved conversation no longer expires.** `episode_ttl_days` is now `0` (keep until deleted). It was 30 days. Turns saved before this change keep their old expiry date.
- **Hermes gets more of the past conversation it asks about.** Up to 6 excerpts per turn instead of 2 (`prefetch_k` 10, `prefetch_budget_tokens` 1500).

### Fixed
- Questions about short words such as "dog", "son" or "car" now find memories in Hermes prefetch. Words under four letters were ignored.
- A stuck embedding service no longer blocks recall for minutes. A search waits at most 4 seconds, then uses words alone for a minute.
- Prefetch embeds each question once instead of twice.

## v0.4.0

**Before you upgrade:** the database moves to schema version 4 the first time v0.4.0 opens it. v0.3.x refuses to open it after that. To be able to go back, install v0.4.0 and run `teresis backup --out FILE` before starting any agent. The backup stays in the old format.

### Added
- **Standing memory in Hermes.** Pinned memories and keyed facts about the user are in every non-trivial turn, even when they share no word with the question. Up to 6 rows, inside the same token budget and trust checks. `teresis user` lists them. `prefetch_core: false` turns this off.
- **Typed relations.** Teresis records simple relations from what you save (prefers, uses, listens on, located in, scheduled at) and uses them to find a fact that shares no word with the question. Rules only, no model. Run `teresis relations rebuild` once to cover memories saved before this release.
- **Review tab in `teresis ui`.** Approve or reject waiting memories with one click.
- **`teresis backup --out FILE`** makes a consistent copy of the database while agents keep writing.
- **`memory_recall` over MCP takes `as_of`**, a date or timestamp, and answers with what was true then.
- `memory_why` says when Hermes prefetch failed, instead of looking the same as having no memory.

### Changed
- Automatic memory is shown to the model as dated past records, not as instructions.
- Writing and recalling are faster: the write-and-recall benchmark went from 2.74 s to 1.42 s.

### Security
- `sync merge` redacts secrets, and another machine can no longer mark its memories as typed by you.
- Secrets in a recall query are redacted before the query goes to an embedding server.
- The local web UI and HTTP API reject requests made by other websites in your browser.
- `memory_context` applies the same trust checks as automatic recall.
- MCP number arguments are limited to their allowed range. A negative `k` used to return every memory in scope.

### Benchmarks
- LoCoMo retrieval is unchanged from v0.3.1: the same top 20 memories for all 1,540 questions, recall_any@5 0.686, query p50 17 ms. Answer accuracy (mem0 paper method, one run each): 71.2 with no model and 75.8 with `embeddinggemma`. The same runs on v0.3.1 gave 71.0 and 76.2, which is grading noise.

## v0.3.1

### Added
- `teresis hermes install --activate --capture-turns` turns on turn capture for the profile in the same step. Capture stays off by default; without the flag, install prints the command that turns it on.

### Fixed
- `teresis hermes install --activate` now refreshes an older CLI-made plugin copy in the profile instead of reporting "already" and leaving the old code in place. It reports `updated` and the version change, leaves a `--link` install alone, and refuses a profile whose plugin is newer than the CLI.
- Activation without `--capture-turns` no longer tells you to turn capture on when the profile already has it on.
- Auto-extract no longer saves a sentence as a standing rule just because it contains "always" or "never". A rule must give an instruction: "Never force-push to main", "Important: always run the tests", "we always label backups", "You should never commit .env files". Statements such as "never was good at it" or "the services never restarted" are dropped, and `teresis scrub` now flags rows like these that earlier versions saved.
- `teresis doctor` checks each Hermes profile instead of always reporting Hermes as unverified: provider, plugin version against the CLI, `db_path` and the database schema. A stale plugin copy fails with the command that refreshes it. Doctor honours `$HERMES_HOME`.
- Upgrading a plugin copy from before 0.2.0 now says which settings were on by default then and are off now (`capture_turns`, `auto_extract`) when the profile does not set them, and prints the commands that keep them on.

### Benchmarks
- LoCoMo answer accuracy re-measured at v0.3.0: 71.36 with no model, against 67.14 for v0.2.0 in the same pipeline (4.2 points, 95% interval 2.9 to 5.6). With embeddings 71.69, with the reranker 71.30. See README.

## v0.3.0

### Added
- **The reply after a question.** When a past conversation turn that matches the query ends with a question, recall also returns the next turn of the same session (same scope, within an hour). A reply often shares no word with the question it answers. Tool output marks it with `context_of`. It passes the same visibility checks as every other result and is never returned without its question.
- **Hermes prefetch shows that reply** directly after its question (with `capture_turns` on). It passes the trust gate, the token budget and the duplicate-fact check, and counts toward the two-excerpt cap.

### Changed
- **Recall is reproducible.** Score ties at a candidate cutoff are broken by insertion order, not by the random id. Before, the same memories could rank differently in two databases.
- **Faster recall and prefetch on larger stores, with unchanged rankings.** The trigram index counts overlap itself, and reading a memory no longer discards the BM25 statistics cache. On a 5,882-turn store, prefetch p50 went from 45 to 21 ms and recall of 50 results from 84 to 62 ms. With recall bookkeeping writes between queries, as in normal use, they went from 55 to 21 ms and from 95 to 63 ms.
- A negation that adds a qualifier ("not ... on staging") narrows the earlier claim instead of replacing it. A reversal with a filler word ("doesn't support pagination yet") still replaces it.
- Trigram matching folds case the way the index does. Rows with characters such as "ß" can match differently than before.
- LoCoMo with no model: recall_any@5 0.641 → 0.684 and recall_any@10 0.716 → 0.760. See README.

## v0.2.0

### Added
- **Claim corrections on write, no model.** A new value for the same thing ("port 4400" → "port 6600", "moved to Lisbon") or the opposite polarity ("we don't deploy on Fridays") supersedes the old memory and keeps it in history. Look-alike facts about other subjects are left alone. Quarantined candidates still wait for sightings.
- **Correction confirmations.** `memory_remember` reports `updated port 4400 → 6600`; `RememberResult.correction` carries the same line.
- **Benchmarks:** `bench/corrections.py` (30 cases plus 2 holdouts) and `bench/locomo_qa.py` (LoCoMo answer accuracy, mem0 paper method). See README.
- **Provenance per memory.** MCP writes record the agent (`agent` argument, else the client's `initialize` name). Recall data carries `origin`, `agent`, `created_at` and `revision`; recall lines show `agent · date`; `memory_why` names the agent and, for Hermes imports, the source file.
- **Optimistic concurrency.** Every memory has a checksum `revision`. `memory_update` and `memory_forget` take `expected_revision` and refuse a stale write, naming the current revision.
- **Safe forget by description.** `memory_forget` with `query` lists candidates and deletes nothing; with `confirm=true` it deletes only a single clear match.
- **Unkeyed corrections.** "Actually X, not Y" and "moved from Y to Z" link to the statement they correct (`conflicts_with`); recall ranks the correction first. Nothing is deleted.
- **Obsidian vault round trip.** `teresis vault export DIR` writes one note per active memory; `teresis vault import DIR` applies vault edits (`--dry-run`, `--accept-deletes`). Conflicts change nothing and exit 2. Notes with `teresis: ignore` are never touched; nothing is written outside DIR; secrets are redacted.
- MCP recall abstains when a hit shares only common filler words with the question (lexical-only stores).

### Changed
- A near-duplicate with opposite polarity ("X" vs "not X") is never merged into the original.
- Faster cold start and prefetch: lazy HTTP imports, early-exit threat scan, query terms computed once per packet.
- A hard forget leaves a bare-id tombstone, so `sync merge`, `sync import` and `teresis import` never bring the memory back, and bundles carry the forget to peers (who hard-delete that id too).
- `teresis export` leaves out soft-deleted memories unless `--include-deleted` is passed, and says on stderr how many it left out.
- Vault export writes through a random `O_EXCL|O_NOFOLLOW` temporary file and never replaces a file it did not write (another note, an unreadable or binary file, a `teresis: ignore` note, a symlink). Filenames and frontmatter are redacted like the body. Export removes the untouched note of a forgotten memory and lists edited ones under `kept_edited`.
- Vault import: two notes claiming one memory with an edit is a conflict (nothing applied, exit 2); a note of a forgotten memory is reported under `blocked_forgotten` and never brings it back; a `key` or `scope` edit in frontmatter applies as a new version in that slot/scope; `--scope` limits the import, and a note moved outside it is a conflict. A note that cannot be read (or sits in an unreadable folder) is never treated as deleted.
- Sync tombstones carry their scope: a scoped bundle carries only its own scopes' tombstones, and a peer tombstone never deletes a row written here after it. The delete and its tombstone are one transaction.
- `memory_forget` with `query` and `confirm=true` needs at least two matching words and honours the preview's `expected_revision`.
- A memory's `revision` also covers importance and provenance (origin, trust, agent). Vault notes exported with the older revision still import.
- `memory_update` with unchanged text keeps the original author and origin.
- MCP by-id calls (`memory_update`, `memory_forget`, `memory_history`, `memory_why`, `memory_feedback`) cannot reach another `hermes/<profile>` namespace, including prefix siblings such as `hermes/ops-staging` next to `hermes/ops`.
- The Hermes provider records `hermes/<profile>` as the agent of its writes. Subagent, cron and flush contexts no longer write recall bookkeeping.
- Unkeyed corrections: "moved from 9:30 to 10:15" links; a "moved X from A" about another subject no longer marks an unrelated statement as corrected; `memory_context` leaves out a statement whose correction it already holds. "When" questions rank memories that state a time or date slightly higher.

### Retrieval
- Recall scores keyword matches with the same Porter stems and accent folding as the search index, so a hit such as "promote" for "promotions" no longer sinks to the bottom. Document length is counted in words. From 100 visible rows, words held by half of them or more carry almost no weight; smaller stores keep the previous weighting.
- Entity expansion reads entity links in a fixed number of queries and walks only readable rows, which cuts recall time on large stores.

### Release candidate
- JSONL export/import and sync carry a tombstone's opaque `claim_hash`, so a restored or synced store still refuses to re-import a hard-forgotten vault note.
- A merge batch holding both a legacy and a versioned tombstone for one id uses the newest cutoff, the same as delivering them separately.
- The post-hard-delete index scrub is scheduled inside the deleting transaction, so another thread's rollback cannot cancel it.
- Entity explicitness is per link (`memory_entities.explicit`, added to existing databases on open): an explicit entity in an unreadable scope no longer affects recall. Links written before this count as inferred for recall until re-linked or rebuilt with `teresis entities --rebuild`.
- `teresis hermes install --activate` refuses a database with a schema stamp or other tables but no `memories` table, before writing Hermes config.
- Recall (FTS and trigram) is scope-invariant past 1,000 candidates; `abstain_weak`, `_expand_entities` and `stats` are scope-local; `conflicts` filters in SQL and uses a new `ix_mem_superseded` index.
- `hermes/<profile>` isolation holds across all MCP tools. Desktop `teresis serve --scope global` isolates private Hermes profiles by default (`--all-profiles` is the admin opt-in); successor redaction fails closed.
- Sync tombstones are causal: they carry `row_updated_at`, cutoffs do not depend on delivery order, peer tombstones delete with `cascade=False`, a duplicate save does not resurrect a hard-forgotten row, and soft-delete and supersession propagate. Bundle export uses `O_EXCL|O_NOFOLLOW`. JSONL export/import round-trips tombstones; a legacy tombstone without `row_updated_at` keeps its `deleted_at` cutoff, and a newer import clears the stored tombstone. `maintain()` scrubs orphan entities and retries on a busy WAL.
- Obsidian vault import is atomic (`store.transaction()` savepoints) and detects slot clashes, stale delete revisions and DB conflicts for claimed plain notes. Manifests are validated strictly; user YAML properties (`aliases`, `cssclasses`, block-list `tags`) are preserved; an opaque `claim_hash` blocks re-import of hard-forgotten notes; scan, write and remove use `dir_fd`-anchored `O_NOFOLLOW|O_NONBLOCK` operations.
- `teresis ui` and `teresis http` refuse non-loopback binds without a token and require Bearer auth on all `/api/*` GET and POST routes. `teresis hermes install --activate` validates the database first.
- Hermes `on_memory_write("replace")` records assistant provenance.
- `/api/entities?scope=` returns scope-local mention counts instead of database-wide ones.
- Recall scores candidates from a few columns inside one read snapshot. It caches stemmed word counts (up to 16,384 rows, further bounded by text size and term count) and scope-local statistics, drops both caches on a hard delete, and caps and batches entity hops.
- A memory's `revision` also covers expiry and author. `legacy_revisions` lists the three earlier formats, and vault import accepts any of them.
- `sync merge` and `sync import` delete forgotten rows before inserting, so a keyed replacement in the same batch is not blocked. A peer tombstone may name the versions it deleted (`revision` / `revisions`).
- `memory_forget` with `query` ignores generic words in any inflection ("places", "remotely") when deciding whether a match is clear.
- Vault export keeps `#` comment lines in note frontmatter, and keeps a forgotten memory's note that has them. It fsyncs written files and their folders, and a failed sync fails the export.
- Vault import rechecks the destination slot, vacant or occupied, inside the import transaction. A `key` or `scope` edit no longer inherits the previous writer's provenance.
- On Linux, vault export does not install or remove a note whose folder was moved out of the vault during the write.
- Vault export probes for hard-link support before it moves any existing note or the manifest. Without it, nothing is moved or removed and each affected file is reported; the note of a forgotten memory must then be deleted by hand. If a replacement fails after the probe, export never renames over the note: the previous copy is restored with a no-replace link when that works, and otherwise stays as a `.teresis-bak` file.
- `vault import --accept-deletes` does not delete a memory while a `.teresis-bak` or `.teresis-del` copy of its note is in the vault (matched by path or `teresis_id`), such as after a killed export. `vault import` now prints skipped files.
- `sync merge` skips a record whose scope differs from the local row with the same id, so content never crosses scopes.
- Supersession and soft delete sync even past a later metadata edit (such as a pin) on the receiving machine. Existing ids are updated before new rows are inserted.
- An update that changes nothing writes nothing and leaves `updated_at` alone.
- Tombstones keep the revision hashes of the deleted versions (no text) and forward them through relays and JSONL export. `sync merge` and `sync import` never restore one of those versions, whatever its timestamp. Tombstones for one id merge their scopes.
- New text from `teresis update` and from a `teresis ui` edit is recorded as written by a person, not by the previous agent. Memories created in `teresis ui` are too. Metadata-only and same-text updates keep the original provenance.
- `teresis ui`: an update without `importance` no longer fails with HTTP 500, and `pinned` and `tags` in an update are applied. A wrongly typed `content`, `importance` or `tags` returns HTTP 400.
- `teresis http` returns HTTP 403, not 500, on a permission error.

### Known limits (local release candidate)
- Scope isolation is application-level in a shared SQLite file, not an OS security boundary. Use separate databases and OS permissions for strict tenant isolation.
- Hard-delete WAL truncation is best-effort while external readers hold snapshots; it retries on the next commit or close.
- Two machines with skewed clocks that both edit a memory before deleting it can still disagree; there are no full vector clocks.
- Tombstones written before this release have no `claim_hash`.
- Live Hermes gateway, catalog and upstream `turn_origin` support remain open.

## v0.1.1 (public preview)

A public preview, not GA. v0.1.0 had no protection against saving system text as memory. This release does.

### Added
- **Trust gate and provenance for auto-capture.** Teresis extracts durable memories only from turns it can show were typed by a person. Bot, system, cron, webhook and kanban turns are kept as episodes but never promoted.
- **Candidate quarantine.** Doubtful extractions are held as candidates instead of becoming memories.
- `teresis review` to inspect and promote or reject candidates, `teresis doctor` to check an install, `teresis scrub` to remove memories that should not have been saved.
- Hermes import (`teresis hermes import`) and one-command Hermes wiring.
- Local inspector (`teresis ui`), entity graph and encrypted sync (`teresis sync`).

- A benchmark for relative-date notes in Hermes (`bench/relative_dates.md`). It measures the behaviour. It does not change the product.

### Fixed
- Gateway notices that arrive as user turns (for example `✔ [default] Kanban t_… done`) are no longer extracted.
- Hermes setup and import stay on the selected profile's database. The DB, embedding settings and credentials are profile-scoped.
- Embedding batches that come back incomplete or are rejected are recovered instead of dropping memories. Automatic Hermes memories are saved before embedding.

### Known limits
- The trust gate relies on the `turn_author` and `platform` Hermes already sends, plus phrase-shape checks on the text. It is a defence by shape until Hermes sends an explicit `turn_origin`. A proposal is in `docs/upstream-issue-turn-origin.md` and has not been filed.
- A clean Hermes-managed install (issue #8) is not yet proven end to end.
- The Hermes catalog submission (NousResearch/hermes-agent #159692) has not been accepted. Install from Homebrew, the wheel, `teresis.pyz` or GitHub.
- The slow-embedding shutdown test from the GA checklist (#10) is not proven.

This release was written and tested with AI assistance.
