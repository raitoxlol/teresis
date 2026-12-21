# Teresis for Hermes Agent

Teresis saves facts and their history in a SQLite file for one Hermes profile.
It works alongside Hermes’s built-in memory. Local text search needs no model
or API key. Other agents can use the same file over MCP.

## Install or update in Hermes

If you installed Teresis from the marketplace, use `hermes plugins update teresis`
in that profile. For a first install, run `hermes plugins install teresis` and
choose Teresis in `hermes memory setup`. Start a new session after installation.
Use one installation method per profile. The marketplace pins a reviewed commit
and can ship a different version from the CLI.

## What changes in 0.8

Agents can use `memory_recall_evidence` to find related notes in a single
project and `memory_check_citations` to check the versions before acting.

**Checkpoints and conversation text are separate choices.** The original
`pre_compress_checkpoint` setting saves message counts and session metadata only.
Upgrading a 0.6.1 profile with this setting enabled keeps that behavior.

To save direct user and assistant messages before Hermes shortens a conversation,
enable `plugins.teresis.pre_compress_dialogue` explicitly. It defaults to off and
works independently of `capture_turns`. Leave both off to skip dialogue capture
through these hooks. If you used 0.7.1, the old checkpoint switch could also
save messages. Upgrading leaves previously saved records in place.

Set `plugins.teresis.show_recall_indicator` to `false` to hide the recalled note
count. Your agent still receives the notes.

## Install with the separate CLI

