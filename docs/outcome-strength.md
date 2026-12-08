# Outcome-weighted strength

Feedback accepts `helped`, `stale`, and `wrong_here` outcomes. Helpful feedback records bounded distinct agent and session identities and a confirmation timestamp. Ranking adds a bounded prior of at most 0.10 with diminishing returns, so relevance remains dominant. `wrong_here` is retained with its reporting scope for future context-aware filtering. Hermes can mark old or recently stale trusted facts for confirmation.

The idea is inspired by LamLab Cognition and supermemoryai/memoryrepo.
