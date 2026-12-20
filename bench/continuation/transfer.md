# Second experiment, locked before staging the second block

The exact-identity predictor got 443 hits in 931, behind BM25's 452.
Reject it. It cannot suggest anything about a new key. Test a different
representation on disjoint history. Do not select projects or tune on this
second block. This is temporal transfer on the same projects, not unseen
repositories. The histories can share files and adjacent base trees.

Use the preceding 300 first-parent changes ending 300 commits before
each pinned head with enough history (all 12 external repos). Start
with empty state, 200 warm changes and 100 scored changes under the
original rules. No training on the later block. Publish both blocks.
The original block is exploratory for this second design.

Treat a key as a nested address. Record an event once under its exact
members, their containing scopes, and the root. Predict from the narrowest
matching scope first, then fill unseen slots from successively wider scopes.
Within each scope, split one vote across other members, discounted by
ordinal distance in this scope's event stream (latest = 1). Include
singletons and charge dead members their share. Break ties by last use,
then creation order. Do not tokenize, compare spellings, inspect contents,
or use text retrieval. Resolve only live identities. Also measure plain
global recency and exact-only prediction. Keep only for explicit work
prediction if pooled hit@5 and MRR@5 beat all original search and simple
controls, global recency and exact-only on this independent block.
Disclose paired changes and uncertainty, no claim of general superiority.

## External audit

The pooled earlier-block lift over full-history BM25 was 19/779 and the
project bootstrap interval crossed zero. Freeze the shipped implementation
before cloning six additional repositories, one each in Go, Rust,
TypeScript, C, C++ and Ruby. Use external.txt, the original 200/100 split
and the same controls including full depth. Report this separately whatever
the result. No new parameter, ranking change or dataset-specific exclusion.