Install the CLI with [uv](https://docs.astral.sh/uv/) and activate it for
an existing profile. A fresh CLI activation copies existing notes and saves
future turns locally. Add `--no-capture-turns` to the activation command to
skip recording turns.

```sh
uv tool install teresis
teresis hermes install --activate --profile default
hermes --profile default memory status
```

Check for `Provider: teresis` and start a new session. To upgrade a uv tool
install, run `uv tool upgrade teresis` and repeat activation for the same
profile. A Homebrew install uses `brew install raitoxlol/tap/teresis` and
may ship a different version.

With the Teresis CLI installed, choose an existing profile and database:

```sh
teresis hermes install --activate --profile work --db /absolute/path/memory.db
hermes --profile work memory status
```

Without `--db`, activation reuses the profile's configured database or pins a new one at
`$HERMES_HOME/teresis/memory.db`. USER facts go to `hermes/<profile>/user` and `extra_scopes`
defaults to empty. To share a database, set `plugins.teresis.db_path` to a common path or to
`shared` for the standalone CLI and MCP default. Set `share_user_scope: true` to include the
shared `user` scope in recall and route native USER writes there. Add `user` to `extra_scopes`
to include it in recall while keeping native USER writes local. Explicit memory tools also
require one of these settings to access `user`. A current profile-owned value takes precedence
over a shared value with the same key in automatic prefetch. Profiles using the same file also
read its `global` scope.

Activation leaves an already selected external provider in place. For an install managed by
Hermes, use `hermes --profile work memory setup` and select Teresis. Check the database path and
start a new session.

Upgrading from 0.6.1 or earlier: an empty `db_path` used to mean the shared database. It now
means the profile's own file. Nothing is copied, moved or deleted. When the shared file still
exists, the provider logs one warning as it creates the profile file. On a profile that already
uses Teresis with an empty `db_path` and has no profile file yet, `teresis hermes install
--activate` without `--db` always stops, because the shared path depends on Hermes' environment
(its `.env`, a service unit), and names both choices: `--db <shared path>` (or `db_path:
shared`, plus `extra_scopes: user` for USER facts saved there) to keep those memories, or `--db
$HERMES_HOME/teresis/memory.db` to start private.

USER facts (native USER writes, extracted preferences, `USER.md` import) go to
`hermes/<profile>/user` with the default `scope`, and to `hermes/<profile>/user/<scope, percent-encoded>`
with any other scope (for example `hermes/atlas/user/project%2Falpha`). Profiles that share a write
scope, and same-named profiles in different Hermes homes with different scopes, keep USER facts
apart unless `share_user_scope: true`. Another profile reads them only when it lists that exact
scope in `extra_scopes`.

After an upgrade from a plugin that wrote USER facts to the shared `user` scope, those facts stay
where they are and are not read by default; the provider logs a warning and `teresis hermes install
--activate` prints the command to keep reading them (`extra_scopes: user`).

### Compatibility with 0.6.1

Nothing is moved, copied or deleted by the upgrade. What changes for a profile set up with 0.6.1:

- **Activated with 0.6.1** (`db_path` pinned, any `scope`): the profile keeps its database and
  scope, so its own memories are recalled as before. USER facts that 0.6.1 saved to the shared
  `user` scope are still read if the profile already reads `user` (it is its `scope` or listed in
  `extra_scopes`). Otherwise they are not read until you add `user` to `extra_scopes` yourself,
  keeping any scopes already there: `hermes --profile <name> config set plugins.teresis.extra_scopes
  "<existing scopes>,user"`. The provider logs a warning while they are unread; `teresis hermes
  install --activate` prints this command on some upgrade paths, not all. New USER facts go to the
  profile's own scope.
- **Set up through Hermes with an empty `db_path`**: the upgraded provider uses the profile file
  `$HERMES_HOME/teresis/memory.db`, creating it if needed (and warning when it creates it while
  the shared file exists). `teresis hermes install --activate` without `--db` stops and asks you to
  choose `--db <shared path>` (keep) or the profile file (start private) when that profile file
  does not exist yet; when it already exists, activation pins it. Either way, to use the shared
  memories, set `db_path: shared` and add `user` to `extra_scopes`.
- **Several profiles on one shared database**: 0.6.1 shared USER facts between all of them, and
  profiles with the same name and `scope` (for example two Hermes homes both using `default`)
  shared everything. After the upgrade, USER facts are per profile; same-name, same-scope
  profiles on one file still share their memories, because they write to the same scope. Give
  them different databases or scopes to separate them.
- **Unreleased preview builds of this change** wrote custom-scope USER facts to `<scope>/user`
  (for example `project/alpha/user`). This release uses `hermes/<profile>/user/<scope>`. To keep
  reading preview rows, add that scope to `extra_scopes`.

`shared` also honours `TERESIS_DB` from the profile's `.env`, which Hermes loads before the
provider starts.

`shared` resolves the way the standalone CLI and MCP server do, in the environment Hermes runs in: `$TERESIS_DB` if set, else `$XDG_DATA_HOME/teresis/memory.db`, else `~/.local/share/teresis/memory.db`.

## Pick up a project

Ask Hermes to call `memory_resume` with an exact scope for pinned and recent facts, or
`memory_ask` with a question for dated, cited records. Ask uses local search even if embeddings
are configured. On `needs_review`, inspect the sources together before using either value.
To check citations from an earlier answer, pass its `items` as `references` to
`memory_check_citations` with the original scope. This checks saved versions only.

A profile configured with `plugins.teresis.client` can use `memory_checkpoint` to mark
a project and pass that name as `since` to `memory_resume`. The report also shows blocked
decisions and open handoffs. Use `memory_decision` to inspect a blocker and `memory_handoff`
to read the current task. `memory_restore` can preview a retained earlier version. Apply
the token only after reviewing both values. Each operation checks the current grants and
the profile's scope settings. Write operations also require a writable profile.

## Searching earlier chats

Use `teresis ui --demo` to try **Sessions** with fictional conversations.
To include real chats, choose the database and apps you want to index.
For example, `teresis sessions sync --only hermes --db /absolute/path/memory.db`
copies messages from all standard Hermes profiles into that file. This choice
is separate from future turn capture. Agents with access can use
`memory_sessions` to search and refresh those copies.
[Read how access and removal work](https://github.com/raitoxlol/teresis/blob/main/docs/past-sessions.md).

## Data, network and processes

- The provider reads Hermes profile settings and opens the profile's SQLite file outside the
  plugin folder, including WAL sidecars. It resolves the backup paths from Hermes's active
  profile home. It mirrors native memory-tool writes. Turn capture and extraction are off by
  default in the provider. Saved episodes stay until deleted unless `episode_ttl_days` is set.
  Credential-pattern redaction is best effort.
- When dialogue capture is enabled, the provider can read the profile’s `state.db`
  to link a message to its original record. It stores a reference when it can
  identify the source, or stores the permitted text directly. Tool output is
  excluded from dialogue checkpoints. Tool receipts, extracting candidates from
  messages and indexing earlier conversations each have separate settings.
- On first activation with `teresis hermes install --activate`, the standalone CLI enables turn
  capture and imports existing `MEMORY.md` and `USER.md` when present. Use `--no-capture-turns` and
  `--no-import-existing` to opt out. `teresis hermes import` can also read those files on request.
  Installing the catalog plugin or copying its files leaves these settings and native memory files
  alone. `memory_dream` reads the accessible SQLite scopes to summarize the store locally.
- Lexical mode, the default, makes no provider network or model calls and requires
  no credentials. The provider does not emit telemetry. Explicit Ollama or
  OpenAI-compatible embeddings send text and queries to the selected profile's
  configured endpoint. Use a trusted endpoint. Local endpoints keep this traffic
  on-device. Hermes reads optional `TERESIS_EMBED_KEY` through its active profile
  secret API for OpenAI-compatible embeddings. `embed_auth: none` sends no bearer.
  A bearer requires HTTPS or loopback HTTP; redirects are refused. The key is not
  saved by Teresis. Optional fastembed reranking may download model artifacts and
  runs inference locally. These settings are per-profile; standalone environment
  switches do not enable remote embedding or reranking inside Hermes.
- Activating the native plugin starts no background service or self-updater.
  With embeddings configured, the provider runs one in-process daemon thread
  (`teresis-index`) that embeds saved turns and other captured writes. It stops with the session.
  Separate standalone commands can invoke the Hermes CLI to configure a profile,
  run SSH to transfer an encrypted sync bundle, or start a foreground HTTP API
  or inspector. Both listeners default to loopback; the optional UI token protects
  writes, not reads. The inspector may open the browser. Those commands do not run
  during Hermes activation.

See the [Teresis repository](https://github.com/raitoxlol/teresis) for store behavior,
settings and the shared MCP setup.
