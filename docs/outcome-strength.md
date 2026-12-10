# Outcome-weighted strength

Feedback accepts `helped`, `stale`, and `wrong_here` outcomes. Helpful feedback records bounded distinct agent and session identities and a confirmation timestamp. Ranking adds a bounded prior of at most 0.10 with diminishing returns, so relevance remains dominant. `wrong_here` is stored per reporting scope and agent (`meta.wrong_here[scope][agent] = time`); it does not change ranking yet and is kept for future context-aware filtering. Caller identities are redacted, and non-string identities are dropped. Hermes can mark old or recently stale trusted facts for confirmation.

The idea is inspired by LamLab Cognition and supermemoryai/memoryrepo.
