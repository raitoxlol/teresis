# Where did the whole answers go?

This is a **post hoc diagnosis**, after seeing the results. Do not fit a
model, change a reader or choose a new answer. For the fixed primary
LongMemEval windows, enumerate every phrase admitted by the frozen
[span generator](features.h) *before* either set of trees ranks them.
Only then may the separate grader look at reference answers. Count how
many of the 470 answerable questions on each size have any eligible
phrase that would pass the same whole-answer test.

Break this down further by whether the journal supplied all labeled
messages intact. Check that each saved proposal really was available
and gets the recorded grade. Distinguish questions where no eligible
phrase would pass, where a passing phrase existed but the first choice
failed, where a correct choice was declined and where one was accepted.
Keep all 30 unanswerables separate.

This measures the available choices for one specific way of reading.
It cannot establish what a more capable reader could do, or what share
of questions have enough evidence. Only the grader knows which options
would pass. Never treat that ceiling as an achieved answer score.

## Did the visible words include a whole reference?

After seeing these counts, check the cases with no passing candidate.
Use the [grader's word normalization](../reasoning/answers.py) on each
visible excerpt and each reference. Look for the complete sequence of
reference tokens, first in the body of a labeled message, then anywhere
in one excerpt. Keep the remaining cases separate. Don't join messages
or use calendar or number equivalence for this diagnostic. It never
selects, submits or changes any answer.

A date header, a clipped word at an excerpt boundary or a mention of
the same number in a different context can produce a match. No matching
sequence does not imply the underlying facts are missing. A paraphrase,
a calculation or an answer spanning multiple statements could work.
