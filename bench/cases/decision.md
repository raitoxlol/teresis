# Decision before reading the test answers

Use one book built from all 78,116 eligible worked examples. It can mark
the answer tokens in 76,177. It skips answers crossing a sentence break
or a word boundary, answers longer than 32 words and examples without
usable question words. A mark covers word positions. Punctuation around
the words may differ from the original annotation. The tables take
3,053,760 bytes, including counts and scores. That excludes temporary
storage and the input file.

Each possible quote gets five kinds of evidence. They describe the start,
end, contents, distances to matching words and coverage of the question.
Each uses two tables of counts. A pattern's contribution is the log base
two of (times selected + 1) divided by (expected selections + 1), rounded
to 1/1024 bit. The expected count is how often the pattern occurred times
the fraction of all positions selected. Equal weight for all ten tables.
There is no assumption that the resulting sum is a probability.

A quote needs at least one question word outside it in the same sentence.
Use the same literal **only if all five ways of dropping a pair of tables
still choose it**. Decline ties between different quotes. Repeated equal
quotes use the lowest record ID and byte offset. Keep the leading quote
before that check as the control. The method can still miss a contradiction
or pick the wrong statement. It cannot add up a list, convert a relative
date, supply unstated facts or combine passages to write an explanation.

## Development data only

| Decision | SQuAD right / wrong | LoCoMo right / wrong / answers to unknowns |
| --- | ---: | ---: |
| Previous value reader | 753 / 2,209 | 13 / 320 / 74 |
| Leading quote | 2,443 / 6,993 | 51 / 1,489 / 446 |
| Stable quote, selected | 1,192 / 1,285 | 14 / 93 / 47 |
| Also match over half of the question words | 927 / 799 | 9 / 22 / 15 |
| Also match every question word | 322 / 237 | 2 / 0 / 0 |

See [the development split](../relations/grammar.md). The stricter rules
gave up too many correct answers in chat. We also tested three changes
with the stability check during development. Requiring names or first
person in the statement gave 987 / 1,192 and 14 / 232 / 58. Counting
positions of words in the question gave 1,279 / 1,401 and 16 / 132 / 62.
Dropping statements whose matches were a strict subset of another's gave
1,350 / 1,516 and 17 / 135 / 61. These had more errors in conversations.
None is in the selected reader. No per-test changes after this decision.
