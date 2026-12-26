# Can an agent answer the question from its notes?

**A retrieved message can contain the answer and still leave the reader
guessing.** Even with every labeled message present in full, the earlier
reader got only 22 of 255 LongMemEval S questions right. Matching the
roles in a sentence gave 21. Looking up patterns from solved examples
gave 22. Learning to compare phrases in context gave 12. None of these
experiments met the [requirements for automatic answers](protocol.md).
**No experimental reader ships with the engine.**

These are **whole-answer checks** run locally. The reader sees at most ten
messages sharing 4,096 UTF-8 bytes, the question and, when available,
its date. The two primary LongMemEval runs followed replies without
prioritizing a speaker. We restored the exact bytes from
[the previous study](../reasoning/README.md). Every new answer has to
point back to the bytes that support it. A citation can still be irrelevant.

## What counts

* **Right** means one complete human answer after [normalization](../reasoning/answers.py).
  The grader also accepts the same number and units or calendar date in
  another notation. A partial phrase earns nothing. A good paraphrase may
  fail. An accidental exact match may pass. These are local scores, distinct
  from the [official LongMemEval evaluation](https://github.com/xiaowu0162/LongMemEval).
* **Wrong** and **declined** count answerable questions only. Those two
  counts and right sum to 470. **False claims** count the 30 questions
  without an answer, separately. **Precision** is the share of everything
  the reader said that was right, including false claims in the denominator.
  A refusal cannot raise the number right.
* S and M use the same questions with different amounts of history. Each
  includes all 500. Never add them together. Every result includes empty
  searches. No reader sees the labels, question category or other messages.

## LongMemEval at the same reading limit

| History | How the reader decided | Right | Wrong | Declined | False claims | Precision | Newly right / lost |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| S | Earlier statement match | 4 | 8 | 458 | 0 | 33.3% | 0 / 22 |
| S | Earlier names, dates and numbers | 26 | 63 | 381 | 3 | 28.3% | — |
| S | Match who did what | 23 | 43 | 404 | 2 | 33.8% | 14 / 17 |
| S | Look up patterns in solved examples | 30 | 106 | 334 | 7 | 21.0% | 16 / 12 |
| S | Learn to compare possible quotes | 12 | 21 | 437 | 1 | 35.3% | 5 / 19 |
| M | Earlier statement match | 4 | 6 | 460 | 0 | 40.0% | 0 / 21 |
| M | Earlier names, dates and numbers | 25 | 65 | 380 | 3 | 26.9% | — |
| M | Match who did what | 21 | 44 | 405 | 2 | 31.3% | 12 / 16 |
| M | Look up patterns in solved examples | 29 | 104 | 337 | 5 | 21.0% | 17 / 13 |
| M | Learn to compare possible quotes | 14 | 21 | 435 | 1 | 38.9% | 6 / 17 |

“Newly right / lost” uses the earlier name, date and number reader as
the baseline. It compares the same questions one by one. On S, 24 of
the 26 earlier correct answers cited a labeled message. With statement
roles that was 22 of 23. With examples it was 24 of 30. On M the numbers
were 23 of 25, 19 of 21 and 21 of 29 respectively. The final
comparison cited the right source for 9 of 12 on S and 9 of 14 on M.
The reports can recompute all of these counts.

**The target was 52 right on S and 50 on M, with no additional mistakes
or false claims.** Accepting every leading proposal before checking for
ambiguity or support would have given the rule reader 28 right on S
and 24 on M. For the count tables it would have given 47 and 45, with
423 and 425 wrong and 29 false claims on each. The last experiment
would have given 48 and 42, with 422 and 428 wrong and 29 false claims
on each. Accepting more first choices alone could not reach the target.

### What if the search is different?

Each cell gives the **number right out of 470**. The primary row follows
replies. In the other rows, Teresis can exchange a clipped message for a
whole one matching at least the same terms, move an inferred speaker's messages first,
or combine that ordering with following replies. The inferred speaker
can be wrong. Every choice was applied to every question. No one picked
the best option for an individual question.

| What the agent reads | Earlier reader S / M | Statement roles S / M | With dictionary S / M | Solved examples S / M | Compare quotes S / M |
| --- | ---: | ---: | ---: | ---: | ---: |
| Usual search | 26 / 25 | 24 / 23 | 24 / 23 | 28 / 27 | 12 / 13 |
| Swap clipped messages for whole ones | 26 / 26 | 23 / 23 | 23 / 23 | 28 / 29 | 12 / 13 |
| Put the inferred speaker first | 26 / 26 | 26 / 25 | 26 / 25 | 29 / 27 | 12 / 9 |
| Follow replies | 26 / 25 | 23 / 21 | 23 / 21 | 30 / 29 | 12 / 14 |
| Follow replies and put that speaker first | 26 / 26 | 26 / 25 | 26 / 25 | 29 / 27 | 11 / 9 |

## How much carried over?

Reopen a native journal per story, conversation or article, then let
every reader see the same excerpts. The [first comparison](protocol.md)
reserved the two dialogue collections. The [second](../cases/protocol.md)
reserved Quoref and all three DoQA domains. These sets were fresh only
in their respective experiments. The previously exposed sets are checks
for regressions. We kept every earlier decision and citation, including
the losing ones.

Each cell shows **right / wrong / false claims on unknowns**. Subtract
right and wrong from the answerable count to get declines.

| Source | Answerable | Unknown | Earlier reader | Statement roles | Solved examples |
| --- | ---: | ---: | ---: | ---: | ---: |
| CoQA stories | 7,970 | 13 | 320 / 863 / 1 | 295 / 588 / 2 | 530 / 966 / 3 |
| DROP passages | 9,536 | 0 | 146 / 1,905 / 0 | 88 / 267 / 0 | 237 / 1,805 / 0 |
| Molweni Ubuntu support chats | 2,560 | 311 | 35 / 181 / 12 | 69 / 77 / 4 | 94 / 272 / 63 |
| FriendsQA scenes | 1,201 | 0 | 35 / 165 / 0 | 21 / 67 / 0 | 40 / 114 / 0 |
| Quoref paragraphs | 2,418 | 0 | 64 / 758 / 0 | 44 / 462 / 0 | 66 / 433 / 0 |
| DoQA cooking | 1,263 | 534 | 0 / 15 / 4 | 0 / 5 / 1 | 1 / 122 / 65 |
| DoQA travel | 1,322 | 391 | 1 / 12 / 1 | 0 / 5 / 1 | 3 / 185 / 31 |
| DoQA movies | 1,330 | 554 | 1 / 29 / 14 | 1 / 14 / 8 | 6 / 149 / 63 |
| DoQA total | 3,915 | 1,479 | 2 / 56 / 19 | 1 / 24 / 10 | 10 / 456 / 159 |

Matching statement roles helped on Ubuntu conversations but lost 14
correct answers on FriendsQA. Looking up patterns gained two correct
answers on Quoref while cutting mistakes by 325. On DoQA the number
right rose by eight, yet precision fell from 2.6% to 1.6%. Only the
final question and its article were available. Some questions depend on
earlier exchanges. Three empty annotations stayed in the denominator.
Strict matching and missing context make the absolute numbers difficult
to interpret. Neither comparison passed both of its transfer checks.

### One final test on new material

Would a reader trained to compare competing phrases recognize a good
answer more reliably? We fixed the [statistical comparison](../transfer/decision.md)
before running it on [two more sets](../transfer/protocol.md).
The first asked questions about Wikipedia sections in a dialogue.
The second asked questions about research papers. Both included cases
with no answer. Teresis returned no text for 1,733 of the 7,354 dialogue
questions and 8 of the 1,005 research questions. These stayed in the test.

As a [check for overlap](../transfer/overlap.py) after scoring, we
compared the text with every SQuAD 2.0 paragraph and question used for
fitting or calibration. Two of 1,000 QuAC sections contained a complete
training paragraph. Those sections had 14 questions. Across QuAC, 17
questions repeated training wording. None occurred with its corresponding
training paragraph. QASPER had no matches. The [counts](../results/transfer/overlap.json)
ignore case and whitespace. They cannot rule out paraphrases or shared
topics. We kept every question.

| Source | Answerable | Unknown | Earlier reader | Statement roles | Solved examples | Compare quotes | Always take the first quote if available |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| QuAC | 5,868 | 1,486 | 65 / 830 / 84 | 57 / 555 / 60 | 100 / 865 / 199 | 51 / 49 / 9 | 203 / 4,281 / 1,041 |
| QASPER | 945 | 60 | 5 / 345 / 11 | 2 / 160 / 6 | 4 / 122 / 6 | 1 / 2 / 1 | 14 / 923 / 57 |

The new reader was right more often **when it answered**, but answered
so rarely that it got fewer right overall. On QuAC it found 26 new
answers and lost 40 compared with the earlier reader. On QASPER it
gained one and lost all five. Compared with the count tables it gained
20 and lost 69 on QuAC and gained one and lost four on QASPER. It
failed both transfer tests. QuAC lacked earlier turns in the dialogue.
QASPER includes yes/no and free-form answers that may never occur
verbatim in the paper. The search and this test of copying both have
limits. The individual [results](../results/transfer) include all
previously tested sets and every unrestricted first choice.

### Why another ranking change alone would be limited

After closing the last experiment, we [enumerated](../transfer/eligibility.md)
all phrases the final reader could propose, before either scoring step.
The grader looked at these choices separately. No new answers were
submitted. The four columns partition the answerable questions.

| History | No passing phrase available | Available, but the first choice missed | Correct choice declined | Answered correctly |
| --- | ---: | ---: | ---: | ---: |
| S, all 470 | 329 | 93 | 36 | 12 |
| S, all labeled messages present in full (255) | 153 | 65 | 25 | 12 |
| M, all 470 | 340 | 88 | 28 | 14 |
| M, all labeled messages present in full (202) | 114 | 53 | 21 | 14 |

On S only **141 of 470** had any candidate that could pass. On M the
number was **130**. These are ceilings for this exact way of forming
choices. The best phrase can still be in the wrong message. A useful
answer might require combining evidence or computing a value. A single
human reference may also reject a valid wording. The [counts](../results/transfer/eligibility.json)
cannot tell these cases apart. Even with every labeled message in full,
the final reader could offer no passing phrase more than half the time.

### Were the reference words in the messages?

For those cases with **no passing phrase**, we checked whether all the
words of a reference appeared in order together in a single visible
excerpt. We used the same word normalization, without accepting alternate
dates or numbers. This additional check took place after scoring. It
neither chose an answer nor changed a grade.

| History | In a labeled message body | Elsewhere in the excerpts only | No matching wording |
| --- | ---: | ---: | ---: |
| S, all 329 cases | 29 | 38 | 262 |
| S, all labeled messages present in full (153) | 16 | 8 | 129 |
| M, all 340 cases | 23 | 40 | 277 |
| M, all labeled messages present in full (114) | 9 | 8 | 97 |

On S, the reader missed 16 opportunities to copy the reference from a
labeled message even when all such messages were present in full. On
129 others in that group, **no excerpt contained the whole wording**.
Matching words can be incidental, including in a date header or at the
edge of a clipped word. The absence of a match still allows answers
that require calculation, combining facts or different wording.

## What was frozen

1. The [rule reader](read.cpp) identifies the requested role, follows
   explicit names and replies, checks for conflicting statements and
   supports some date and two-operand calculations. The optional
   [dictionary](grammar.md) gave mixed development results. We picked
   the version without it before testing. Commit `6e5217f` fixed the
   reader and grader. The six [first results](../results/relations)
   include the dictionary control.
2. The [count tables](../cases/decision.md) record how often a clue
   marked a correct position in independent SQuAD training examples.
   A quote must win after leaving out any one of five kinds of clues.
   This is statistical and uses prior examples. The tables contain
   no answer text. Commit `83994c5` fixed the decision. The ten
   [paired results](../results/cases) include every earlier reader.
3. The [comparison of phrases](../transfer/decision.md) fits two sets of
   decision trees on separate articles and uses a third group to decide
   when to decline. This uses supervised learning. It has no language
   model, built-in list of answers or text generation. Commit `6e8d6f2`
   froze all choices before the last evaluation.

On the repeated comparison the tables took 10.90 seconds to build and
3,053,760 bytes for the counts and scores. The median / 95th / 99th
percentile reader times on S were 111 / 215 / 297 µs for the earlier
reader, 292 / 575 / 797 µs for the rule reader, and 359 / 598 / 775 µs
for the count tables. M took 107 / 206 / 337 µs, 277 / 554 / 790 µs and
354 / 623 / 765 µs respectively. Timings include the native call and
converting the result. They exclude journal search, grading and building
the tables. These are single observations on shared hardware. Use the
[replay commands](README.md#reproduce) for all percentiles and controls.

The trees took 278.52 seconds to build and calibrate. Their nodes occupied
4,182,000 bytes and the training process peaked at 329 MiB. The median /
95th / 99th percentile times were 4.09 / 7.71 / 9.67 ms for S and
5.74 / 9.52 / 12.14 ms for M. The trees cost more time even when
declining. For the ten repeated sets the report pairs new timings with
the earlier run's recorded timings. They were separate runs under
different load. Do not use these as a direct speed ratio.

### Reproduction notes

Clean builds repeated the ten-set and twelve-set comparisons. Answer
grades, refusal decisions, citations and excerpt boundaries matched.
The traces omit the answer strings, so they cannot establish identical
wording for every earlier answer. Building the final research readers
with Clang 23.1.3 instead of GCC 16.2.1 also reproduced all twelve sets
of decisions and the counts of available phrases.

On one repeat the file check stopped the run
before grading its first question. A cached LongMemEval S file differed
by one byte from a fresh copy of the pinned revision. The cause is
unknown. The original evaluation had passed its file check. A fresh
download matched the original SHA-256 digest. Starting again with that
copy reproduced every non-timing decision and every calibration count.
The replay comparison excludes time and peak process memory.
