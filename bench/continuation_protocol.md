# Clean-slate amendment, before any retrieval scores

Wright removed the requirement to combine primitives. Supersede the proposed
fusion and sparse arm in unified_protocol.md. Keep the frozen text datasets,
controls and metrics. Run independent prototypes and publish failures.
A content-only replacement needs better pooled hit@5 and MRR@5 than each
old control, with no corpus hit@5 loss against expanded text. Otherwise keep
it in the evaluation only. An action predictor gets its own decision below.
No tuning after grading. No learned embedding, word index, stemmer or legacy
ranking function may contribute to a candidate score.

## Predict the rest of an edit

A coding agent opens one file. Which other files might need attention?
For each of the twelve public projects already staged for issue replay and
Teresis, freeze the last 300 first-parent changes from the pinned heads.
Use the first 200 to populate and the last 100 to test chronologically,
learning each actual change only after prediction. Use every change touching
at least two paths, all extensions, rename as delete plus add. Reveal just
one path, selected by lowest SHA-256 of commit ID then path. Count new
files, unknown anchors, deletes and changes with no prior co-edit. Predict
among files present at the parent excluding the anchor. Never see commit
messages, patches or future files. Hit@1, hit@5, reciprocal rank through
five. Report each project, misses, paired gains and losses.

Controls get identical prior episodes. Search newline-separated member
paths with the anchor using BM25, expanded text, MiniLM and PR #142 RRF.
Project ranked episodes to unique live targets, strongest episode first,
ties within one episode by path. Also compare path similarity, past co-edit
count and most recent co-edit. Keep the action predictor for explicit
working-set queries only if pooled hit@5 and MRR@5 beat all four old search
controls. Disclose if a simpler non-search control beats it. Never use an
association as a proof or infer dependency edges from a suggested action.
The true edit is a proxy for useful context. This is not task completion.
