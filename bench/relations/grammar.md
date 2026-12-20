# Testing a dictionary as a grammar aid

The first draft on development data answered with stray adjectives,
part of a verb or another person's name. Before touching the held-out
questions, try a general English dictionary for parts of speech and
type constraints. For example, an adjective before a bicycle might
describe its size, condition or color. Do not build a list of colors
or brands for the test.

Use only lower-case single words, parts of speech and noun type links
from [WordNet 3.0](https://wordnet.princeton.edu/documentation/wndb5wn).
Exclude definitions, examples, instance links, proper names, frequencies
and external facts. Never propose text from the dictionary. The same
question and visible bytes must supply every answer or operand. The
dictionary is a separate, offline research input. No network calls at
query time. No weight fitting.

Run the same C++ reader with that dictionary and with it disabled. Choose
which one is primary on development data **before** the blind run. Keep
the other as a control and publish both, including losses. Apply the
original error budgets to the primary reader alone.

## Decision before opening the blind tests

Keep **plain** (no dictionary) as the primary reader. With the optional
table it found one additional correct answer in LoCoMo10, but also made
seven additional mistakes on answerable questions and four extra claims
on category 5. SQuAD training gained 12 correct answers and 28 wrong ones.
Keep this as a control. Do not package the dictionary.

| Development check | Reader | Right | Wrong | False answers on category 5 |
| --- | --- | ---: | ---: | ---: |
| LoCoMo10 | Previous value reader | 13 | 320 | 74 |
| LoCoMo10 | Plain | 58 | 153 | 13 |
| LoCoMo10 | Dictionary | 59 | 160 | 17 |
| SQuAD training | Previous value reader | 753 | 2,209 | – |
| SQuAD training | Plain | 710 | 1,380 | – |
| SQuAD training | Dictionary | 722 | 1,408 | – |

These are development figures. We looked at individual errors here.
For [LoCoMo10](https://github.com/snap-research/locomo) we used spoken
turns, dates and names, all 1,540 questions outside category 5 and all
446 category 5 questions as negatives. No pictures. We also tried
rewriting speaker names to first person to check attribution. That
creates unnatural pronouns and duplicate questions. It is debugging
data only. For [SQuAD](https://rajpurkar.github.io/SQuAD-explorer/)
we took every training article whose title hashes to zero modulo ten
with SHA-256 (9,483 questions), supplying a complete paragraph when
it fit. None of these numbers are blind or official scores.

The primary reader and the controls now freeze. Use every case in the
[original protocol](protocol.md), including unanswerable questions.
Report results even if the targets fail.
