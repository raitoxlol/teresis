# Teresis for Hermes

Teresis adds a local SQLite memory store to one Hermes profile, alongside Hermes's
built-in memory. It can share a database with other local agents using Teresis MCP.
No account or API key is required for local lexical search.

Install the Teresis CLI with Homebrew, then activate it for a profile:

```sh
brew install raitoxlol/tap/teresis
teresis hermes install --activate --profile default
```

Without Homebrew, one [uv](https://docs.astral.sh/uv/) command does the same with no persistent install:

```sh
uvx --from git+https://github.com/raitoxlol/teresis teresis hermes install --activate --profile default
```

With the Teresis CLI installed, choose an existing profile and database:

```sh
teresis hermes install --activate --profile work --db /absolute/path/memory.db
hermes --profile work memory status
```

Without `--db`, activation reuses the profile's configured database or pins a new one inside the
profile's own Hermes home, `$HERMES_HOME/teresis/memory.db`, so profiles do not share memory unless
you ask. To share, pass `--db` with a common path (or set `plugins.teresis.db_path: shared` for
the Teresis default file that your MCP agents use) and, to share USER facts too, set
`plugins.teresis.share_user_scope: true` and list the scopes in `extra_scopes`. By default USER
facts are written to `hermes/<profile>/user` and `extra_scopes` is empty. The command will not
switch away from an existing external provider. For an install managed by Hermes, use
`hermes --profile work memory setup` and select Teresis. Check the database path and start a new
session. Scopes organize retrieval within a file; they are not authorization boundaries.

Upgrading from 0.6.1 or earlier: an empty `db_path` used to mean the shared
`~/.local/share/teresis/memory.db`. It now means the profile's own file, and the provider logs one
warning when it creates that file while the shared one still exists. Nothing is copied. Set
`db_path: shared` to keep using the shared database.

## Data, network and processes

- Teresis reads the Hermes profile settings via Hermes and opens the selected
  SQLite file (including WAL sidecars). By default that file is
  `$HERMES_HOME/teresis/memory.db`, private to the profile. It is shared with other
  profiles and the Teresis CLI/MCP server only when you set `db_path` to `shared` or to a common path. It can mirror native memory-tool writes,
  capture dialogue as searchable episodes, and extract durable preferences and
  decisions. Turn capture and extraction are off by default in the provider
  (`teresis hermes install` turns capture on). Saved episodes stay until deleted
  unless `episode_ttl_days` is set.
  Setup never imports existing Hermes memory files. The separately invoked
  `teresis hermes import` CLI command reads the profile's `MEMORY.md` and `USER.md`.
  Use `--dry-run --json` to see the resolved database before writing; import does not
  automatically move old stray database files.
  Credential-pattern redaction is best effort, not a privacy guarantee.
- Lexical mode, the default, makes no provider network or model calls and requires
  no credentials. The provider does not emit telemetry. Explicit Ollama or
  OpenAI-compatible embeddings send text and queries to the selected profile's
  configured endpoint. Use a trusted endpoint; local endpoints keep this traffic
  on-device. Hermes reads optional `TERESIS_EMBED_KEY` through its active profile
  secret API for OpenAI-compatible embeddings. `embed_auth: none` sends no bearer.
  A bearer requires HTTPS or loopback HTTP; redirects are refused. The key is not
  saved by Teresis. Optional fastembed reranking may download model artifacts and
  runs inference locally. These settings are per-profile; standalone environment
  switches do not enable remote embedding or reranking inside Hermes.
- Activating the native plugin starts no background service or self-updater.
  With embeddings configured, the provider runs one in-process daemon thread
  (`teresis-index`) that embeds saved turns; it stops with the session.
  Separate standalone commands can invoke the Hermes CLI to configure a profile,
  run SSH to transfer an encrypted sync bundle, or start a foreground HTTP API
  or inspector. Both listeners default to loopback; the optional UI token protects
  writes, not reads. The inspector may open the browser. Those commands do not run
  during Hermes activation.

See the [Teresis repository](https://github.com/raitoxlol/teresis) for store behavior,
settings and the shared MCP setup.
