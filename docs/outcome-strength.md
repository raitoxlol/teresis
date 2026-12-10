# Outcome-weighted strength

Feedback accepts `helped`, `stale`, and `wrong_here` outcomes. Helpful feedback records bounded distinct agent and session identities and a confirmation timestamp. Ranking adds a bounded prior of at most 0.10 with diminishing returns, so relevance remains dominant. `wrong_here` is stored per reporting scope and agent (`meta.wrong_here[tag(scope)][tag(agent)] = time`); it does not change ranking yet and is kept for future context-aware filtering. Agent, session and scope ids are stored only as short HMAC tags keyed by a per-database secret that no tool returns (`strength.tag`), so a reader of a shared memory can neither read nor confirm a guessed reporter; non-string ids are rejected. Hermes can mark old or recently stale trusted facts for confirmation.

**Who counts as a reporter.** Distinct agent/session counts only use identity the server itself knows: the Hermes provider supplies its own profile and session. The MCP `agent` and `session` arguments are still accepted for compatibility but never establish identity, and neither does the MCP client name. Plain MCP feedback therefore still records the outcome, the count and `last_confirmed_at`, but adds no distinct-reporter strength, and `wrong_here` is recorded under the server's write scope only.

Reporter tags are local to the database that recorded them. Peer sync drops a peer's tags, so they never raise this database's strength, and keeps this database's own tags when the peer's version has the same text.

Replies to readers (MCP, HTTP, UI, CLI JSON) show only counts (`helped_agents_count`, `helped_sessions_count`, `wrong_here_count`), never the tags, so no reply can link a reporter across memories. JSONL export keeps the tags. Two limits: a `teresis backup` is a full copy of the database, secret included, so treat it like the database itself; and a JSONL restore into a new database gets a new secret, so a reporter seen before the restore can count once more afterwards (still within the +0.10 cap).

The idea is inspired by LamLab Cognition and supermemoryai/memoryrepo.
