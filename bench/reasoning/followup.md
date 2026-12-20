# Independent check of answer selection

The first reader was fixed at `26a11c4` before the public answer run.
On LongMemEval S it returned 4 correct answers, 8 wrong and 458 abstentions
at the primary limit with conversation search. On DROP it returned 4
correct (including date or scalar equivalents), 13 wrong and 9,519
abstentions. These results are a reason to withhold an automatic answer
tool. Do not edit that experiment to improve the published numbers.

## A separate reader experiment

Use [CoQA development](https://stanfordnlp.github.io/coqa/) as an independent
check. The stories and questions were not used to design either reader.
Keep all 7,983 questions in 500 stories. One unmodified story per journal.
Ask each turn on its own. Supplying earlier reference answers would give
the reader information it cannot obtain at runtime. The absence of history
makes pronouns and follow-ups difficult. Use each human reference as a
whole. Keep unknowns separate when all references say unknown. Report
the same strict local match counts. This is not an official CoQA score.

Freeze retrieval as measured. No new ranking variants, larger windows
or outside text. At the primary limits, compare the existing reader and
one alternative that starts from potential values in the returned text.
Find spans with a recognizable type (dates, named phrases and quantities)
before deciding which statement answers the question. Require a majority
of the distinct subject words in the statement, including singular and
inflected forms, and prefer the greatest overlap, then the smallest gap
to those words. Reject ties between different equally supported values.
Never turn a number of search matches into an event count. Support
operations on dates using only explicit source anchors. Apply a single
algorithm on every set. Do not optimize it on exposed scores or inspect
individual reference answers to build rules.

Test the new reader on invented cases and commit it before scoring.
Run both with the same sources on CoQA, DROP, LongMemEval S and M.
The last three are exposed. Keep all losses. Report matched positive
answers, errors, abstentions and false answers to unknowns. The new
reader can be considered for an experimental agent API only if it
answers more correctly than incorrectly on each set, increases the
number correct over the first reader on CoQA and both LongMemEval
sets, and makes no additional false answers on unknowns. Otherwise
publish both in the benchmark only. Exact journal operations and
conversation search remain independently usable.

## Changes between event collections

An agent needs to distinguish a correction at a stable key from an
additional event. Test changes between two retained revisions at the
same collection and date bounds, distinguishing arrivals, removals and
edits. A date crossing a boundary changes membership. A replacement
inside a window counts as an edit even if only the description changed.
Apply a separate synthetic correction to the real commit histories.
Import author dates first, then correct them to committer dates by
stable commit key. Check monthly changes and the complete collection
against independent SQL sets. Keep this simulation separate from
unmodified event histories and free-text answers.

## Live journal and elapsed days

The monthly queries above reuse an immutable collection. Check the cost
when a write changes that view before **every** read. Use all commits in
the same three repositories in reverse topological order, from roots to
tips. One fresh journal per repository. After each individual synced write,
ask for that commit's entire UTC calendar month so far, verifying endpoints,
counts and elapsed days against SQLite. Use backed storage, with the same
sync and validation paths for both versions. Keep write timings separate
from the timeline call. Report three paired runs in alternating order, the
distribution of latencies and errors. Do not count the grader as engine work.

Also check signed elapsed days between two named live events. For each
commit and each of its parents, measure parent to child, including merges,
equal timestamps and clocks that run backwards. Require the correct source
IDs, days and direction. Compare with SQL over the original Unix timestamps.
These are generated tasks with exact inputs, independent of language QA.

## Which chat behavior is safe to offer?

Both of the proposed conversation features together passed the predeclared
gate. A later breakdown by question type exposed a large loss that the
overall test missed. On questions about assistant messages, the usual
search selected every labeled message ID in 52 of 56 cases on S and M.
Putting the inferred speaker first and following replies selected 7 of 56
on each. Selection by ID can include clipped text.

Keep the original comparison and report the loss. Following replies
alone was one of the frozen controls. It also cleared the original gate,
selected 54 of these 56 on each set and requires no inference about who
spoke. Expose both choices. Require the caller to opt into speaker
priority explicitly. No existing search defaults change. This is a
product decision after looking at the results, not a fresh experiment.
Never switch policy based on a benchmark label or question category.

Run the same native answer comparison with reply linking alone, in
addition to the original and combined cases. Require identical source
windows to the frozen control, including document order and byte offsets.
Check both earlier answer runs for identical non-timing outcomes.
Neither research reader passes the safety test. Do not tune either one.

## Check the answer grader after review

After the initial run an independent review found that the local grader
discarded some Unicode symbols. For example, it gave a positive number
credit for an answer with a minus sign, and treated a value in degrees
as a plain number. Keep Unicode symbols, including mathematical signs,
currency and degrees, and retain percent and per-mille punctuation.
Test these cases without changing the readers, retrieval, references,
budgets or any thresholds. Compare all answer and control outcomes
against the frozen run, including unknowns. Report any differences.

## Score the two remaining search choices

The first answer runs covered the three native comparisons in the
experiment. As a separate check after those results, run the same
readers on the two other frozen search outputs. These are the option
that replaces clipped notes and the speaker-only control. Include both
LongMemEval sizes and all original limits. As before, run the second
reader only at ten excerpts in 4,096 bytes. Reconstruct each excerpt
from the stored source ID and byte range. Verify that this procedure
gives exactly the same answer grades, citations and decisions for
the first three choices. Keep the two extra outputs separate, with no retrieval
timings. Report the losses too. No choice of defaults, eligibility
threshold or implementation depends on this extra check.

The five trace sets have no short answers. DROP and CoQA each supply
one article or story per journal, so they have no other records to
swap in or reorder. No extra comparisons are needed on those sets.
