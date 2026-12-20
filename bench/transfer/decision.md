# Which phrase would the reader quote?

Freeze the two comparisons below before opening the independent sets.
Keep the [acceptance rule and evaluation](protocol.md) fixed. This is
a supervised control in the benchmark only. It needs labeled training
examples. It has no language model.

1. **Find boundaries.** Use the same statement and question analysis as
   the [earlier counts](../cases/layout.h). Consider contiguous spans
   up to 32 words in a statement that has a matching question term
   outside the proposed answer. Measure word classes and the position,
   length and order of matching runs on either side. SQuAD 2.0 training
   articles in buckets 2–5 supply positive spans and distractors.
   Sample up to 24 other spans and eight overlapping ones per question
   (reservoir seed 318511). Skip a positive example here if the answer
   cannot be represented. Keep negative examples for unknowns.
2. **Compare alternatives.** The first set of trees proposes up to 16
   quotes. Drop the whole last tied group if the limit would split it.
   A second set of trees also sees whether another proposal includes
   this one, comes from elsewhere, agrees with it, or nearly tied it.
   Use every shortlisted span from buckets 6–9, including cases where
   none is right. Keep the best quote. In a tie the unrestricted control
   uses the lowest source ID and offset. The selected reader declines a
   tie between distinct answers.

Each step uses 32 trees. The first seeds are 731689 and 605203, increasing
by one per tree. Draw at most 262,144 rows with replacement per tree.
Try the integer square root of the number of features at each branch.
Group categories to reduce Gini impurity, leaving at least eight samples
on each side. Stop at 18 levels. Leaves vote by the fraction of positive
samples in units of 1/65,536. No word, name, answer string or document ID
is stored in the trees. Literal equality can be a clue within a question.

**Decide whether to speak.** On bucket 1, group unambiguous proposals
by average vote and the second distinct answer's vote divided by the
first. Use eight equal intervals per axis. Accept only if more than half
the answers previously in that cell were correct. No minimum count.
This can give a small cell undue influence and may fail on a new domain.

## What development showed

Use [the same practice sets](../relations/grammar.md). SQuAD 1.1 bucket
zero has 9,483 questions. LoCoMo10 has 1,540 answerable and 446 category
5 questions. Each entry gives right / wrong, plus false claims on
category 5 for chats. Neither set provides independent evidence of a gain.

| Method | SQuAD | LoCoMo10 |
| --- | ---: | ---: |
| One set of trees, top choice | 2,427 / 7,009 | 45 / 1,495 / 446 |
| One set, with refusals | 358 / 86 | 1 / 3 / 3 |
| Compare alternatives, top choice | 2,634 / 6,802 | 40 / 1,500 / 446 |
| Compare alternatives, with refusals | 579 / 167 | 0 / 9 / 0 |

The second step was intended to distinguish plausible near misses after
the first one spent most of its time rejecting obviously wrong quotes.
It found more correct answers in the training domain. It lost correct
answers in chats. An invented conflict also uncovered a dependency on
insertion order at the shortlist boundary. The tied group rule above
fixes that case. Keep the two steps with refusals as the primary test
of transfer, even with this warning. Publish the unrestricted control,
including its errors. No further variants on the evaluation sets.
