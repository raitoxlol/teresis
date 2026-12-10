# Outcome-weighted strength

Feedback accepts `helped`, `stale`, and `wrong_here` outcomes. Helpful feedback records bounded distinct agent and session identities and a confirmation timestamp. Ranking adds a bounded prior of at most 0.10 with diminishing returns, so relevance remains dominant. `wrong_here` is stored per reporting scope and agent (`meta.wrong_here[tag(scope)][tag(agent)] = time`); it does not change ranking yet and is kept for future context-aware filtering. Agent, session and scope ids are stored only as short HMAC tags keyed by a per-database secret that no tool returns (`strength.tag`), so a reader of a shared memory can neither read nor confirm a guessed reporter; non-string ids are rejected. Hermes can mark old or recently stale trusted facts for confirmation.

The idea is inspired by LamLab Cognition and supermemoryai/memoryrepo.
