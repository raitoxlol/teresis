# Trace a memory to its source

Run `teresis why <id>` or call the `memory_why` tool to see a memory's citation.
Exported vault notes include the same citation in the `citation` frontmatter
field. For example, `[source: atlas-session; added: 2026-04-05]`.

Teresis uses the recorded source, then the session ID, then the recorded
origin. If all three are missing, the source is `unknown`. The added date is
the date Teresis saved that version, in UTC. The vault importer ignores
citation edits and checksums only the note body.

# Compare memory versions

Run `teresis history <id>` to see the versions in order. Each change is shown
with `-word` for a deletion or `+word` for an insertion. For example, replacing
PostgreSQL with SQLite shows `-PostgreSQL +SQLite`. Use `--no-diff` for the
version list alone. The `--json` output keeps its existing format.

In Memory Studio, select a memory from the timeline to see its Versions
panel. Inserted words are underlined and deleted words are struck through.
Whitespace-only edits produce no word changes.
