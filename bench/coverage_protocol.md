# How much of a question's support survives a small read?

## Before comparison

The existing passage run exposed LongMemEval_S and SQuAD. An audit of
the saved rows found 146 literal hits among 470 answerable questions,
180 with the same three turns in full, and 251 anywhere in the labeled
sessions. A literal match can be accidental. Of 470 questions, 441
reached a labeled session but only 208 selected every annotated turn.
The audit motivated this experiment. Do not tune on any of these sets.

Keep the existing text, checkpoint and reopen, top three and shared
960 UTF-8 bytes. No models. Only ordinal group/record keys, the original
contents, and the question reach retrieval. No answer, annotation,
question type, question ID, raw session ID or external inference. Keep
all 500 histories. Report the 30 abstention cases separately. The reader
does not generate answers or decide whether to abstain.

## Changes to test

Preserve the first expanded match. Use the same 50 candidates the current
ranker already considers. For the remaining slots test two independent
ideas and their combination.

* Discount repeated sources. Divide the score by one plus the number
  already taken from that session or document. A second strong piece
  of evidence can still beat a weak one from a different source.
* Account for truncation risk. Take the geometric mean of the score
  and the score scaled by the fraction of the record that fits in an
  equal share of the budget. This simple estimate ignores positioning
  and any bytes returned by short records.

Compare with current passages, plain BM25 and the simpler rule of taking
one hit per distinct source before allowing duplicates. Separately try
using spare space around each original excerpt, keeping the original
interval inside the enlarged window. Separate changes to ranking from
changes to clipping. No weight sweep or per-dataset switches.

## Checks

* LongMemEval_S. Keep the original literal test in a labeled session.
  Add any and all labeled turn IDs, all labeled sessions, and how often
  all labeled turns fit in full. A selected turn can still lose the
  critical sentence. Report gains and losses on the same questions.
* Transfer to every validation question of HotpotQA distractor, fresh
  for this experiment. Index each sentence with its article title, group
  by article. Measure coverage of the labeled supporting sentences.
  Keep questions with more than three supports and missing annotations.
* Repeat on LoCoMo10, an exposed regression check, with the existing
  categories 1–4 and evidence parser. Group by conversation session.
  Use SQuAD v1.1 dev byte spans to check the clipping change alone.

A ranking change needs more questions with all labeled turns on
LongMemEval and all supporting sentences on HotpotQA, with no loss in
pooled LongMemEval literal hits, to justify an opt-in trial. Report
LoCoMo regressions. Prefer the simpler rule for a tie. A clipping change
alone needs better literal and SQuAD span survival. Keep the old default.
Publish negative results too. These measures test evidence retrieval,
not generated answers or official QA accuracy.

## Native follow-up after the above experiments

The truncation rule alone met the ranking criteria. The cross-domain
difference was tiny. Re-run the selected rule in C++, check every
returned range against the prototype, and keep the first match fixed.
Filling unused space added one literal hit and can introduce sentence
fragments. Keep the sentence behavior unchanged in the native trial.

Compare the same rule with the current native selector on this fixed
set of additional reads. Report each combination independently.

* LongMemEval_S and LoCoMo10. Three records in 960 bytes remains the
  primary test. Also compare five in 960 bytes, the normal five in
  4,096 bytes, and ten in 4,096 bytes. No choosing a winning budget.
  Audit literal hits in the annotated turns themselves and count only
  words complete in the source for that supplementary measure.
* Real transcripts. On the fresh QMSum test meetings use all specific
  queries with evidence intervals, including those with more intervals
  than slots. Index speaker and utterance. Measure whether a returned
  utterance intersects each annotated interval, at 3/960 and 5/4096.
  Report missing or unusable labels.
* Real code. Replay the 500 exposed SWE-bench Verified issues at 5/4096
  on their historical journal views. Grade any and all patched source
  paths. The anticipated failure case is a short incidental file
  displacing a relevant large file. Do not make this policy the default.

No changes to weights, labels, corpora or method based on these results.

## Scale check

After selecting the truncation rule on S, repeat the native comparison on
all LongMemEval_M histories at the same four limits. This reuses questions
with more distractors. It tests history length, not independent generalization.
Keep the same question order, import, metrics, ranker and no model calls.

## Separate experiment after the file replay

The unrestricted discount found a patched file in 205 of 500 issues.
The original search found one in 313. Ranking by document length alone
can remove the very terms a caller asked about. Freeze the above method
and results as the first experiment. Test one separate policy with a
structural constraint. Never route by dataset or question category.

Start with the ordinary top k and share the budget as usual. Protect
the first result and every record already returned in full. Visit other
slots from lowest rank to highest. An unused candidate outside the top k
must fit the original slot in full and contain **every** distinct query
stem found in the original record, with at least one match. Require its
score to exceed the original score times the square root of the fraction
of that record that fits the slot. Take the highest-ranked eligible
candidate. Redistribute freed space under the same budget and keep the
original slot order. No changes to the underlying lexical score.

Repeat on the same limits and sets. Use the full BEIR FiQA test split
as a fresh check at 3/960 and 5/4096, one record per post, empty text
represented by whitespace. Score any and all positive documents, and
all positive documents fully visible. Keep the earlier, exposed
experiments separate. This is the only additional ranking trial.

For an opt-in option require improved all-turn and fully visible support
on S and M at 3/960 with no loss of literal hits there. Require more
patched files found (any and all questions) than the unrestricted rule,
and at least as many questions with a relevant post on FiQA as that
rule at both limits. Report every regression against the original.
Keep the default unchanged. If the constraints fail, retain research
only for ranking. No tuning or additional variants.
