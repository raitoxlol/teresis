# Review memory with dream

Run `teresis dream` to see which memories need a decision and what changed
recently. Use `--scope` for one exact scope, `--limit` to cap each section,
and `--json` for structured output.

```sh
teresis dream --scope project/acme --days 7
teresis dream --scope project/acme --days 14 --json
```

- **Awaiting review.** See active candidates and their sightings. The report
  includes distinct session and day counts and marks corroborated candidates.
- **Likely duplicates.** Compare active memories of the same kind, key, and
  scope with near-identical wording. The comparison checks shared word order,
  polarity, and numbers.
- **Likely contradictions.** Compare pairs from the same detector used by
  `teresis conflicts`. Inspect both memories before deciding which to keep.
- **Recently changed facts.** See old and new text for keyed supersessions in
  the last seven days by default. `--days` changes this section's window.

Every proposal includes a next command for you to review. Dream opens the
database read-only and never applies a proposal.

The MCP and Hermes tool is `memory_dream`, with optional `scope`, `days`, and
`limit` arguments. An unscoped MCP call uses the scopes the server can read.
An unscoped Hermes call uses the profile's configured read scopes plus
`global`, as `memory_conflicts` does. When using the tool's suggested CLI
commands with a custom store, pass the same `--db` path.
