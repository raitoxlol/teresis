# Can experience with unrelated questions help?

The [rule-based experiment](../relations/protocol.md) is closed.
At the fixed reply-linked limit, the new reader got 23 and 21 right
on LongMemEval S and M, versus 26 and 25 with the previous one.
Abstaining less gave 28 and 24 with many more errors. Better hand-written
filters alone cannot get that reader to the target. Keep the complete
results. Do not tune another rule on these scores.

## New hypothesis

Store where a known answer starts and ends relative to a question's
anchors. Retrieve similar **patterns**, never the old answer. For
example, two passages can both put a person's name before a matching
action, even when they share no words. Count both successful and
unmatched positions. A common pattern should help only if it locates
answers more often than it occurs by chance.

This is a separate, data-dependent experiment. The previous two
experiments used no solved examples at inference. This one uses a
native index of counts from independent worked examples. It is
statistical, not a claim of zero prior information. Use no language
model, encoder, vector service, fitted weights, gradient training,
generated text or external judge. Keep it outside the installed engine.
Store only structural counts. No answer strings, topic terms, titles,
article IDs, dataset names, dialogue labels or human annotations
from test sets can enter the index.

Use [SQuAD 1.1 training](https://rajpurkar.github.io/SQuAD-explorer/dataset/train-v1.1.json)
only. Exclude all articles already used for development (SHA-256 of
UTF-8 title modulo ten equals zero). Keep this development set and
LoCoMo10 for debugging before freezing. No other sources of examples.
Check every supplied span against the paragraph. Report how many
example spans are representable. Every proposed answer on a new question
must be **one contiguous quote from that question's returned text**.
Verify original UTF-8 byte coordinates. No calendars, yes/no shortcuts,
fallback to a different reader, question-specific routing or credit
for an answer elsewhere in the passage. Decline ambiguous matches.
Report the top quote before the final confidence check separately.

## Evaluation fixed before implementation

Replay all six earlier comparisons, including every LongMemEval search
choice, from [the first run](../results/relations). Preserve every old
reader's decision, including losses. The old scores are exposed.
Keep the stronger old value reader as the baseline. Use the same
supporting-message accounting, byte limit, paired win/loss counts and
[whole-answer grader](../reasoning/answers.py). Account for the index's
construction time, memory use and per-question cost separately.

Add two **fresh** tests. No individual questions or reference text from
any test set for development. Keep the answers closed until the reader
and confidence policy are committed.

* All 2,418 questions in [Quoref development](https://huggingface.co/datasets/allenai/quoref)
  on reference resolution. One paragraph per journal. Treat multiple
  spans as one ordered answer, using the same joining rule as DROP.
* All 5,394 questions in all three [DoQA test files](https://huggingface.co/datasets/nvidia/ChatRAG-Bench/tree/22ece8bb870ddcf3f7aacfd5b6b0446d112a1e92/data/doqa).
  Use the supplied article alone and the last user question. No prior
  model or gold answers, no title. Include all context-dependent turns.
  Keep the sets separate and also report the total. Accept any nonempty
  reference as a whole. The distribution uses a fixed refusal sentence.
  Count the 1,479 rows with only this sentinel as unknown. The three
  all-empty annotations stay in the positive denominator as ungradable
  misses. Never give them credit.
* For every new question write, checkpoint and reopen an AgentStore
  per distinct article, then use the same ten-record, 4,096-byte limit.
  Run every predecessor on exactly the same excerpts.

Keep the original goal of twice as many correct as the value reader on
**each** LongMemEval size, with no more mistakes or false answers to
unknowns. Require more correct and at least the old precision on both
fresh tests (DoQA overall and Quoref) for evidence of transfer. Report
every result, including any tradeoff in the unrestricted control.
The separate 90% and zero-false-answer requirement for considering an
agent API remains in force. Never deploy the example index by default.
