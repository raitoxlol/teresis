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
