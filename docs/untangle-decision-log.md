# Untangle decision log (branch `refactor/claude-untangle`)

Method: caldoai `untangle-codebase` skill, applied by hand. The skill isn't installed in this
environment and is marked `disable-model-invocation`. Step 1 ("Comments" / "Tests" additions):
the brief says to keep tests and comments unless separately approved, so neither was done.

Scope: `climb/practical7` (release owner) changes `mcp.py`, `store.py`, `sync.py`, `vault.py` and
the `vault` block of `cli.py` since the merge base `25f1b53`. Those are out of scope. Problems found
there are listed under "Handed to the owner", not fixed.

Evidence: the import graph (script in the handoff), `git log` change counts (hermes.py: 30 commits since
2026-09, the most of any file in scope), two read-only subagent surveys, and cProfile of the provider's
hot paths (`bench/provider_paths.py`).

## Fixes, each above the problems it solves

- **One module says what a Hermes profile is (`hermes_profile.py`): its settings table, home,
  database path, the scopes it may read, and Hermes' triviality test.** The provider, the CLI
  `packet` command, the importer and the installer all read it. Nothing outside the provider imports
  the provider runtime.
  - `hermes.py` `DEFAULTS` and `get_config_schema()` list the same 24 settings twice, with defaults
    copied by hand (`0.45`, `700`, `6`, `120`, `"Xenova/ms-marco-MiniLM-L-6-v2"`).
  - `hermes._min_score(default=0.45)` copies the default a third time.
  - `float(self._config.get("episode_ttl_days", 30)) or None` appears 3 times in `hermes.py`.
  - `cli.py` packet help strings hard-code `700`, `6` and `0.45`.
  - `cli._packet` imports private `hermes._is_trivial`, plus `DEFAULTS` and `authorized_read_scopes`,
    which loads the provider runtime (MCP server, packet builder, Hermes agent imports) for a read-only
    command.
  - The Hermes home fallback (`HERMES_HOME`, else `~/.hermes`) is written out in `cli.py`,
    `hermes.initialize` and `hermes.backup_paths`.
  - `hermes_install.py` imports private `_PLUGIN_INIT` / `_profile_db_path` from the module that
    also holds the importer.

- **One claim comparison (`review.claim_relation`), whose polarity test reads the raw words.**
  Fixes a bug: a negated correction was treated as a duplicate.
  - `review.same_claim` and `hermes._near_dup` each copy the same algorithm and the same `_POLARITY`
    set.
  - Both compare polarity on `text.term_set`, which drops `not`, `no` and `don't` (stopwords /
    contractions) and stems `always` to `alway`. So "We do not deploy on Fridays" matched
    "We deploy on Fridays". Observable result: a later "not X" in another session counted as a
    sighting of candidate "X" and **promoted X** to a standing memory (`find_candidate` →
    `add_sighting` → `corroborated`). Regression test: `tests/test_claim_relation.py`.
  - Still open in the owner's `store.py`: `_near_duplicate` compares `term_set`s by Jaccard
    similarity, so it merges "X" and "not X" in `store.remember` too. The fix there is a single
    `review.polarity(a) != review.polarity(b)` guard (handed over).

- **Provenance owns origin → trust and the fingerprints of injected text. Writers stamp rows
  through `provenance.stamp()` and name sources with provenance constants. Extract imports the
  fingerprints from provenance, not the other way round.**
  - `{"origin": "user-explicit-tool", "trust": "human"}` is spelled out in `cli.py` (×2) and `ui.py`
    (×2), and "assistant", "human", "system", "untrusted" and "import" trust literals are repeated in
    `hermes.py` and `hermes_setup.py`, even though `provenance.TRUST` already maps origin to trust.
  - The rule "an edit that changes the text is now the person's" is written twice (`cli.py` update,
    `ui.py` PATCH).
  - `provenance.py` (the stable trust gate, documented as dependency-free) imports private
    `_BLOCK_MARKERS`, `_MEMORY_BLOCK` and `_SYSTEM_SENTENCE` from `extract.py`, the volatile
    heuristic extractor.
  - Source strings `"hermes:pre-compress"`, `"hermes:auto-extract"`, `"hermes:memory-tool"` and
    `"hermes:import"` are literals in `hermes.py`, `hermes_setup.py`, `provenance.py`, `review.py` and
    `cli.py`. The writers and readers must agree, and nothing ties them together.

- **Small surplus inside the provider.**
  - `_remember_episode`, `_remember_auto` and `_write_or_skip` each repeat "tag the row with the
    indexer's owner, then wake the indexer".
  - `hermes._trim` is a copy of `evidence._trim`.
  - `hermes._PREFETCH_WEAK` and `_term_covers` are unused aliases. `_prefetch_relevant` is used by a
    test, so it stays.
  - `extract.user_authored_text` checks six "signals" (`priority: refuse`, `context compaction`,
    `reference only`, `historical task snapshot`, `<tool_result`, `worker_context`) that can't match.
    Each is a substring of a `_BLOCK_MARKERS` entry, and the text was already cut at the first
    marker.
  - `extract._prepare_clause` applies `_LEAD` + speaker strip twice in a row, after `extract()`
    already applied `_LEAD`. Kept: the second pass handles "Also, User: …" chains, and removing it
    would change behavior.

- **Hot paths: do per-packet work once per packet, and don't load the HTTP stack until an
  embedder posts.**
  - `evidence.relevance` re-tokenizes the query for every candidate, up to 68 per prefetch.
  - `threats.first_threat` runs every pattern even after the first hit, on every candidate of every
    prefetch.
  - `embed.py` imports `urllib.request` (which loads `http.client`, `email` and `ssl`) at import time.
    `store` imports `embed`, so every CLI command pays for it.

## Kept special cases (the system still needs them)

- Broad `except` + `log.debug` in the provider hooks (`sync_turn`, `on_memory_write`,
  `on_pre_compress`, `on_delegation`): a Hermes hook must never break the agent turn.
- `memory_review` refused in `handle_tool_call`: numbered review is deliberately disabled for models.
- `_turn_is_human`'s `turn_origin` branch: the host label Hermes plans to send.
- `on_memory_write` replace path: kept as is, because it overlaps the release owner's hermes-memory
  work.
- `temporal.py` `except ValueError`: invalid calendar dates.

## Handed to the owner (found, not changed: owned files)

- `store.py:859` checks `T._stem("not") in terms`, but `term_set` never contains `not`, so that half
  of the condition is always false (same root cause as the claim bug above).
- `ui.py` calls `store._q` with raw SQL. The UI depends on schema details inside `store`.
- `mcp.py:401` checks stemmed terms against `evidence.PREFETCH_WEAK`, which is unstemmed. Its own
  `_WEAK_STEMS` does the real work.
- `cli.py` reads `vault.export` / `vault.import_` report dicts by key (`skipped`, `removed`,
  `kept_edited`, …), so changing a key in `vault.py` breaks the CLI without warning.
- `store.py` imports `logging` and `urllib.parse`. About 40 ms of CLI start-up is in `store` / stdlib
  imports.

## Not changed, with reason

- `http._is_loopback` vs `embed._is_loopback_host`, and the bearer-token checks in `http.py` and
  `ui.py`: the rules differ slightly, and unifying them changes security behavior. They need their own
  review.
- `ui._body` turns invalid JSON into `{}`: fixing it changes API behavior (400 instead of an empty
  write).
- Table-driven `cli.main()`: big churn in a file the owner also edits.
- `provenance._csv` always adds the defaults (config can't remove a built-in system author): a policy
  decision, not structure.
